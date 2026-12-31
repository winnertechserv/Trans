"""Load broker data into SQLite. Idempotent: re-running never duplicates rows.

Two entry points:
  bootstrap  - one-time load of the full history already fetched
  inbox      - ingest any envelope JSON dropped into sync/inbox/ by Claude Code
"""
# SPDX-License-Identifier: Apache-2.0
import json, os, sys, glob, csv, re, hashlib, collections, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db as D
import markets as MK
import config as CFG

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INBOX = os.path.join(ROOT, "sync", "inbox")
ARCHIVE = os.path.join(ROOT, "sync", "archive")

def _fill_date(o):
    ex = o.get("executions") or []
    if ex: return max(e["timestamp"] for e in ex)[:10]
    return (o.get("last_transaction_at") or o["created_at"])[:10]

def upsert_equity_orders(c, orders):
    n = 0
    for o in orders:
        q = float(o.get("cumulative_quantity") or 0)
        if q == 0: continue
        p = float(o.get("average_price") or 0)
        d = _fill_date(o); fees = float(o.get("fees") or 0)
        agent = o.get("placed_agent")
        # a DRIP buy is a dividend paid then immediately reinvested: record both legs
        if agent == "drip" and o["side"] == "buy":
            n += _ins(c, o["id"] + ":div", d, o["symbol"], "dividend", None, None, q * p, 0, "equity", agent)
        n += _ins(c, o["id"], d, o["symbol"], o["side"], q, p, None, fees, "equity", agent)
    return n

def upsert_crypto_orders(c, orders):
    n = 0
    for o in orders:
        q = float(o.get("cumulative_quantity") or 0)
        if q == 0: continue
        n += _ins(c, o["id"], o["created_at"][:10], o["currency_code"], o["side"],
                  q, float(o.get("average_price") or 0), None, 0, "crypto",
                  o.get("initiator_type"))
    return n

def upsert_kite_holdings(c, rows, asof=None):
    """Zerodha holdings. quantity can be 0 while shares are pledged or authorised for
    sale, so opening_quantity is the honest count of what is owned."""
    asof = asof or dt.date.today().isoformat()
    c.execute("DELETE FROM positions WHERE broker='zerodha'")
    n = 0
    for r in rows:
        sym = r.get("tradingsymbol")
        qty = r.get("opening_quantity")
        if qty in (None, 0):
            qty = (r.get("quantity") or 0) + (r.get("used_quantity") or 0)
        if not sym or not qty:
            continue
        # Normalise to the canonical symbol: Zerodha reports the NSE series code in
        # holdings but not in the tradebook (SOMECO-BE vs SOMECO), and renamed
        # companies keep their old symbol on old trades. Without this the trades and the
        # holding never join, and the position looks like it has no history.
        sym = MK.canonical_symbol(sym, CFG.ticker_aliases())
        c.execute("INSERT INTO positions(ticker,quantity,price,asset,asof,broker,"
                  "currency,exchange,avg_cost) VALUES(?,?,?,?,?,?,?,?,?)",
                  (sym, float(qty), float(r.get("last_price") or 0),
                   _kite_asset(sym), asof, "zerodha", "INR",
                   r.get("exchange"), float(r.get("average_price") or 0)))
        n += 1
    return n


