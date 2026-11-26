"""Valuation inputs for Indian holdings, pulled from Yahoo via yfinance.

`app/valuation.py` needs six figures per fiscal year — operating cash flow, capital
expenditure, pre-tax income, depreciation and amortisation, diluted EPS and the diluted
share count. For US holdings they come from SEC filing facts over the Robinhood MCP.
India has no equivalent: the Robinhood MCP cannot serve NSE and BSE names at all, and
Kite exposes no fundamentals endpoint, so the source here is yfinance — the same one
`app/sync.py` already uses for Indian ratio metrics and the research integration relies
on.

yfinance is not a dependency of this repo, which is stdlib-only on purpose. It lives in
the TradingAgents virtualenv, so the fetch runs there as a subprocess and this module
stays importable without it. A machine with no venv gets a sentence explaining that,
not an ImportError at startup.

Two things to keep in mind about what comes back. Yahoo's statements are a step further
from the filing than the SEC facts the US side uses — the figures are normalised by a
vendor, not read off the document — and the consolidated-versus-standalone choice is
Yahoo's, not ours. And nothing is derived or filled in here: a line Yahoo does not carry
is left out of the payload entirely, so valuation.py withholds the formula that needed
it and names the missing input, rather than treating an absent figure as a zero.
"""
# SPDX-License-Identifier: Apache-2.0
import os, sys, json, subprocess, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db as D
import config as CFG
import markets as MK

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INBOX = os.path.join(ROOT, "sync", "inbox")
ENVELOPE = "valuation_inputs_in.json"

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
out, problems = [], {}
for arg in sys.argv[2:]:
    plain, sym = arg.split("=", 1)
    try:
        t = yf.Ticker(sym)
        frames = {"cashflow": t.cashflow, "income_stmt": t.income_stmt}
    except Exception as e:
        problems[plain] = ("%s: %s" % (type(e).__name__, e))[:140]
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


def venv_python():
    """The interpreter that has yfinance, or None.

    Checked rather than assumed: `tradingagents.venv_python` is optional config, and a
    clone without TradingAgents should be told that plainly instead of watching a
    subprocess fail with "No module named yfinance".
    """
    try:
        vp = (CFG.tradingagents() or {}).get("venv_python")
    except Exception:
        return None
    return vp if vp and os.path.exists(vp) else None


def holdings(c):
    """[(plain ticker, yahoo symbol)] for Indian equity holdings, ticker order.

    Equity only. Mutual funds, bonds and sovereign gold bonds have no cash flow
    statement of their own, and the Intrinsic value tab already lists them as holdings
    these formulas do not apply to.
    """
    br = MK.brokers_of("in")
    q = ("SELECT DISTINCT ticker, exchange, asset FROM positions WHERE broker IN ("
         + ",".join("?" * len(br)) + ") ORDER BY ticker")
    return [(r["ticker"], MK.yahoo_symbol(r["ticker"], "in", r["exchange"]))
            for r in c.execute(q, br)
            if (r["asset"] or "equity") == "equity"]


def fetch(pairs, vp=None, chunk=8, timeout=300, log=print):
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
        args = [vp, "-c", _WORKER, spec] + [f"{t}={y}" for t, y in batch]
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
    only = {a.upper() for a in argv if not a.startswith("-")}
    c = D.connect()
    try:
        pairs = [p for p in holdings(c) if not only or p[0].upper() in only]
        if not pairs:
            print("no Indian equity holdings to fetch"
                  + (f" matching {', '.join(sorted(only))}" if only else ""))
            return 0
        print(f"fetching {len(pairs)} Indian holding(s) from Yahoo")
        rows, problems = fetch(pairs)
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
        path = os.path.join(INBOX, ENVELOPE)
        with open(path, "w") as fh:
            json.dump({"kind": "fundamentals",
                       "fetched_at": dt.datetime.now().isoformat(timespec="seconds"),
                       "data": rows}, fh)
        import ingest as I
        total, files = I.run_inbox(c)
        print(f"\ningested {total} row(s): {'; '.join(files)}")
        print("Now run: python3 app/valuation.py in")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
