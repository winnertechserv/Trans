# SPDX-License-Identifier: Apache-2.0
"""Company figures from Yahoo: fills what is missing, and refreshes ratios when asked.

Reads Yahoo through yfinance, as a subprocess like every other Yahoo call here.

**Fill** never replaces a figure already on file for a holding, because it may have been
read off a filing and a vendor's version is a step further from the source. A watched
stock has no other route in, so its own Yahoo figures are brought up to date.

**Refresh** writes today's P/E, margins, debt and the like beside the old ones, which stay
as history. It leaves yearly statements alone, and anything labelled as from a filing
except debt, which it only replaces like for like (see `_long_debt`). Both also store
the next results date.

Debt here is not measured quite the way the SEC route measures it. Yahoo counts all
borrowing, usually with leases; the filing route takes long-term debt only. Each figure
keeps its source so a screen can say which one it is showing.

    python3 app/figures.py [us|in] [--dry-run | --refresh]
"""
import datetime as dt, json, os, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import history as H, markets as MK, sectors as S, valuation as V, yahoo_valuations as YV

SOURCE = "yahoo"
DERIVED = "yahoo_est"          # per-share figures worked out here; see valuation.SOURCE_DETAIL
LONG_DEBT = "yahoo_lt"         # long-term debt over equity, from the quarterly balance sheet
# Markets whose unlabelled debt figures came from filings, as long-term debt only.
LONG_DEBT_MARKETS = {"us"}
NEXT, NEXT_EST = "next_earnings", "next_earnings_est"
NEEDED = ("pe", "debt_to_equity")
LENDER_SECTORS = {"bank", "financials", "bdc"}