def ingest_zerodha_tradebook(c, paths):
    """Zerodha Console tradebook CSVs -> transactions.

    Kite's API serves one day of orders, so this export is the only route to history.
    Four traps, all found in the real files:
      * The dedupe key must use the raw symbol, not the normalised one, or adding a
        rename later re-imports every affected trade under both names.
      * trade_id is NOT globally unique — one id has belonged to two trades in
        different companies a year apart. The dedupe key is (trade_id, date, symbol).
      * Symbols carry an NSE series code in holdings but not in the tradebook
        (SOMECO-BE vs SOMECO), and renamed companies keep the old symbol on old
        trades (OLDCO -> NEWCO), so both sides go through markets.canonical_symbol.
      * The EQ export holds equities only. Bonds and Sovereign Gold Bonds bought in the
        primary market never appear, and neither do shares received from demergers.
        Mutual funds come from a separate MF export in the same shape — handled here,
        keyed on ISIN because the fund name is not stable across Zerodha's own sources.
    """
    n = 0
    seen_files = []
    mf_names = {}
    aliases = CFG.ticker_aliases()
    for path in sorted(paths):
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        for r in rows:
            raw = (r.get("symbol") or "").strip().upper()
            qty = float(r.get("quantity") or 0)
            px = float(r.get("price") or 0)
            side = (r.get("trade_type") or "").strip().lower()
            date = (r.get("trade_date") or "")[:10]
            if not (qty and side in ("buy", "sell") and date):
                continue

            # Mutual fund exports share the equity schema but fill it differently:
            # segment is MF, `symbol` holds the fund's NAME rather than a ticker, and the
            # ISIN column is the only stable identifier. Names genuinely move — the same
            # INF000A01AA1 can be "EXAMPLE ACTIVE FUND" in the tradebook and "EXAMPLE MULTI
            # CAP FUND" from get_mf_holdings, and INF000B01BB2 is "DIRECT GROWTH" in one and
            # "DIRECT PLAN" in the other — so keying on the name would split one fund's
            # history in two. ISIN also matches how MF positions are already stored.
            if (r.get("segment") or "").strip().upper() == "MF":
                isin = (r.get("isin") or "").strip().upper()
                if not isin:
                    continue
                oid = f"zmf:{r.get('trade_id','')}:{date}:{isin}"
                n += _ins2(c, oid, date, isin, side, qty, px, None, 0.0,
                           "mf", "user", "zerodha", "INR")
                if raw:
                    mf_names.setdefault(isin, r.get("symbol").strip())
                continue

            sym = MK.canonical_symbol(raw, aliases)
            if not sym:
                continue
            # Key on the RAW symbol from the file, never the resolved one: resolution
            # depends on config ticker_aliases, and if that changes
            # the same trade would hash to a new id and import a second time. The raw
            # symbol is whatever Zerodha wrote and never moves. trade_id
            # alone is not unique: brokers reuse ids.
            oid = f"zt:{r.get('trade_id','')}:{date}:{raw}"
            n += _ins2(c, oid, date, sym, side, qty, px, None, 0.0,
                       _kite_asset(sym), "user", "zerodha", "INR")
        seen_files.append(f"{os.path.basename(path)}:{len(rows)}")
    # Only fill a name where none exists: get_mf_holdings runs against funds still held
    # and is the fresher source, so it wins. The tradebook is the only name available for
    # funds fully exited.
    today = dt.date.today().isoformat()
    for isin, fund in mf_names.items():
        c.execute("INSERT INTO fundamentals(ticker,asof,metric,value,text_value)"
                  " VALUES(?,?,?,NULL,?) ON CONFLICT(ticker,asof,metric) DO NOTHING",
                  (isin, today, "name", fund))
    c.commit()
    return n, seen_files


def upsert_kite_mf_holdings(c, rows, asof=None):
    """Kite get_mf_holdings() -> positions, as asset 'mf'.

    Mutual funds live outside the demat entirely, which is why they were invisible: the
    tradebook is the EQ segment and get_holdings() returns only demat stock. They are
    keyed on the ISIN Kite reports as `tradingsymbol` (INF000A01AA1) because that is the
    stable identifier across platforms — the same fund bought through another broker
    carries the same ISIN. The readable fund name is stored alongside as a `name` metric,
    the same way equity names are, so the UI shows the fund and not the ISIN.

    There is no order history: Kite exposes holdings only, so units and average cost come
    from the broker and these report no XIRR, like the SGBs.
    """
    asof = asof or dt.date.today().isoformat()
    n = 0
    for r in rows:
        isin = (r.get("tradingsymbol") or "").strip().upper()
        qty = r.get("quantity")
        if not isin or not qty:
            continue
        c.execute("INSERT INTO positions(ticker,quantity,price,asset,asof,broker,"
                  "currency,exchange,avg_cost) VALUES(?,?,?,?,?,?,?,?,?)"
                  " ON CONFLICT(broker,ticker) DO UPDATE SET quantity=excluded.quantity,"
                  " price=excluded.price,asof=excluded.asof,avg_cost=excluded.avg_cost,"
                  " asset=excluded.asset,exchange=excluded.exchange",
                  (isin, float(qty), float(r.get("last_price") or 0), "mf", asof,
                   "zerodha", "INR", "MF", float(r.get("average_price") or 0)))
        fund = (r.get("fund") or "").strip()
        if fund:
            c.execute("INSERT INTO fundamentals(ticker,asof,metric,value,text_value)"
                      " VALUES(?,?,?,NULL,?) ON CONFLICT(ticker,asof,metric)"
                      " DO UPDATE SET text_value=excluded.text_value",
                      (isin, asof, "name", fund))
        n += 1
    return n


