"""Valuation inputs pulled from Yahoo via yfinance.

`app/valuation.py` needs six figures per fiscal year — operating cash flow, capital
expenditure, pre-tax income, depreciation and amortisation, diluted EPS and the diluted
share count. The preferred US source is SEC filing facts over the Robinhood MCP, read
straight off the document. This module is the other route, and it serves two purposes.

*India* has no alternative at all: the Robinhood MCP cannot serve NSE and BSE names, and
Kite exposes no fundamentals endpoint, so every Indian figure comes from here.

*US* holdings fall back to it one at a time, where the SEC index has nothing to read.
That happens more often than it should: a company that reorganised under a new CIK has
no recent annual report under the old one, a foreign private issuer files a 20-F the
index may not carry, and some indexed filings arrive with no XBRL facts extracted at
all. `--gaps` picks out exactly those holdings and leaves every SEC-sourced figure
alone.

Two things to keep in mind about what comes back. Yahoo's statements are a step further
from the filing than SEC facts — the figures are normalised by a vendor, not read off
the document — and for Indian names the consolidated-versus-standalone choice is
Yahoo's, not ours. Every row is therefore stamped `source: "yahoo"` on the way in, so a
screen that mixes the two routes can say which figure came from where instead of
presenting them as equals.

Nothing is derived or filled in here: a line Yahoo does not carry is left out of the
payload entirely, so valuation.py withholds the formula that needed it and names the
missing input, rather than treating an absent figure as a zero.

yfinance is not a dependency of this repo, which is stdlib-only on purpose. It lives in
the TradingAgents virtualenv, so the fetch runs there as a subprocess and this module
stays importable without it. A machine with no venv gets a sentence explaining that,
not an ImportError at startup.

    python3 app/yahoo_valuations.py            every Indian holding
    python3 app/yahoo_valuations.py us --gaps  US holdings the SEC route could not fill
    python3 app/yahoo_valuations.py us ABC XYZ one or more named holdings
    python3 app/yahoo_valuations.py --dry-run  fetch and report, write nothing
"""
# SPDX-License-Identifier: Apache-2.0
import os, sys, json, subprocess, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db as D
import config as CFG
import markets as MK
import valuation as V
import sectors as S

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INBOX = os.path.join(ROOT, "sync", "inbox")
ENVELOPE = "valuation_inputs_%s.json"
SOURCE = "yahoo"

# Yahoo's row label -> (our metric, which statement, whether it arrives signed the other
# way). Capital expenditure comes back negative because Yahoo reports it as a cash
# outflow; valuation.py wants a magnitude to subtract, so it is taken as one.
ROW_MAP = {
    "Operating Cash Flow":          ("operating_cash_flow", "cashflow", False),
    "Capital Expenditure":          ("capex", "cashflow", True),
    "Depreciation And Amortization": ("depreciation_amortisation", "cashflow", False),
    "Pretax Income":                ("pretax_income", "income_stmt", False),
    "Diluted EPS":                  ("eps_diluted", "income_stmt", False),
    "Diluted Average Shares":       ("shares_diluted", "income_stmt", False),
}

# Runs inside the TradingAgents interpreter, which is the only one here with yfinance.
# Kept as a string rather than a file so there is one module to read and nothing to fall
# out of sync. Arguments are "PLAIN=YAHOO" pairs; the result is one JSON object on
# stdout, so a warning yfinance prints to stderr cannot corrupt it.
_WORKER = r'''
import json, sys, math
import yfinance as yf

ROW_MAP = json.loads(sys.argv[1])
WANT = sys.argv[2].upper()
out, problems = [], {}
for arg in sys.argv[3:]:
    plain, sym = arg.split("=", 1)
    try:
        t = yf.Ticker(sym)
        frames = {"cashflow": t.cashflow, "income_stmt": t.income_stmt}
    except Exception as e:
        problems[plain] = ("%s: %s" % (type(e).__name__, e))[:140]
        continue
    # A company that reports in one currency and trades in another breaks every
    # per-share figure twice: the numerator is in the reporting currency and the
    # denominator counts ordinary shares, while the price is an ADR representing some
    # multiple of them. One company reports in TWD and its ADR trades in USD at five ordinary
    # shares each, which lands the DCF at twenty times the share price and looks like a
    # finding. Yahoo publishes neither the rate at the fiscal year end nor the ADR
    # ratio, so there is nothing to convert with: skip it and say why.
    try:
        info = t.get_info() or {}
    except Exception:
        info = {}
    fc = (info.get("financialCurrency") or "").upper()
    if fc and fc != WANT:
        problems[plain] = ("statements are reported in %s but the holding is priced in "
                           "%s; Yahoo gives neither a year-end rate nor the ADR ratio, "
                           "so per-share figures from these would be wrong twice over"
                           % (fc, WANT))
        continue
    n = 0
    for label, (metric, which, magnitude) in ROW_MAP.items():
        df = frames.get(which)
        if df is None or getattr(df, "empty", True) or label not in list(df.index):
            continue
        for col, v in df.loc[label].items():
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            if math.isnan(v) or math.isinf(v):
                continue
            out.append({"ticker": plain, "asof": str(col)[:10], "metric": metric,
                        "value": abs(v) if magnitude else v})
            n += 1
    if not n:
        problems[plain] = "Yahoo returned no statement rows for " + sym
print(json.dumps({"data": out, "problems": problems}))
'''


