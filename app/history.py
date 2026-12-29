# SPDX-License-Identifier: Apache-2.0
"""Daily price history for one holding, for the stock page's chart.

Two public sources, both free and both keyless, so opening a chart never spends a token:

  * stocks, ETFs and crypto — Yahoo's daily closes, through yfinance in tools/.venv
    (reached as a subprocess: nothing outside tools/ may import a third-party package);
  * Indian mutual funds — mfapi.in, which serves AMFI's full NAV history per scheme.
    The scheme code comes from AMFI's own daily file, matched on ISIN as navs.py does.

History is cached in `price_history` and fetched again at most once a day per ticker.
The whole series is replaced each time rather than appended to: Yahoo rewrites old
closes when a split happens, and a cache topped up a day at a time would then join an
adjusted past to an unadjusted present with a cliff between them.

Gold bonds and listed bonds have no history at either source; they get a position box
and no chart, and the API says why.
"""
import datetime as dt, json, os, subprocess, sys, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as CFG, markets as M, navs as N, yahoo_valuations as YV

UA = {"User-Agent": "trans (github.com/winnertechserv/trans)"}

_WORKER = r'''
import json, sys, warnings
warnings.filterwarnings("ignore")
import yfinance as yf
out, problems = {}, {}
for sym in sys.argv[1:]:
    try:
        h = yf.Ticker(sym).history(period="max", auto_adjust=False)
    except Exception as e:
        problems[sym] = str(e)[:160]
        continue
    if h is None or not len(h):
        problems[sym] = "Yahoo has no price history for this symbol"
        continue
    out[sym] = [[i.date().isoformat(), round(float(c), 6)]
                for i, c in zip(h.index, h["Close"]) if c == c]
print(json.dumps({"series": out, "problems": problems}))
'''


def _asset_and_exchange(c, ticker):
    r = c.execute("SELECT asset, exchange FROM positions WHERE ticker=?", (ticker,)).fetchone()
    if r:
        return r["asset"], r["exchange"]
    r = c.execute("SELECT asset FROM transactions WHERE ticker=? LIMIT 1", (ticker,)).fetchone()
    return (r["asset"] if r else None), None


def candidates(c, ticker, market):
    """Yahoo symbols to try for a ticker, best first. [] when Yahoo cannot have it."""
    asset, exch = _asset_and_exchange(c, ticker)
    if asset in ("mf", "sgb", "bond"):
        return []
    if M.get(market)["key"] != "in":
        if asset == "crypto":
            return [f"{ticker}-USD"]
        return [ticker.replace(".", "-")]       # BRK.B is BRK-B to Yahoo
    base = M.canonical_symbol(ticker, CFG.ticker_aliases())
    first = M.yahoo_symbol(base, market, exch)
    other = f"{base}.{'NS' if first.endswith('.BO') else 'BO'}"
    return [first, other]


def _isin_of(c, ticker):
    if ticker.startswith("INF") and len(ticker) == 12:
        return ticker
    r = c.execute("SELECT text_value FROM fundamentals WHERE ticker=? AND metric='isin'"
                  " AND text_value IS NOT NULL ORDER BY asof DESC LIMIT 1", (ticker,)).fetchone()
    return r["text_value"] if r else None


