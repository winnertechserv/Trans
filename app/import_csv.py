"""Import a transaction history from any broker's CSV export.

This is the route in for everyone the repo ships no integration for — which is almost
everybody. Two brokers here are reachable over MCP and two more have bespoke file
parsers, and that will never be most people's brokers. Rather than growing a parser per
provider, this reads whatever CSV a broker hands you and maps its columns onto the four
things a trade actually is: when, what, which way, how much.

Column names are guessed from a table of the spellings exports actually use, and the
guess is always shown before anything is written. Where the guess is wrong or the
header is unusable, `--map` states it outright and nothing is inferred:

    python3 app/import_csv.py trades.csv --broker fidelity
    python3 app/import_csv.py trades.csv --broker fidelity --dry-run
    python3 app/import_csv.py trades.csv --broker ibkr \\
        --map date=TradeDate,ticker=Symbol,type=Action,quantity=Qty,price=TradePrice

The broker name is yours to choose; it needs no entry anywhere. Registering it under
`brokers` in config.json only adds a display label and puts its holdings in a market —
the import works without that, and the app will not pretend to know more about the
broker than you told it.

Re-importing is safe. A row with no id of its own gets a key derived from its contents,
so an export re-downloaded over a wider date range contributes only what is new.

What this deliberately does NOT do is value the portfolio. Trades give cost basis,
realised profit and XIRR; current holdings and prices are a separate thing a broker
without an API cannot provide, so a `positions` envelope covers those (see docs) and
the dashboard is honest about marks it does not have.
"""
# SPDX-License-Identifier: Apache-2.0
import os, sys, csv, json, argparse, datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db as D
import brokers as B

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INBOX = os.path.join(ROOT, "sync", "inbox")

FIELDS = ("date", "ticker", "type", "quantity", "price", "fees", "amount", "id")

# Header spellings seen in real exports, lowercased and stripped of punctuation. Order
# matters: the first match wins, so the more specific spelling comes first. These are
# hints for a guess the user is always shown, never a silent decision.
ALIASES = {
    "date":     ["tradedate", "transactiondate", "settlementdate", "date", "time",
                 "datetime", "activitydate", "rundate", "orderdate", "filldate"],
    "ticker":   ["tradingsymbol", "symbol", "ticker", "instrument", "scrip",
                 "securityid", "security", "isin", "name"],
    "type":     ["transactiontype", "tradetype", "ordertype", "action", "side",
                 "buysell", "type", "activity"],
    "quantity": ["quantity", "qty", "shares", "units", "filledqty", "numshares"],
    "price":    ["price", "tradeprice", "avgprice", "averageprice", "unitprice",
                 "nav", "rate", "executionprice"],
    "fees":     ["fees", "fee", "commission", "brokerage", "charges", "tax"],
    "amount":   ["amount", "value", "netamount", "totalvalue", "consideration",
                 "tradevalue"],
    "id":       ["tradeid", "orderid", "transactionid", "referenceno", "confirmation"],
}

# Values that mean "this was a sale". Everything not recognised as a sale, a dividend or
# a purchase is reported rather than assumed — guessing the direction of a trade wrong
# inverts a position.
SELL = {"sell", "sold", "s", "sale", "sell to close", "sell to open", "debit",
        "withdrawal", "redemption", "redeem"}
BUY = {"buy", "bought", "b", "buy to open", "buy to close", "purchase", "credit",
       "deposit", "investment", "subscription"}
DIVIDEND = {"dividend", "div", "dividend reinvestment", "drip", "income",
            "qualified dividend", "interest"}

# Unambiguous formats, tried before anything order-dependent.
ISO_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d")
NAMED_FORMATS = ("%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%d-%B-%Y", "%B %d, %Y")
# The ambiguous ones. 01/02/2024 is 1 February to half the world and 2 January to the
# other half, and no amount of staring at one row settles it.
DMY_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y")
MDY_FORMATS = ("%m/%d/%Y", "%m-%d-%Y", "%m.%d.%Y")


def norm(h):
    """A header reduced to letters and digits, for matching."""
    return "".join(ch for ch in (h or "").lower() if ch.isalnum())


