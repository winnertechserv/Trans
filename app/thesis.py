# SPDX-License-Identifier: Apache-2.0
"""Why you own a stock, the prices you set for it, and what you decided.

Three things only the owner can supply, kept per market:

  * **Thesis**: why you own it, and what would prove you wrong.
  * **Levels**: buy below, look at selling above, look at selling below, and a date to
    think again. The Research checklist reads these. Nothing here places an order.
  * **Decisions**: a dated log. An entry is never edited, only deleted whole: a record
    of what you thought that can be reworded afterwards is not a record.

Both outlive the holding. Selling, or no longer following a stock, keeps its thesis and
its log, because that is when looking back is worth most.
"""
import datetime as dt, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as CFG, lynch as L, markets as MK, watch as W

SCREEN = "thesis"
TEXT = {"why": "Why you own it", "wrong": "What would prove you wrong"}
LEVELS = {"buy_below": "Buy below", "sell_above": "Look at selling above",
          "sell_below": "Look at selling below"}
MAX_TEXT = 4000
ACTIONS = {"bought": "Bought", "added": "Added", "held": "Held", "trimmed": "Trimmed",
           "sold": "Sold", "passed": "Passed"}
CLOSE_WINDOW = 7             # days back to look for a close, past weekends and holidays


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


def _date(v):
    try:
        return dt.date.fromisoformat(str(v or "").strip())
    except ValueError:
        return None


def load(c, market):
    """{ticker: {field: value, "set": {field: day it was set}}}"""
    out = {}
    for r in c.execute("SELECT ticker,field,value,text_value,updated_at FROM screen_inputs"
                       " WHERE screen=? AND market=?", (SCREEN, market)):
        t = out.setdefault(r["ticker"], {"set": {}})
        t[r["field"]] = r["value"] if r["value"] is not None else r["text_value"]
        t["set"][r["field"]] = (r["updated_at"] or "")[:10]
    return out


def split_since(ticker, day):
    """Has a recorded split happened after this day? A price typed before one is on the
    old footing, so comparing today's price with it would be wrong by the ratio."""
    return any(s["date"] > day for s in CFG.splits().get(ticker, [])) if day else False


def save(c, market, ticker, fields):
    """Store what was typed; a blank clears a field. All or nothing. -> error or None."""
    t = W.clean(ticker, market)
    if not W.TICKER_RE.match(t):
        return "No symbol given."
    have, new = load(c, market).get(t, {}), {}
    for k, v in (fields or {}).items():
        if k in TEXT:
            s = str(v or "").strip()
            if len(s) > MAX_TEXT:
                return f"Keep each note under {MAX_TEXT:,} characters."
            new[k] = s or None
        elif k in LEVELS:
            f, ok = L.number(v)
            if not ok or (f is not None and f <= 0):
                return "A price has to be a number above zero."
            new[k] = f
        elif k == "review":
            if str(v or "").strip() and not _date(v):
                return "The review date has to be a real date."
            new[k] = str(_date(v)) if _date(v) else None
    at = {k: new[k] if k in new else have.get(k) for k in LEVELS}
    for lo, hi in (("sell_below", "sell_above"), ("buy_below", "sell_above")):
        if at[lo] and at[hi] and at[lo] >= at[hi]:
            return f"“{LEVELS[lo]}” has to be under “{LEVELS[hi]}”."
    for k, v in new.items():
        if v is None:
            c.execute("DELETE FROM screen_inputs WHERE screen=? AND market=? AND ticker=?"
                      " AND field=?", (SCREEN, market, t, k))
        elif v != have.get(k) or (k in LEVELS and split_since(t, have["set"].get(k))):
            num = v if k in LEVELS else None
            c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,value,text_value,"
                      "updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(screen,market,ticker,field)"
                      " DO UPDATE SET value=excluded.value, text_value=excluded.text_value,"
                      " updated_at=excluded.updated_at",
                      (SCREEN, market, t, k, num, None if num is not None else v, _now()))
    c.commit()
    return None


def close_on(c, ticker, day):
    """The stored close on a day, or the last one in the week before it."""
    first = (dt.date.fromisoformat(day) - dt.timedelta(days=CLOSE_WINDOW)).isoformat()
    r = c.execute("SELECT close FROM price_history WHERE ticker=? AND date<=? AND date>=?"
                  " ORDER BY date DESC LIMIT 1", (ticker, day, first)).fetchone()
    return r["close"] if r else None


def price_now(c, market, ticker):
    """(price, date): the broker's mark for a holding, else the last stored close."""
    br = MK.brokers_of(market)
    r = c.execute("SELECT price, asof FROM positions WHERE ticker=? AND quantity>0 AND"
                  " broker IN (" + ",".join("?" * len(br)) + ")", (ticker, *br)).fetchone()
    if r and r["price"]:
        return r["price"], r["asof"]
    return W.last_price(c, ticker)


def log(c, market, ticker, action, reason, date=None, today=None, row=None):
    """Record a decision. `row` is the stock's checklist row, kept as it stood if the
    decision is dated today; an older date gets no snapshot, since today's checks are
    not what was known then. -> error text, or None."""
    today = today or dt.date.today()
    t = W.clean(ticker, market)
    if not W.TICKER_RE.match(t):
        return "No symbol given."
    if action not in ACTIONS:
        return "Choose what you decided."
    reason = str(reason or "").strip()
    if not reason:
        return "Write a reason. It is the part worth reading later."
    if len(reason) > MAX_TEXT:
        return f"Keep the reason under {MAX_TEXT:,} characters."
    day = _date(date) if date else today
    if not day or day > today:
        return "The date has to be today or earlier."
    snap, price = None, None
    if day == today:
        price = (row or {}).get("price") or price_now(c, market, t)[0]
        if row:
            snap = json.dumps({"tally": row["tally"],
                               "raised": [k["label"] for k in row["sell"] if k["state"] == "flag"]})
    price = price or close_on(c, t, day.isoformat())
    c.execute("INSERT INTO decisions(market,ticker,date,action,reason,price,checks,created_at)"
              " VALUES(?,?,?,?,?,?,?,?)",
              (market, t, day.isoformat(), action, reason, price, snap, _now()))
    c.commit()
    return None


def delete(c, market, ident):
    n = c.execute("DELETE FROM decisions WHERE id=? AND market=?", (ident, market)).rowcount
    c.commit()
    return n


def decisions(c, market, ticker=None):
    """Newest first, each with how the price has moved since."""
    q, a = "SELECT * FROM decisions WHERE market=?", [market]
    if ticker:
        q += " AND ticker=?"; a.append(ticker)
    out, seen = [], {}
    for r in c.execute(q + " ORDER BY date DESC, id DESC", a).fetchall():
        d, t = dict(r), r["ticker"]
        d["checks"] = json.loads(d["checks"]) if d["checks"] else None
        d["label"] = ACTIONS.get(d["action"], d["action"])
        if t not in seen:
            seen[t] = (None, None) if W.clash(c, market, t) else price_now(c, market, t)
        now, asof = seen[t]
        base, then = d["price"], close_on(c, t, d["date"])
        # History is split-adjusted and a recorded price is not. Far apart means a split
        # came between, and the adjusted close is the one on today's footing.
        if then and (not base or not 2 / 3 < base / then < 1.5):
            base = then
        d["change"] = now / base - 1 if now and base and asof and asof > d["date"] else None
        d["change_asof"] = asof if d["change"] is not None else None
        out.append(d)
    return out