def ingest_paytm_statements(c, paths):
    """Paytm Money MF statements (extracted text, or PDF via pdftotext) -> transactions.

    Paytm exposes no API, so the per-financial-year statement is the only route. Each is
    checked against its own Fresh Purchase and Withdrawal totals before anything is
    written: a statement that does not add up is skipped whole rather than imported
    partially, because a missing purchase silently inflates realised profit.

    There is no ISIN and no trade id. Holdings are keyed on folio plus a slug of the
    scheme name — a folio alone is not enough, since one SBI folio here carries three
    different schemes — and rows dedupe on the full content of the transaction plus an
    occurrence counter, which is stable across re-uploads of the same statements.
    """
    import hashlib
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import paytm as PM

    pw = os.environ.get("PAYTM_PDF_PASSWORD", "")
    rows, files, skipped, seen_text = [], [], [], set()   # rows: one list per statement
    for path in sorted(paths):
        if path.lower().endswith(".pdf"):
            import subprocess, tempfile
            with tempfile.NamedTemporaryFile(suffix=".txt") as tmp:
                cmd = ["pdftotext", "-layout"] + (["-upw", pw] if pw else []) + [path, tmp.name]
                try:
                    r = subprocess.run(cmd, capture_output=True, text=True)
                except FileNotFoundError:
                    skipped.append(f"{os.path.basename(path)}: pdftotext not installed"
                                   " (brew install poppler / apt install poppler-utils)")
                    continue
                if r.returncode:
                    skipped.append(f"{os.path.basename(path)}: {r.stderr.strip()[:60]}"
                                   " — set PAYTM_PDF_PASSWORD if it is protected")
                    continue
                text = open(tmp.name).read()
        else:
            text = open(path).read()

        h = hashlib.md5(text.encode()).hexdigest()
        if h in seen_text:                       # the same year handed over twice
            files.append(f"{os.path.basename(path)}:duplicate")
            continue
        seen_text.add(h)

        parsed, meta = PM.parse_text(text)
        ok, detail = PM.check(parsed, meta)
        if not ok:
            skipped.append(f"{os.path.basename(path)}: FY{meta.get('fy','?')} totals "
                           f"{detail['buy']:.0f}/{detail['sell']:.0f} vs stated "
                           f"{detail['stated_buy']}/{detail['stated_sell']}")
            continue
        rows.append([r for r in parsed if r["status"] == "Confirmed"])
        files.append(f"FY{meta.get('fy','?')}:{detail['rows']}")

    # Names must be reconciled across the whole batch before anything is keyed on them.
    flat = [r for one in rows for r in one]
    if flat:
        PM.canonicalise(flat)

    # Statements have no trade id, so a row is identified by its own content plus an
    # occurrence number. Counting occurrences across the whole batch would turn a
    # re-handed statement into duplicate transactions — and the same year does arrive
    # twice, with a different generation timestamp in the footer so the files are not
    # byte-identical. Count within each statement and keep the highest, which is what
    # overlapping statements of the same period mean.
    best, sample = {}, {}
    for one in rows:
        seen_here = collections.Counter()
        for r in sorted(one, key=lambda x: (x["date"], x["folio"], x["scheme"], x["amount"])):
            tick = _paytm_ticker(r["folio"], r["scheme"])
            key = (tick, r["date"], r["type"], round(r["units"], 4), round(r["amount"], 2))
            seen_here[key] += 1
            sample[key] = (r, tick)
        for k, v in seen_here.items():
            best[k] = max(best.get(k, 0), v)

    n = 0
    names = {}
    for key, times in best.items():
        r, tick = sample[key]
        names[tick] = r["scheme"]
        for j in range(1, times + 1):
            oid = "pm:%s:%s:%s:%.4f:%.2f:%d" % (tick, r["date"], r["type"],
                                                r["units"], r["amount"], j)
            n += _ins2(c, oid, r["date"], tick, r["type"], r["units"], r["nav"],
                       None, 0.0, "mf", "user", "paytm", "INR")

    today = dt.date.today().isoformat()
    for tick, nm in names.items():
        c.execute("INSERT INTO fundamentals(ticker,asof,metric,value,text_value)"
                  " VALUES(?,?,?,NULL,?) ON CONFLICT(ticker,asof,metric) DO NOTHING",
                  (tick, today, "name", nm))
    c.commit()
    _rebuild_paytm_positions(c)
    return n, files + [f"SKIPPED {x}" for x in skipped]


