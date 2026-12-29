# SPDX-License-Identifier: Apache-2.0
"""Stocks you follow without owning. One list per market, shared by every screen.

Stored in `screen_inputs` under screen 'watch', so it travels with the database and its
backups. A symbol typed into the Neff screen before this list existed counts as watched
too: it was the same idea with a narrower home.

Figures and price history are keyed on the bare symbol, with no market in the key. So a
symbol already used in one market cannot be watched in the other: fetching it would
write one company's prices over a different company's. `add` refuses and says so.
"""
import datetime as dt, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import markets as MK

SCREEN = "watch"
TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-&]{0,24}$")
# What a removal forgets: figures typed into a screen. A thesis and its decision log stay.
SCREENS = (SCREEN, "neff", "lynch")


def clean(ticker, market):
    """The symbol as this app stores it. An exchange suffix is dropped in the market
    whose suffix it is, because holdings there are kept without one."""
    t = (ticker or "").strip().upper()
    if MK.get(market)["key"] == "in":
        t = re.sub(r"\.(NS|BO)$", "", t)
    return t


def _in_brokers(c, table, ticker, market, extra=""):
    br = MK.brokers_of(market)
    return c.execute(f"SELECT 1 FROM {table} WHERE ticker=? AND broker IN ("
                     + ",".join("?" * len(br)) + ")" + extra + " LIMIT 1",
                     (ticker, *br)).fetchone() is not None


def held(c, market, ticker):
    return _in_brokers(c, "positions", ticker, market, " AND quantity > 0")


def tickers(c, market):
    """Watched symbols in this market, sorted, without anything now held."""
    rows = c.execute("SELECT DISTINCT ticker FROM screen_inputs WHERE market=?"
                     " AND screen IN (?, 'neff') AND ticker != ''"
                     " AND ticker NOT LIKE '@%'", (market, SCREEN))
    return sorted(t for t in (r["ticker"] for r in rows) if not held(c, market, t))


def clash(c, market, ticker):
    """The other market already using this symbol, or None."""
    for m in MK.all_markets():
        if m["key"] == market:
            continue
        if (_in_brokers(c, "positions", ticker, m["key"])
                or _in_brokers(c, "transactions", ticker, m["key"])
                or ticker in tickers(c, m["key"])
                or c.execute("SELECT 1 FROM decisions WHERE market=? AND ticker=? LIMIT 1",
                             (m["key"], ticker)).fetchone()):
            return m["label"]
    return None


def last_price(c, ticker):
    """(price, date) of the newest stored close, or (None, None)."""
    r = c.execute("SELECT date, close FROM price_history WHERE ticker=?"
                  " ORDER BY date DESC LIMIT 1", (ticker,)).fetchone()
    return (r["close"], r["date"]) if r else (None, None)


def add(c, market, ticker, fetch=None, history=None):
    """Check a symbol, fetch what the screens need, then remember it.

    Nothing is stored for a symbol the source does not know, so a typo cannot leave an
    empty row behind. `fetch` and `history` are replaceable so tests need no network.
    """
    import figures as F, history as H
    market = MK.get(market)["key"]
    t = clean(ticker, market)
    if not TICKER_RE.match(t):
        return {"ok": False, "error": "That does not look like a symbol."}
    if held(c, market, t):
        return {"ok": False, "ticker": t, "error": f"You already hold {t}, so it is on every list."}
    other = clash(c, market, t)
    if other:
        return {"ok": False, "ticker": t,
                "error": f"{t} is already used in your {other} data. Figures are stored by "
                         "symbol, so following it here would mix up two companies."}
    got = (fetch or F.fetch)(c, market, [t])
    info = got["info"].get(t)
    if not info:
        why = got["problems"].get(t) or got["problems"].get("*") or "no answer"
        return {"ok": False, "ticker": t, "error": f"Could not find {t}: {why}"}
    if info["quote_type"] != "EQUITY":
        return {"ok": False, "ticker": t,
                "error": f"{t} is not a company's stock, so it has no earnings to screen."}
    F.store(c, got, refresh={t})
    status, why = (history or H.refresh)(c, t, market)
    c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,value,updated_at)"
              " VALUES(?,?,?,'added',1,?) ON CONFLICT(screen,market,ticker,field)"
              " DO UPDATE SET updated_at=excluded.updated_at",
              (SCREEN, market, t, dt.datetime.now().isoformat(timespec="seconds")))
    c.commit()
    return {"ok": True, "ticker": t, "name": info.get("name"),
            "note": why if status == "failed" else got["problems"].get(t)}


def remove(c, market, ticker):
    """Stop following a stock and forget the figures typed for it. A holding is left
    alone: it is listed because you own it, and its typed figures are not this list's."""
    t = clean(ticker, market)
    if not t or t.startswith("@") or held(c, market, t):
        return 0
    n = c.execute("DELETE FROM screen_inputs WHERE market=? AND ticker=? AND screen IN ("
                  + ",".join("?" * len(SCREENS)) + ")", (market, t, *SCREENS)).rowcount
    c.commit()
    return n