def guess_columns(headers):
    """{field: header} for what could be identified, plus the headers left over.

    A header is claimed by at most one field: without that, a file with both "Price"
    and "Amount" could map both onto price and quietly lose the amount.
    """
    taken, got = set(), {}
    normed = [(h, norm(h)) for h in headers]
    for field in FIELDS:
        for want in ALIASES[field]:
            hit = next((h for h, n in normed if n == want and h not in taken), None)
            if hit:
                got[field], _ = hit, taken.add(hit)
                break
    return got, [h for h in headers if h not in taken]


def _head(v):
    s = (v or "").strip()
    return s.split("T")[0].split(" ")[0] if len(s) > 10 and ("T" in s or " " in s) else s


def _try(v, fmt):
    try:
        return dt.datetime.strptime(v, fmt).date()
    except ValueError:
        return None


def detect_date_order(values):
    """'dmy' | 'mdy' | 'iso' for a whole column, or raise if the file does not say.

    Decided once over every date in the file rather than row by row, because row by row
    is how 06/01/2024 becomes 6 January in a file where every other row proves the
    export writes the month first. A number above 12 in the first position can only be
    a day; one in the second can only be a month. If neither ever appears the file
    genuinely does not say, and guessing would move trades between months — which lands
    in XIRR and in the realised/unrealised split without ever looking wrong. So that
    case stops and asks instead.
    """
    pairs = []
    for v in values:
        h = _head(v)
        if not h or any(_try(h, f) for f in ISO_FORMATS):
            continue
        parts = h.replace("-", "/").replace(".", "/").split("/")
        if len(parts) == 3 and all(p.isdigit() for p in parts) and len(parts[0]) <= 2:
            pairs.append((int(parts[0]), int(parts[1])))
    if not pairs:
        return "iso"
    first_over = any(a > 12 for a, _ in pairs)
    second_over = any(b > 12 for _, b in pairs)
    if first_over and second_over:
        raise ValueError(
            "this file's dates are inconsistent — some put the day first and some the "
            "month. Fix the export, or split it and import each part with "
            "--date-format.")
    if first_over:
        return "dmy"
    if second_over:
        return "mdy"
    raise ValueError(
        "cannot tell whether these dates are day/month or month/day — every one of "
        "them is valid either way, so importing would silently move trades between "
        "months. Say which: --date-format dmy (or mdy).")


def parse_date(v, order="iso"):
    """One cell to an ISO date, given the order already settled for the file."""
    h = _head(v)
    if not h:
        return None
    extra = {"dmy": DMY_FORMATS, "mdy": MDY_FORMATS}.get(order, ())
    for f in ISO_FORMATS + extra + NAMED_FORMATS:
        got = _try(h, f)
        if got:
            return got.isoformat()
    return None


def detect_decimal(values):
    """',' or '.' — which character is the decimal point, or raise if both are.

    "45,50" is forty-five and a half in much of Europe; "1,200" is twelve hundred in
    much of the English-speaking world. Stripping commas turns the first into 4550, a
    hundredfold error in a price that then propagates into cost basis and realised
    profit without ever looking wrong. Decided per file over every value: a separator
    followed by exactly three digits is a thousands mark, one followed by one or two is
    a decimal point, and a value carrying both characters settles it outright.

    A file that uses both conventions in different columns cannot be read under either
    one, and is the worst case of all because half the numbers come out right. That
    raises rather than picking a side.
    """
    dec_comma = dec_dot = thou_comma = 0
    for v in values:
        s = str(v or "").strip()
        if "," in s and "." in s:
            # Whichever comes last is the decimal point; the other groups thousands.
            if s.rfind(".") > s.rfind(","):
                dec_dot += 1
            else:
                dec_comma += 1
            continue
        for ch, is_comma in ((",", True), (".", False)):
            if ch not in s:
                continue
            tail = s.rsplit(ch, 1)[1].strip()
            if not tail.isdigit():
                continue
            if len(tail) == 3:
                if is_comma:
                    thou_comma += 1
            elif 1 <= len(tail) <= 2:
                if is_comma:
                    dec_comma += 1
                else:
                    dec_dot += 1
    if dec_comma and dec_dot:
        raise ValueError(
            "this file uses both ',' and '.' as a decimal point in different numbers, "
            "so no single reading of it is right. Fix the export, or import the "
            "columns separately.")
    if dec_comma:
        return ","
    return "."