def _paytm_ticker(folio, scheme):
    """Folio, a readable slug, and a hash of the full scheme name.

    The slug alone is not enough: one folio can hold five schemes from one fund house
    whose names agree for well past ten characters, and truncating merged all five into
    one holding. The hash makes the key exact; the slug keeps it recognisable in a log.
    """
    import hashlib
    norm = re.sub(r"[^A-Za-z0-9]", "", scheme).upper()
    return f"PM{folio}-{norm[:10]}{hashlib.md5(norm.encode()).hexdigest()[:4].upper()}"


def _rebuild_paytm_positions(c):
    """Paytm reports no holdings, so derive them from the transactions.

    Units are what was bought less what was sold. There is no live NAV either, so the
    mark is the NAV of the most recent transaction in that scheme and `asof` records its
    date — for anything still on a monthly SIP that is days old, and for a fund left
    untouched for years the staleness is visible rather than hidden.
    """
    agg = {}
    for r in c.execute("SELECT ticker,date,type,quantity,price FROM transactions"
                       " WHERE broker='paytm' ORDER BY date,id"):
        a = agg.setdefault(r["ticker"], {"u": 0.0, "nav": 0.0, "asof": ""})
        a["u"] += r["quantity"] if r["type"] == "buy" else -r["quantity"]
        if r["date"] >= a["asof"]:
            a["asof"], a["nav"] = r["date"], r["price"]
    c.execute("DELETE FROM positions WHERE broker='paytm'")
    for tick, a in agg.items():
        if a["u"] <= 1e-6:
            continue
        c.execute("INSERT INTO positions(ticker,quantity,price,asset,asof,broker,"
                  "currency,exchange,avg_cost) VALUES(?,?,?,?,?,?,?,?,NULL)",
                  (tick, a["u"], a["nav"], "mf", a["asof"], "paytm", "INR", "MF"))
    c.commit()
    return len(agg)


def _kite_asset(sym):
    """Not everything in an Indian demat is a stock — Sovereign Gold Bonds and listed
    bonds sit alongside equities and must not be sector-classified as companies."""
    s = (sym or "").upper()
    if s.startswith("SGB"):
        return "sgb"
    if s[:1].isdigit():
        return "bond"
    return "equity"


def _ins(c, oid, date, ticker, typ, qty, price, amount, fees, asset, agent):
    return _ins2(c, oid, date, ticker, typ, qty, price, amount, fees, asset, agent,
                 "robinhood", "USD")