_WORKER = r'''
import datetime as dt, json, sys
from zoneinfo import ZoneInfo
import yfinance as yf
LONG = set(json.loads(sys.argv[4]))
MAP, DERIVE, WANT = json.loads(sys.argv[1]), set(json.loads(sys.argv[2])), sys.argv[3]
num = lambda v: isinstance(v, (int, float)) and v == v and abs(v) != float("inf")
info, rows, problems = {}, [], {}
for arg in sys.argv[5:]:
    t, syms = arg.split("=", 1)
    for sym in syms.split("|"):
        try:
            tk = yf.Ticker(sym)
            i = tk.get_info() or {}
        except Exception as e:
            problems[t] = ("%s: %s" % (type(e).__name__, e))[:140]
            continue
        if not i.get("quoteType") or i.get("quoteType") == "NONE" or not (
                num(i.get("regularMarketPrice")) or num(i.get("previousClose"))):
            problems[t] = "Yahoo does not list " + sym
            continue
        problems.pop(t, None)
        info[t] = {"symbol": sym, "quote_type": i["quoteType"],
                   "name": i.get("longName") or i.get("shortName")}
        got = {}
        for k, (metric, scale) in MAP.items():
            if num(i.get(k)):
                got[metric] = i[k] * scale
        # Statements in one currency against a price in another: the ratio is nonsense.
        if i.get("financialCurrency") and i["financialCurrency"] != WANT:
            for m in ("pb", "revenue"):
                got.pop(m, None)
        if t in LONG and i["quoteType"] == "EQUITY":
            got.pop("debt_to_equity", None)
            try:
                b = tk.quarterly_balance_sheet
                col = b.columns[0]
                eq, debt = float(b.loc["Stockholders Equity", col]), float(b.loc["Long Term Debt", col])
                if eq <= 0:
                    got["equity_negative"] = 1.0
                elif debt == debt and eq == eq:
                    rows.append({"ticker": t, "metric": "debt_to_equity", "value": debt / eq,
                                 "source": "yahoo_lt"})
            except Exception:
                pass
        # Yahoo leaves the ratio out for a company with no debt and for one whose
        # equity is negative. Those are opposite answers, so read the balance sheet.
        if t not in LONG and "debt_to_equity" not in got and i["quoteType"] == "EQUITY":
            try:
                b = tk.balance_sheet
                cell = lambda n: next((float(v) for v in b.loc[n] if v == v), None) if n in b.index else None
                eq, debt = cell("Stockholders Equity"), cell("Total Debt")
                if eq is not None and eq <= 0:
                    got["equity_negative"] = 1.0
                elif eq and debt is not None:
                    got["debt_to_equity"] = debt / eq
            except Exception:
                pass
        rows += [{"ticker": t, "metric": m, "value": v} for m, v in got.items()]
        # The next results date, on the exchange's calendar. Yahoo keeps the last one in
        # the same fields, so only a date still to come counts.
        try:
            z = ZoneInfo(i.get("exchangeTimezoneName") or "UTC")
            days = sorted(d for d in (dt.datetime.fromtimestamp(i[k], z).date() for k in
                          ("earningsTimestamp", "earningsTimestampStart") if num(i.get(k)))
                          if d >= dt.datetime.now(z).date())
            if days and i["quoteType"] == "EQUITY":
                rows += [{"ticker": t, "metric": "next_earnings", "text_value": str(days[0])},
                         {"ticker": t, "metric": "next_earnings_est",
                          "value": 0.0 if i.get("isEarningsDateEstimate") is False else 1.0}]
        except Exception:
            pass
        # Yahoo's statements stopped carrying diluted EPS and share rows in late 2026.
        # Net income over year-end shares lands within about 1% of the reported figure,
        # and both are already split-adjusted. Same-currency companies only: an ADR's
        # shares are not the company's.
        if t in DERIVE and i["quoteType"] == "EQUITY" and i.get("financialCurrency") == WANT:
            try:
                inc, b = tk.income_stmt, tk.balance_sheet
                ni, sh = inc.loc["Net Income Common Stockholders"], b.loc["Ordinary Shares Number"]
                for col in ni.index:
                    if col in sh.index and ni[col] == ni[col] and sh[col] == sh[col] and sh[col] > 0:
                        for m, v in (("eps_diluted", ni[col] / sh[col]), ("shares_diluted", sh[col])):
                            rows.append({"ticker": t, "metric": m, "value": float(v),
                                         "asof": str(col)[:10], "source": "yahoo_est"})
            except Exception:
                pass
        for m, k in (("name", "longName"), ("yahoo_sector", "sector")):
            if i.get(k):
                rows.append({"ticker": t, "metric": m, "text_value": i[k]})
        break
print(json.dumps({"info": info, "rows": rows, "problems": problems}))
'''


def _run(args, derive, currency, long_debt=(), timeout=240):
    vp = YV.venv_python()
    if not vp:
        return None, ("yfinance is not installed. Run: python3 -m venv tools/.venv && "
                      "tools/.venv/bin/pip install yfinance")
    from local_sync import INFO_MAP
    try:
        p = subprocess.run([vp, "-c", _WORKER, json.dumps(INFO_MAP),
                            json.dumps(sorted(derive)), currency,
                            json.dumps(sorted(long_debt))] + args,
                           capture_output=True, text=True, timeout=timeout)
        return json.loads(p.stdout.strip().splitlines()[-1]), None
    except subprocess.TimeoutExpired:
        return None, f"Yahoo did not answer within {timeout}s"
    except (ValueError, IndexError):
        return None, ((p.stderr or "").strip().splitlines() or ["no answer from Yahoo"])[-1][:140]


def on_file(c, ticker, metric):
    """The newest stored row for one metric, or None."""
    return c.execute("SELECT value, asof, source FROM fundamentals WHERE ticker=? AND"
                     " metric=? AND value IS NOT NULL ORDER BY asof DESC LIMIT 1",
                     (ticker, metric)).fetchone()