def parse_num(v, decimal="."):
    """A number out of an export cell, or None.

    Exports wrap negatives in parentheses, add thousands separators and currency
    symbols, and sometimes leave a bare dash for nothing. A sign is preserved, because
    some exports mark sales with a negative quantity and that is the only direction
    information the row carries.
    """
    s = str(v or "").strip()
    if not s or s.lower() in ("-", "--", "n/a", "na", "null", "none"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    s = s.replace(".", "").replace(",", ".") if decimal == "," else s.replace(",", "")
    s = "".join(ch for ch in s if ch.isdigit() or ch in ".-+")
    if s.count(".") > 1 or s.count("-") > 1 or not any(ch.isdigit() for ch in s):
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return -n if neg else n


def classify(raw, quantity=None):
    """buy / sell / dividend / None, from the row's own words.

    Falls back to the sign of the quantity only when the text said nothing, because
    plenty of exports encode direction that way and nowhere else.
    """
    s = " ".join(str(raw or "").lower().split())
    if s in DIVIDEND or any(w in s for w in ("dividend", "drip")):
        return "dividend"
    if s in SELL:
        return "sell"
    if s in BUY:
        return "buy"
    for w in ("sell", "sold", "redeem"):
        if w in s:
            return "sell"
    for w in ("buy", "bought", "purchase"):
        if w in s:
            return "buy"
    if not s and quantity is not None:
        return "sell" if quantity < 0 else "buy"
    return None


def read_csv(path, mapping=None, log=print, date_order=None):
    """(rows, problems, columns) — the file turned into transaction records.

    Nothing is written and nothing is guessed silently: the column mapping and the two
    whole-file decisions (date order, decimal mark) are logged, and every unusable row
    is reported with its line number and what was wrong with it.
    """
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        sample = fh.read(8192)
        fh.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(fh, dialect=dialect)
        headers = reader.fieldnames or []
        cols, spare = guess_columns(headers)
        cols.update(mapping or {})
        missing = [f for f in ("date", "ticker") if f not in cols]
        if missing:
            return [], [f"could not find a column for: {', '.join(missing)}. "
                        f"Headers are: {', '.join(headers) or '(none)'}. "
                        f"Use --map {missing[0]}=<header>."], cols
        log("  columns: " + ", ".join(f"{f} <- {cols[f]}" for f in FIELDS if f in cols))
        if spare:
            log("  ignored: " + ", ".join(spare))
        raw = list(reader)

    # Both of these are properties of the file, not of a row, and both corrupt data
    # silently when decided one row at a time. Settled up front, over everything.
    try:
        order = date_order or detect_date_order([r.get(cols["date"]) for r in raw])
    except ValueError as e:
        return [], [str(e)], cols
    numeric = [r.get(cols[f]) for f in ("quantity", "price", "fees", "amount")
               if f in cols for r in raw]
    try:
        decimal = detect_decimal(numeric)
    except ValueError as e:
        return [], [str(e)], cols
    log(f"  dates: {order}" + (" (you said so)" if date_order else "")
        + f" · decimal mark: '{decimal}'")

    rows, problems = [], []
    for i, r in enumerate(raw, start=2):
        date = parse_date(r.get(cols["date"]), order)
        ticker = (r.get(cols["ticker"]) or "").strip().upper()
        qty = parse_num(r.get(cols["quantity"]), decimal) if "quantity" in cols else None
        typ = classify(r.get(cols["type"]) if "type" in cols else "", qty)
        if not date:
            problems.append(f"line {i}: unreadable date {r.get(cols['date'])!r}")
            continue
        if not ticker:
            problems.append(f"line {i}: no ticker")
            continue
        if not typ:
            problems.append(f"line {i}: cannot tell buy from sell "
                            f"({r.get(cols.get('type', '')) !r})")
            continue
        rec = {"date": date, "ticker": ticker, "type": typ}
        if qty is not None:
            rec["quantity"] = abs(qty)
        for f in ("price", "fees", "amount"):
            if f in cols:
                v = parse_num(r.get(cols[f]), decimal)
                if v is not None:
                    # Only `amount` keeps its sign; it is the one field whose sign
                    # carries meaning (money out of the account is negative).
                    rec[f] = v if f == "amount" else abs(v)
        if "id" in cols and (r.get(cols["id"]) or "").strip():
            rec["id"] = r[cols["id"]].strip()
        if typ != "dividend" and (rec.get("quantity") is None
                                  or rec.get("price") is None) \
                and rec.get("amount") is None:
            problems.append(f"line {i}: needs quantity and price, or an amount")
            continue
        rows.append(rec)
    return rows, problems, cols


def parse_map(items):
    out = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"--map wants field=header, got {item!r}")
        f, h = item.split("=", 1)
        f = f.strip().lower()
        if f not in FIELDS:
            raise SystemExit(f"--map: unknown field {f!r}; known: {', '.join(FIELDS)}")
        out[f] = h.strip()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Import a broker's CSV transaction export into Trans.")
    ap.add_argument("csv_file")
    ap.add_argument("--broker", required=True,
                    help="a short name for this account, e.g. fidelity. Yours to "
                         "choose; it does not have to be one the app knows.")
    ap.add_argument("--currency",
                    help="ISO code. Defaults to the broker's market if it is "
                         "registered in config.json, else USD.")
    ap.add_argument("--map", action="append", metavar="FIELD=HEADER",
                    help="state a column instead of guessing it. Repeatable.")
    ap.add_argument("--date-format", choices=("dmy", "mdy", "iso"),
                    help="day/month or month/day, for a file whose dates are all "
                         "valid either way. Only needed when the import says so.")
    ap.add_argument("--dry-run", action="store_true",
                    help="parse and report; write nothing.")
    a = ap.parse_args(argv)

    if not os.path.exists(a.csv_file):
        print(f"no such file: {a.csv_file}")
        return 1
    broker = a.broker.strip().lower()
    rec = B.get(broker)
    known = broker in B.all()
    print(f"reading {a.csv_file}")
    rows, problems, _cols = read_csv(a.csv_file, parse_map(a.map),
                                     date_order=getattr(a, "date_format", None))
    for p in problems[:20]:
        print(f"  ! {p}")
    if len(problems) > 20:
        print(f"  ! ... and {len(problems) - 20} more")
    if not rows:
        print("\nnothing usable in this file")
        return 1

    kinds = {}
    for r in rows:
        kinds[r["type"]] = kinds.get(r["type"], 0) + 1
    dates = sorted(r["date"] for r in rows)
    print(f"\n{len(rows)} transaction(s) for broker '{broker}'"
          + ("" if known else "  (not registered in config.json — that is fine)"))
    print(f"  {', '.join(f'{v} {k}' for k, v in sorted(kinds.items()))}")
    print(f"  {dates[0]} to {dates[-1]}, "
          f"{len({r['ticker'] for r in rows})} distinct tickers")
    if problems:
        print(f"  {len(problems)} row(s) skipped — listed above")

    if a.dry_run:
        print("\n--dry-run: nothing written")
        return 0

    os.makedirs(INBOX, exist_ok=True)
    path = os.path.join(INBOX, f"transactions_{broker}.json")
    with open(path, "w") as fh:
        json.dump({"kind": "transactions", "broker": broker,
                   "currency": a.currency or None,
                   "fetched_at": dt.datetime.now().isoformat(timespec="seconds"),
                   "data": rows}, fh)
    c = D.connect()
    try:
        import ingest as I
        total, files = I.run_inbox(c)
        print(f"\ningested {total} new row(s): {'; '.join(files)}")
        if total < len(rows):
            print(f"  {len(rows) - total} were already on file — re-importing an "
                  "overlapping export is safe and adds only what is new.")
        if not rec.get("market"):
            print(f"\n'{broker}' is not assigned to a market, so its holdings will not "
                  "appear under one. Add it to config.json to place it:")
            print(f'  "brokers": {{"{broker}": {{"label": "...", "market": "us"}}}}')
        print("\nTrades give cost basis, realised profit and XIRR. Current holdings and "
              "prices are separate — see docs/importing.md.")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