# A second, much smaller worker: the quote-level metrics an index proxy carries, rather
# than three years of statements. Separate from _WORKER on purpose — that one refuses a
# symbol whose reporting currency differs from the holding's, which is right for
# per-share figures off a cash flow statement and meaningless for a P/E multiple.
_QUOTE_WORKER = r'''
import json, sys
import yfinance as yf

out, problems = {}, {}
for sym in sys.argv[1:]:
    try:
        i = yf.Ticker(sym).get_info() or {}
    except Exception as e:
        problems[sym] = ("%s: %s" % (type(e).__name__, e))[:140]
        continue
    pe = i.get("trailingPE")
    # Yahoo is not consistent about which of these is a fraction and which is a
    # percentage: for one ETF `yield` is 0.01 while `dividendYield` is 1.0 for the same
    # 1%. Take them in order of how often they are a fraction, and treat anything above
    # 0.5 as a percentage, because no index proxy yields fifty per cent.
    y = None
    for k in ("yield", "trailingAnnualDividendYield", "dividendYield"):
        v = i.get(k)
        if isinstance(v, (int, float)):
            y = v / 100.0 if v > 0.5 else float(v)
            break
    if pe is None and y is None:
        problems[sym] = ("Yahoo returns no P/E or yield for this symbol. Indices carry "
                         "price only — name the ETF that tracks it instead")
        continue
    out[sym] = {"pe": pe, "yield": y, "name": i.get("shortName"),
                "quote_type": i.get("quoteType")}
print(json.dumps({"metrics": out, "problems": problems}))
'''


def quote_metrics(symbols, vp=None, timeout=120):
    """({symbol: {pe, yield, name, quote_type}}, {symbol: why not}) from Yahoo.

    Used for a benchmark proxy, not for a holding. An index symbol comes back as a
    problem rather than a blank, because "^NSEI has no P/E" is a fact about Yahoo that
    the user can act on by naming the ETF instead.
    """
    symbols = [s for s in dict.fromkeys(s.strip() for s in symbols) if s]
    if not symbols:
        return {}, {}
    vp = vp or venv_python()
    if not vp:
        return {}, {"*": "no TradingAgents virtualenv configured — set "
                         "tradingagents.venv_python in config.json to an interpreter "
                         "that has yfinance installed, or type the figures in"}
    try:
        p = subprocess.run([vp, "-c", _QUOTE_WORKER] + symbols,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {}, {"*": f"Yahoo did not answer within {timeout}s"}
    if p.returncode != 0 or not p.stdout.strip():
        why = ((p.stderr or "").strip().splitlines() or ["no output"])[-1]
        return {}, {"*": why[:140]}
    try:
        got = json.loads(p.stdout.strip().splitlines()[-1])
    except ValueError as e:
        return {}, {"*": f"unreadable reply: {e}"}
    return got.get("metrics") or {}, got.get("problems") or {}


def venv_python():
    """The interpreter that has yfinance, or None.

    Checked rather than assumed: `tradingagents.venv_python` is optional config, and a
    clone without TradingAgents should be told that plainly instead of watching a
    subprocess fail with "No module named yfinance".
    """
    try:
        vp = (CFG.tradingagents() or {}).get("venv_python")
    except Exception:
        vp = None
    if vp and os.path.exists(vp):
        return vp
    # Without TradingAgents, a plain venv in tools/ with only yfinance installed is
    # enough for every Yahoo fetch: `python3 -m venv tools/.venv && tools/.venv/bin/pip
    # install yfinance`.
    return LOCAL_VENV if LOCAL_VENV and os.path.exists(LOCAL_VENV) else None


LOCAL_VENV = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "tools", ".venv", "bin", "python")


def holdings(c, market="in"):
    """[(plain ticker, yahoo symbol)] for that market's equity holdings, ticker order.

    Equity only. Mutual funds, bonds, sovereign gold bonds and crypto have no cash flow
    statement of their own, and the Intrinsic value tab already lists them as holdings
    these formulas do not apply to.
    """
    br = MK.brokers_of(market)
    q = ("SELECT DISTINCT ticker, exchange, asset FROM positions WHERE broker IN ("
         + ",".join("?" * len(br)) + ") ORDER BY ticker")
    out = []
    for r in c.execute(q, br):
        t = r["ticker"]
        # The same exclusions the Intrinsic value tab applies, so this never fetches a
        # statement for a holding the tab will not value anyway. An ETF does have
        # cash-flow rows on Yahoo; they describe the fund, not a business, and storing
        # them would put a number under a column that should stay empty.
        if (r["asset"] or "equity") in V.SKIP_ASSETS:
            continue
        if S.sector_of(t) in V.SKIP_SECTORS:
            continue
        out.append((t, MK.yahoo_symbol(t, market, r["exchange"])))
    return out