def is_lender(c, ticker):
    """Borrowing is a lender's raw material, so a debt limit says nothing about one. The
    user's own sector decides; Yahoo's stands in where there is none."""
    s = S.sector_of(ticker)
    if s != "unknown":
        return s in LENDER_SECTORS
    r = c.execute("SELECT text_value FROM fundamentals WHERE ticker=? AND"
                  " metric='yahoo_sector' ORDER BY asof DESC LIMIT 1", (ticker,)).fetchone()
    return bool(r) and r["text_value"] == "Financial Services"


def missing(c, market):
    """{ticker: [what is not on file]} for held companies and watched stocks."""
    import watch as W
    out = {}
    for t in [t for t, _ in YV.holdings(c, market)] + W.tickers(c, market):
        lack = [m for m in NEEDED if not on_file(c, t, m)
                and not (m == "debt_to_equity"
                         and (is_lender(c, t) or on_file(c, t, "equity_negative")))]
        if not on_file(c, t, "eps_diluted"):
            lack.append("eps_diluted")
        if lack:
            out[t] = lack
    return out


def fetch(c, market, tickers, chunk=8, statements=None, long_debt=()):
    """{info, rows, problems}. Writes nothing. `statements` limits which tickers also
    have their yearly statements pulled; None means all of them."""
    out = {"info": {}, "rows": [], "problems": {}}
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        args = [f"{t}={'|'.join(H.candidates(c, t, market))}" for t in part]
        got, err = _run(args, {t for t in part if statements is None or t in statements},
                        MK.get(market)["currency"], [t for t in part if t in long_debt])
        if err:
            out["problems"].update({t: err for t in part})
            continue
        for k in ("info", "problems"):
            out[k].update(got[k])
        out["rows"] += got["rows"]
    pairs = [(t, x["symbol"]) for t, x in out["info"].items()
             if x["quote_type"] == "EQUITY" and (statements is None or t in statements)]
    if pairs:
        rows, bad = YV.fetch(pairs, log=lambda m: None, currency=MK.get(market)["currency"])
        # A reported per-share figure beats a worked-out one, for the whole series.
        real = {(r["ticker"], r["metric"]) for r in rows}
        out["rows"] = [r for r in out["rows"] if r.get("source") != DERIVED
                       or (r["ticker"], r["metric"]) not in real] + rows
        out["problems"].update(bad)
    return out


def store(c, got, refresh=(), ratios=()):
    """Write fetched rows, skipping any figure already on file. -> rows written.

    For a ticker in `refresh`, a figure that itself came from Yahoo may be replaced.
    Decided once per metric before anything is written, so the first year of a series
    does not make the rest of that series look like it was already there. For one in
    `ratios`, today's ratio is written beside the older figure, whatever it came from.
    """
    import ingest as I
    from local_sync import INFO_MAP
    ratio, today = {m for m, _ in INFO_MAP.values()} | {"equity_negative"}, dt.date.today().isoformat()
    allow, keep = {}, []
    for r in got["rows"]:
        k = (r["ticker"], r["metric"])
        if k not in allow:
            have = c.execute("SELECT source, asof FROM fundamentals WHERE ticker=? AND metric=?"
                             " AND (value IS NOT NULL OR text_value IS NOT NULL)"
                             " ORDER BY asof DESC LIMIT 1", k).fetchone()
            ours = have is not None and have["source"] in (SOURCE, DERIVED, LONG_DEBT)
            debt = r["metric"] == "debt_to_equity"
            allow[k] = (have is None or r["metric"] in (NEXT, NEXT_EST)
                        or (r["ticker"] in refresh and ours)
                        or (r["ticker"] in ratios and r["metric"] in ratio
                            and (ours or have["asof"] < today)
                            and (debt or have["source"] != "sec")))
        if allow[k]:
            keep.append(r)
    n = I.upsert_fundamentals(c, keep, source=SOURCE)
    c.commit()
    return n