def _fetch_yahoo(symbols, timeout=90):
    vp = YV.venv_python()
    if not vp:
        return None, "yfinance is not installed — see docs/SETUP.md (tools/.venv)"
    try:
        p = subprocess.run([vp, "-c", _WORKER] + symbols, capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"Yahoo did not answer within {timeout}s"
    try:
        got = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        why = ((p.stderr or "").strip().splitlines() or ["no output"])[-1]
        return None, why[:160]
    for sym in symbols:
        if got["series"].get(sym):
            return (sym, got["series"][sym]), None
    return None, next(iter(got["problems"].values()), "no history")


def _fetch_mf(c, ticker, timeout=60):
    isin = _isin_of(c, ticker)
    if not isin:
        return None, ("this fund's ISIN is not known yet — run `python3 app/navs.py` once "
                      "so it can be matched")
    # AMFI's scheme list is a 3 MB file; a scheme code never changes, so look it up once.
    code = _meta(c, f"ph_amfi:{ticker}")
    if not code:
        scheme = next((s for s in N.parse(N.fetch()) if s["isin"] == isin), None)
        if not scheme:
            return None, f"AMFI lists no scheme with ISIN {isin}"
        code = scheme["code"]
        _meta(c, f"ph_amfi:{ticker}", code)
    scheme = {"code": code}
    req = urllib.request.Request(f"https://api.mfapi.in/mf/{scheme['code']}", headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = json.loads(r.read().decode("utf-8", "replace"))
    rows = []
    for d in body.get("data") or []:
        try:
            rows.append([dt.datetime.strptime(d["date"], "%d-%m-%Y").date().isoformat(),
                         float(d["nav"])])
        except (KeyError, ValueError):
            continue
    if not rows:
        return None, "mfapi.in returned no NAV history for this scheme"
    meta = body.get("meta") or {}
    return (f"AMFI {scheme['code']}", sorted(rows), meta), None


def _meta(c, key, val=None):
    if val is None:
        r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None
    c.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET"
              " value=excluded.value", (key, str(val)))


def refresh(c, ticker, market, force=False):
    """Fetch and store a ticker's history unless it was already fetched today.

    -> (status, note). Never raises for a network or data problem: the page shows
    whatever is cached and says why it is not newer.
    """
    today = dt.date.today().isoformat()
    # The demo's prices are invented to match its trades. Real ones would replace them
    # for the real symbols and fail for the made-up ones.
    if _meta(c, "demo") == "1":
        return "cached", None
    if not force and _meta(c, f"ph_fetched:{ticker}") == today:
        return "cached", None
    asset, _ = _asset_and_exchange(c, ticker)
    try:
        if asset == "mf":
            got, why = _fetch_mf(c, ticker)
        else:
            syms = candidates(c, ticker, market)
            if not syms:
                return "none", ("no public price history exists for this kind of holding; "
                                "the price shown is the broker's latest")
            got, why = _fetch_yahoo(syms)
    except Exception as e:                      # network down, source changed shape
        got, why = None, f"{type(e).__name__}: {e}"[:160]
    if not got:
        return "failed", why
    source, rows = got[0], got[1]
    c.execute("DELETE FROM price_history WHERE ticker=?", (ticker,))
    c.executemany("INSERT INTO price_history(ticker,date,close) VALUES(?,?,?)",
                  [(ticker, d, p) for d, p in rows])
    _meta(c, f"ph_fetched:{ticker}", today)
    _meta(c, f"ph_source:{ticker}", source)
    if len(got) > 2 and got[2]:
        _meta(c, f"ph_fundmeta:{ticker}", json.dumps(got[2]))
    c.commit()
    return "fetched", None


def series(c, ticker):
    return [[r["date"], r["close"]] for r in c.execute(
        "SELECT date, close FROM price_history WHERE ticker=? ORDER BY date", (ticker,))]


def source(c, ticker):
    return _meta(c, f"ph_source:{ticker}")


def fund_meta(c, ticker):
    raw = _meta(c, f"ph_fundmeta:{ticker}")
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def refresh_holdings(c, log=print):
    """Fetch history for everything currently held, so no first click waits on a source.
    -> {status: count}. Skips what was already fetched today."""
    out = {}
    for r in c.execute("SELECT DISTINCT ticker, broker FROM positions WHERE quantity > 0").fetchall():
        market = next((m["key"] for m in M.all_markets()
                       if r["broker"] in M.brokers_of(m["key"])), None)
        if not market:
            continue
        st, why = refresh(c, r["ticker"], market)
        out[st] = out.get(st, 0) + 1
        if st == "failed":
            log(f"  {r['ticker']:<28} {why}")
    return out


if __name__ == "__main__":
    import db as D
    got = refresh_holdings(D.connect())
    print("price history:", ", ".join(f"{k} {v}" for k, v in sorted(got.items())))