def _ins2(c, oid, date, ticker, typ, qty, price, amount, fees, asset, agent,
          broker, currency):
    cur = c.execute(
        "INSERT OR IGNORE INTO transactions(order_id,date,ticker,type,quantity,price,"
        "amount,fees,asset,agent,broker,currency) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (oid, date, ticker, typ, qty, price, amount, fees, asset, agent, broker, currency))
    return cur.rowcount

def _asset_of(ticker, explicit=None, known_crypto=()):
    """Crypto vs equity. Prefer the envelope's own field; then what the database already
    knows (`known_crypto`, from the caller); then the sector map in config (sector
    'crypto'); otherwise assume equity. No hardcoded coin list — this file is committed
    and should not imply what anyone holds."""
    if explicit in ("crypto", "equity"):
        return explicit
    if ticker in known_crypto:
        return "crypto"
    try:
        import sectors as _S
        if _S.sector_of(ticker) == "crypto":
            return "crypto"
    except Exception:
        pass
    return "equity"

def currency_of(broker, explicit=None):
    """The currency a broker's rows are denominated in.

    Resolved registry-first rather than guessed from the name. This used to read
    `"USD" if broker == "robinhood" else "INR"`, which quietly meant that any broker
    the author had not heard of reported in rupees — fine for two known integrations,
    wrong for the first person to import their own.
    """
    if explicit:
        return str(explicit).upper()
    try:
        import brokers as B, markets as MK
        mk = B.get(broker).get("market")
        if mk:
            return MK.get(mk)["currency"]
    except Exception:
        pass
    return "USD"


def upsert_positions(c, rows, asof=None, broker=None, currency=None):
    """Replace one broker's positions. A snapshot is authoritative for its own broker
    only — it says nothing about the others.

    This used to `DELETE FROM positions` outright, which was right when there was one
    source and became silent data loss the moment a second market existed: a sync for
    one market deleted every holding of the other, and nothing complained because the
    numbers it was checked against were perfectly correct.

    `broker` is required in the envelope. It used to default, which meant a payload that
    forgot to say would delete someone else's holdings and replace them with its own.
    """
    if not broker:
        raise ValueError("positions envelope must name its broker")
    asof = asof or dt.date.today().isoformat()
    cur = currency_of(broker, currency)
    # A row that does not say crypto or equity is judged by what this broker's own
    # history already records for the ticker, before the config sector map. Leaning on
    # the map alone turned a coin into an equity on a machine whose config.json lacked it,
    # which then dropped it from the crypto quote request of every later sync. Read
    # before the DELETE so the outgoing snapshot can still testify.
    known_crypto = {r[0] for r in c.execute(
        "SELECT ticker FROM transactions WHERE broker=? AND asset='crypto'"
        " UNION SELECT ticker FROM positions WHERE broker=? AND asset='crypto'",
        (broker, broker))}
    c.execute("DELETE FROM positions WHERE broker=?", (broker,))
    for r in rows:
        c.execute("INSERT INTO positions(ticker,quantity,price,asset,asof,broker,"
                  "currency,exchange,avg_cost) VALUES(?,?,?,?,?,?,?,?,?)",
                  (r["ticker"], float(r["quantity"]), float(r["price"]),
                   _asset_of(r["ticker"], r.get("asset"), known_crypto),
                   r.get("asof") or asof, broker,
                   currency_of(broker, r.get("currency") or cur), r.get("exchange"),
                   float(r["avg_cost"]) if r.get("avg_cost") is not None else None))
    return len(rows)


# What a transaction row may say. Everything outside this is ignored rather than
# silently written somewhere unexpected.
TX_TYPES = ("buy", "sell", "dividend")


def upsert_transactions(c, rows, broker=None, currency=None):
    """The broker-neutral way in: a list of trades, from anywhere.

    Every other handler in this module is shaped like one provider's API response.
    This one is shaped like the table, so a user whose broker has no integration — no
    MCP, no API, nothing but a CSV they downloaded — has a first-class route in rather
    than a reason to go away. `app/import_csv.py` produces exactly this.

    Each row: date, ticker, type (buy/sell/dividend), and then quantity and price, or
    amount for a dividend. `id` is optional and becomes the dedupe key; without one a
    key is derived from the row's own contents, so re-importing an overlapping export
    adds nothing. Deliberately derived from the values rather than from a row number:
    exports are commonly re-downloaded with a different date range, and a positional
    key would duplicate every row the second time.
    """
    # Checked once, before anything is written. Left to the per-row handler below it
    # became "every row skipped", which reads as an empty file rather than as a
    # payload that forgot to say where it came from.
    if not broker and not all(r.get("broker") for r in rows):
        raise ValueError("transactions envelope must name its broker")
    n, skipped = 0, []
    for i, r in enumerate(rows):
        try:
            typ = str(r.get("type") or "").strip().lower()
            if typ in ("b", "buy", "bought", "purchase"):
                typ = "buy"
            elif typ in ("s", "sell", "sold", "sale"):
                typ = "sell"
            elif typ in ("div", "dividend"):
                typ = "dividend"
            if typ not in TX_TYPES:
                skipped.append(f"row {i + 1}: unknown type {r.get('type')!r}")
                continue
            date = str(r["date"])[:10]
            dt.date.fromisoformat(date)              # refuse an unparseable date now
            ticker = str(r["ticker"]).strip().upper()
            if not ticker:
                raise ValueError("blank ticker")
            qty = float(r["quantity"]) if r.get("quantity") is not None else None
            px = float(r["price"]) if r.get("price") is not None else None
            fees = float(r.get("fees") or 0.0)
            amt = r.get("amount")
            if amt is None and qty is not None and px is not None:
                # Sign convention matches the rest of the table: money out is negative.
                amt = (-qty * px - fees) if typ == "buy" else (qty * px - fees)
            amt = float(amt) if amt is not None else None
            bk = str(r.get("broker") or broker or "").strip().lower()
            if not bk:
                raise ValueError("no broker given, on the row or the envelope")
            oid = str(r.get("id") or "").strip() or "csv:" + hashlib.sha1(
                "|".join(str(x) for x in (bk, date, ticker, typ, qty, px, amt)
                         ).encode()).hexdigest()[:20]
            n += _ins2(c, oid, date, ticker, typ, qty, px, amt, fees,
                       _asset_of(ticker, r.get("asset")), r.get("agent") or "user",
                       bk, currency_of(bk, r.get("currency") or currency))
        except (KeyError, TypeError, ValueError) as e:
            skipped.append(f"row {i + 1}: {e}")
    if skipped:
        _log(c, "transactions", "warn", n,
             f"{len(skipped)} row(s) skipped: " + "; ".join(skipped[:5]))
    return n

def upsert_fundamentals(c, rows, asof=None, source=None):
    """Write metric rows. `source` says where the figures came from.

    Provenance matters here in a way it does not for an order: the same metric can
    arrive from a filing or from a data vendor's normalised version of that filing, and
    the two are not interchangeable. A row carries its own `source` if it has one,
    otherwise the envelope's. Neither means unknown, and unknown is stored as unknown —
    the one thing not to do is let a missing label default to the stricter source.
    """
    asof = asof or dt.date.today().isoformat()
    n = 0
    for r in rows:
        v = r.get("value"); tv = r.get("text_value")
        try: v = float(v) if v is not None else None
        except (TypeError, ValueError): tv, v = str(v), None
        src = r.get("source") or source
        c.execute("INSERT INTO fundamentals(ticker,asof,metric,value,text_value,source)"
                  " VALUES(?,?,?,?,?,?)"
                  " ON CONFLICT(ticker,asof,metric) DO UPDATE SET value=excluded.value,"
                  " text_value=excluded.text_value,"
                  # An overwrite that cannot say where it came from must not inherit the
                  # label of the figure it replaced.
                  " source=excluded.source",
                  (r["ticker"], r.get("asof", asof), r["metric"], v, tv, src))
        n += 1
    return n

def upsert_quotes(c, rows, date=None):
    date = date or dt.date.today().isoformat()
    n = 0
    for r in rows:
        c.execute("INSERT INTO quotes(ticker,date,price,prev_close) VALUES(?,?,?,?)"
                  " ON CONFLICT(ticker,date) DO UPDATE SET price=excluded.price,"
                  " prev_close=excluded.prev_close",
                  (r["ticker"], r.get("date", date), float(r["price"]),
                   float(r["prev_close"]) if r.get("prev_close") is not None else None))
        n += 1
    return n

def upsert_kite_trades(c, rows):
    """Kite get_trades() -> transactions.

    Kite serves only the current day, so this captures same-day fills that would
    otherwise wait for the next Console tradebook export. The dedupe key is
    deliberately IDENTICAL to ingest_zerodha_tradebook's —
    zt:<trade_id>:<date>:<raw symbol> — so a trade seen here first and in a later
    CSV second lands once, not twice.

    That identity assumes the API's trade_id is the same value the Console export
    prints for the same fill. It is the documented id in both, but it has not been
    verified against a live same-day fill here; if a day's trades ever appear twice
    (once from MCP, once from the CSV), this assumption is why.

    Field names differ from the CSV: tradingsymbol/transaction_type/average_price
    rather than symbol/trade_type/price, and the date comes from a fill timestamp.
    """
    n = 0
    aliases = CFG.ticker_aliases()
    for r in rows or []:
        raw = (r.get("tradingsymbol") or r.get("symbol") or "").strip().upper()
        side = (r.get("transaction_type") or r.get("trade_type") or "").strip().lower()
        qty = float(r.get("quantity") or 0)
        px = float(r.get("average_price") or r.get("price") or 0)
        ts = (r.get("fill_timestamp") or r.get("exchange_timestamp")
              or r.get("order_timestamp") or r.get("trade_date") or "")
        date = str(ts)[:10]
        if not (raw and qty and side in ("buy", "sell") and date):
            continue
        sym = MK.canonical_symbol(raw, aliases)
        if not sym:
            continue
        oid = f"zt:{r.get('trade_id','')}:{date}:{raw}"
        n += _ins2(c, oid, date, sym, side, qty, px, None, 0.0,
                   _kite_asset(sym), "user", "zerodha", "INR")
    return n

HANDLERS = {
    "orders_equity": upsert_equity_orders, "orders_crypto": upsert_crypto_orders,
    "kite_holdings": upsert_kite_holdings, "kite_mf_holdings": upsert_kite_mf_holdings,
    "kite_trades": upsert_kite_trades,
    "positions": upsert_positions, "fundamentals": upsert_fundamentals,
    "quotes": upsert_quotes, "transactions": upsert_transactions,
}

def ingest_envelope(c, env):
    kind = env.get("kind")
    if kind not in HANDLERS: raise ValueError(f"unknown kind: {kind}")
    # Fundamentals are the one kind whose origin is not implied by the kind itself:
    # the same six cash-flow lines come from SEC filing facts or from Yahoo depending
    # on who wrote the envelope, so the envelope says which rather than the reader
    # guessing from the market.
    if kind == "fundamentals":
        return upsert_fundamentals(c, env["data"], source=env.get("source"))
    # The two broker-neutral kinds carry their own broker and currency, because nothing
    # about the payload implies them. Guessing from the market would be wrong for the
    # user whose broker this app has never heard of, which is the case they exist for.
    if kind in ("positions", "transactions"):
        return HANDLERS[kind](c, env["data"], broker=env.get("broker"),
                              currency=env.get("currency"))
    return HANDLERS[kind](c, env["data"])

def run_inbox(c):
    # Created here rather than relied upon from the checkout: git does not track empty
    # directories, so `sync/archive` exists in a clone only as long as a .gitkeep survives —
    # and one history rewrite removed it. Without this the first import inserts its rows and
    # then dies moving the file, which looks like a parsing failure and is not one.
    # Not on import, though: the public demo loads this file and may not write here.
    for d in (INBOX, ARCHIVE):
        os.makedirs(d, exist_ok=True)
    total, files = 0, []
    handled = set()
    # Leading "*" on purpose: an export saved or re-copied with a prefix
    # (20260903T153914_tradebook-....csv, the archiver's own stamp) used to miss
    # a bare "tradebook-*.csv" glob and be skipped in silence. Re-ingesting is
    # always safe — dedupe is INSERT OR IGNORE on the raw trade key.
    csvs = sorted(glob.glob(os.path.join(INBOX, "*tradebook-*.csv")))
    if csvs:
        n, seen = ingest_zerodha_tradebook(c, csvs)
        total += n
        files.append(f"zerodha tradebook x{len(csvs)}:+{n}")
        handled.update(csvs)
        for p in csvs:
            os.replace(p, os.path.join(ARCHIVE,
                       dt.datetime.now().strftime("%Y%m%dT%H%M%S_") + os.path.basename(p)))
    pm = sorted(glob.glob(os.path.join(INBOX, "*Transactions_*.pdf"))
                + glob.glob(os.path.join(INBOX, "*paytm*.pdf"))
                + glob.glob(os.path.join(INBOX, "*paytm*.txt")))
    if pm:
        n, det = ingest_paytm_statements(c, pm)
        total += n
        files.append(f"paytm x{len(pm)}:+{n} [{'; '.join(det)}]")
        handled.update(pm)
        for p in pm:
            os.replace(p, os.path.join(ARCHIVE,
                       dt.datetime.now().strftime("%Y%m%dT%H%M%S_") + os.path.basename(p)))
    for f in sorted(glob.glob(os.path.join(INBOX, "*.json"))):
        env = json.load(open(f))
        try:
            n = ingest_envelope(c, env); c.commit()
        except Exception as e:
            _log(c, "inbox", "error", 0, f"{os.path.basename(f)}: {e}"); continue
        total += n; files.append(f"{os.path.basename(f)}:{env['kind']}:+{n}")
        handled.add(f)
        os.replace(f, os.path.join(ARCHIVE, dt.datetime.now().strftime("%Y%m%dT%H%M%S_") + os.path.basename(f)))

    # Anything still sitting here matched no handler. Saying so is the whole
    # point: a mis-named export used to leave "ingested: 0" and no clue why.
    leftover = sorted(
        q for q in glob.glob(os.path.join(INBOX, "*"))
        if os.path.isfile(q) and q not in handled
        and os.path.basename(q) not in (".gitkeep", ".DS_Store")
    )
    if leftover:
        names = ", ".join(os.path.basename(q) for q in leftover)
        files.append(f"IGNORED x{len(leftover)} (no handler): {names}")
        _log(c, "inbox", "warn", 0, f"unrecognised files left in inbox: {names}")

    _log(c, "inbox", "ok", total, "; ".join(files) or "no files")
    return total, files

def _log(c, kind, status, rows, detail):
    c.execute("INSERT INTO sync_runs(ts,kind,status,rows_added,detail) VALUES(?,?,?,?,?)",
              (dt.datetime.now().isoformat(timespec="seconds"), kind, status, rows, detail)); c.commit()

def bootstrap(c):
    """Bootstrap == ingest whatever envelopes Claude Code left in sync/inbox/.

    Deliberately the same code path as a daily sync, so a fresh clone needs no
    pre-seeded data files (they would be personal data and are gitignored).
    """
    pending = glob.glob(os.path.join(INBOX, "*.json"))
    if not pending:
        raise SystemExit(
            "sync/inbox/ is empty — nothing to bootstrap from.\n"
            "Open Claude Code in this folder and say: bootstrap\n"
            "(it follows sync/prompts/bootstrap.txt and writes envelopes here)")
    total, files = run_inbox(c)
    _log(c, "bootstrap", "ok", total, f"{len(pending)} envelope(s)")
    return total

def remap_symbols(c):
    """Re-apply canonical_symbol to stored Zerodha rows.

    Dedupe is INSERT OR IGNORE, so a trade already in the table is skipped whole — a
    rename added to config ticker_aliases after the import does not
    reach it. Re-uploading the CSV will not help either, and should not: the dedupe key
    is the raw symbol precisely so that re-uploads stay no-ops. This walks the existing
    rows instead. Safe to run repeatedly; it only ever rewrites the ticker column.
    """
    al = CFG.ticker_aliases()
    moved = []
    for table, extra in (("transactions", ""), ("positions", "")):
        # Alias rowid: `transactions` has its own `id` column, which shadows rowid in the
        # result set, so selecting it unaliased returns the id under the wrong key.
        for r in c.execute(f"SELECT rowid AS rid, ticker FROM {table}"
                           " WHERE broker='zerodha'").fetchall():
            canon = MK.canonical_symbol(r["ticker"], al)
            if canon != r["ticker"]:
                c.execute(f"UPDATE {table} SET ticker=? WHERE rowid=?", (canon, r["rid"]))
                moved.append(f"{table}: {r['ticker']} -> {canon}")
    c.commit()
    return moved


if __name__ == "__main__":
    c = D.init()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "inbox"
    if cmd == "bootstrap":
        print("transaction rows inserted:", bootstrap(c))
    elif cmd == "remap":
        m = remap_symbols(c)
        print(f"remapped {len(m)} row(s)")
        for line in m[:20]:
            print("  " + line)
        sys.exit(0)
    else:
        t, f = run_inbox(c); print("ingested:", t, f)
    for r in c.execute("SELECT type,COUNT(*) n,ROUND(SUM(COALESCE(amount,quantity*price)),2) v"
                       " FROM transactions GROUP BY type"):
        print(f"  {r['type']:9} {r['n']:>6} rows  ${r['v']:>12,.2f}")
    print("  positions:", c.execute("SELECT COUNT(*) n FROM positions").fetchone()["n"])