def gaps(c, pairs):
    """The subset with no valuation inputs on file at all.

    The point of narrowing to these is that it cannot do damage. A holding whose figures
    were read off a filing keeps them; only a holding with nothing gets a vendor's
    version, and the row then says so. Anything less precise than "has no inputs" would
    mean choosing, silently, between two sources for the same company.
    """
    metrics = set(V.INPUT_METRICS)
    out = []
    for t, y in pairs:
        n = c.execute("SELECT COUNT(*) n FROM fundamentals WHERE ticker=?"
                      " AND value IS NOT NULL AND metric IN ("
                      + ",".join("?" * len(metrics)) + ")",
                      (t.upper(), *sorted(metrics))).fetchone()["n"]
        if not n:
            out.append((t, y))
    return out


def fetch(pairs, vp=None, chunk=8, timeout=300, log=print, currency="INR"):
    """(rows, problems) from Yahoo, in chunks.

    Chunked because one subprocess covering forty symbols is a single timeout away from
    returning nothing at all; a chunk that dies costs eight symbols and says which.
    """
    vp = vp or venv_python()
    if not vp:
        return [], {"*": "no TradingAgents virtualenv configured — set "
                         "tradingagents.venv_python in config.json to an interpreter "
                         "that has yfinance installed"}
    spec = json.dumps({k: list(v) for k, v in ROW_MAP.items()})
    rows, problems = [], {}
    for i in range(0, len(pairs), chunk):
        batch = pairs[i:i + chunk]
        args = [vp, "-c", _WORKER, spec, currency] + [f"{t}={y}" for t, y in batch]
        log(f"  {i + 1}-{i + len(batch)} of {len(pairs)}: "
            + ", ".join(t for t, _ in batch))
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            for t, _ in batch:
                problems[t] = f"timed out after {timeout}s"
            continue
        if p.returncode != 0 or not p.stdout.strip():
            why = (p.stderr or "").strip().splitlines()[-1:] or ["no output"]
            for t, _ in batch:
                problems[t] = why[0][:140]
            continue
        try:
            got = json.loads(p.stdout.strip().splitlines()[-1])
        except ValueError as e:
            for t, _ in batch:
                problems[t] = f"unreadable reply: {e}"
            continue
        rows.extend(got.get("data") or [])
        problems.update(got.get("problems") or {})
    return rows, problems


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    dry = "--dry-run" in argv
    only_gaps = "--gaps" in argv
    words = [a for a in argv if not a.startswith("-")]
    # A bare market name is the market; anything else is a ticker. "us"/"in" are not
    # valid tickers in either market, so this cannot swallow a holding by accident.
    market = next((w.lower() for w in words if w.lower() in ("us", "in")), "in")
    only = {w.upper() for w in words if w.lower() not in ("us", "in")}
    c = D.connect()
    try:
        pairs = [p for p in holdings(c, market) if not only or p[0].upper() in only]
        if only_gaps:
            before = len(pairs)
            pairs = gaps(c, pairs)
            print(f"--gaps: {len(pairs)} of {before} {market.upper()} holdings have no "
                  "valuation inputs on file")
        if not pairs:
            print(f"no {market.upper()} equity holdings to fetch"
                  + (f" matching {', '.join(sorted(only))}" if only else ""))
            return 0
        print(f"fetching {len(pairs)} {market.upper()} holding(s) from Yahoo")
        rows, problems = fetch(pairs, currency=MK.get(market)["currency"])
        got = {}
        for r in rows:
            got.setdefault(r["ticker"], set()).add(r["metric"])
        print(f"\n{len(rows)} figures for {len(got)} of {len(pairs)} holdings")
        for t, _y in pairs:
            if t in got:
                missing = sorted(set(m for m, _w, _f in ROW_MAP.values()) - got[t])
                print(f"  {t:14} {len(got[t])}/6 lines"
                      + (f"   no {', '.join(missing)}" if missing else ""))
        for t, why in sorted(problems.items()):
            print(f"  {t:14} SKIPPED — {why}")
        if dry:
            print("\n--dry-run: nothing written")
            return 0
        if not rows:
            print("\nnothing to write")
            return 1
        os.makedirs(INBOX, exist_ok=True)
        path = os.path.join(INBOX, ENVELOPE % market)
        with open(path, "w") as fh:
            json.dump({"kind": "fundamentals", "source": SOURCE,
                       "fetched_at": dt.datetime.now().isoformat(timespec="seconds"),
                       "data": rows}, fh)
        import ingest as I
        total, files = I.run_inbox(c)
        print(f"\ningested {total} row(s): {'; '.join(files)}")
        print(f"Now run: python3 app/valuation.py {market}")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