def fill(c, market, fetcher=fetch):
    """Fetch and store everything missing. -> {asked, rows, still, problems}"""
    import watch as W, db as D
    market = MK.get(market)["key"]
    gaps = missing(c, market)
    if not gaps:
        return {"asked": 0, "rows": 0, "still": {}, "problems": {}}
    got = fetcher(c, market, sorted(gaps),
                  statements={t for t, m in gaps.items() if "eps_diluted" in m})
    n = store(c, got, refresh=set(W.tickers(c, market)))
    D.log_tokens(c, "company_figures", "local", note=f"{market}: {n} rows from Yahoo")
    return {"asked": len(gaps), "rows": n, "still": missing(c, market),
            "problems": got["problems"]}


def _long_debt(c, market, tickers):
    """Which of these hold a long-term-debt figure, so its replacement must be one too.
    Yahoo's ready-made ratio counts all borrowing and would read as a jump in debt."""
    out = set()
    for t in tickers:
        r = on_file(c, t, "debt_to_equity")
        if r and (r["source"] in ("sec", LONG_DEBT) or (not r["source"] and market in LONG_DEBT_MARKETS)):
            out.add(t)
    return out


def refresh(c, market, fetcher=fetch):
    """Today's ratios and next results date for every company held or watched, and
    anything missing. -> the same shape as fill()."""
    import watch as W, db as D
    market = MK.get(market)["key"]
    ts = sorted({t for t, _ in YV.holdings(c, market)} | set(W.tickers(c, market)))
    if not ts:
        return {"asked": 0, "rows": 0, "still": {}, "problems": {}}
    gaps = missing(c, market)
    got = fetcher(c, market, ts, statements={t for t, m in gaps.items() if "eps_diluted" in m},
                  long_debt=_long_debt(c, market, ts))
    n = store(c, got, refresh=set(W.tickers(c, market)), ratios=set(ts))
    D.log_tokens(c, "company_figures", "local", note=f"{market}: {n} rows refreshed from Yahoo")
    return {"asked": len(ts), "rows": n, "still": missing(c, market),
            # A company whose statements were refused still had its ratios read.
            "problems": {t: w for t, w in got["problems"].items() if t not in got["info"]}}


def next_results(c, ticker, today=None):
    """{date, estimated, days} for results still to come, or None."""
    today = today or dt.date.today()
    r = c.execute("SELECT text_value FROM fundamentals WHERE ticker=? AND metric=?"
                  " ORDER BY asof DESC LIMIT 1", (ticker, NEXT)).fetchone()
    try:
        d = dt.date.fromisoformat(r["text_value"])
    except (TypeError, ValueError):
        return None
    if d < today:
        return None
    e = on_file(c, ticker, NEXT_EST)
    return {"date": d.isoformat(), "estimated": not e or bool(e["value"]), "days": (d - today).days}


def pe_age(c, tickers):
    """{oldest, newest} date of the P/E each of these has on file. P/E stands in for the
    set because every route writes it and it goes out of date fastest."""
    got = [r["asof"] for r in (on_file(c, t, "pe") for t in tickers) if r]
    return {"oldest": min(got), "newest": max(got)} if got else None


def main(argv=None):
    import db as D
    argv = sys.argv[1:] if argv is None else argv
    market = next((a for a in argv if a in ("us", "in")), "us")
    c = D.connect()
    gaps = missing(c, market)
    print(f"{len(gaps)} {market.upper()} companies have figures missing")
    for t, m in sorted(gaps.items()):
        print(f"  {t:14} {', '.join(m)}")
    if "--dry-run" in argv or not (gaps or "--refresh" in argv):
        return 0
    r = (refresh if "--refresh" in argv else fill)(c, market)
    print(f"\nwrote {r['rows']} rows; {len(r['still'])} companies still have a gap")
    for t, m in sorted(r["still"].items()):
        print(f"  {t:14} {', '.join(m)}  {r['problems'].get(t, '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
