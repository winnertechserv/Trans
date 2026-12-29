# SPDX-License-Identifier: Apache-2.0
"""The Regular investing tab: a fixed amount into each ticker every month.

Three questions, each answered from a different place and never mixed:

  * **What could it become?** Today's holdings plus the planned money, compounded at one
    yearly growth rate the user sets. That rate is an assumption, so the page always
    shows it beside the money actually put in, with a slower and a faster case. A
    ticker's own past growth is never used to project it: the ones a person picks to buy
    are mostly the ones that have already gone up.
  * **What would it have become?** The same plan run over the real past closes.
  * **Which days of the month were cheapest?** See `best_days`.

The amount is per month whatever the frequency, so buying twice a month means half on
each day and changing the frequency never changes how much is invested.

Days run 1 to 28 because every month has them. A day the market is shut means the next
close after it, which is what a standing order does.
"""
import bisect, datetime as dt, math, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(1, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import history as H, markets as M, plan as P, watch as W
from xirr import CashFlow, xirr_or_none

SCREEN = "invest"
TIMES = (1, 2, 4)                       # purchases a month
DAYS = 28
DEFAULTS = {"years": 10, "growth": 8.0}
LIMITS = {"years": (1, 40), "growth": (-20.0, 30.0)}
SPREAD = 4.0                            # slower and faster case, in points a year
STUDY_YEARS = 10                        # how far back the best days look
REPLAY_MONTHS = 60
MIN_MONTHS = 24
MAX_AGE_DAYS = 7
MAX_GAP = 7                             # days to wait for a close before a month is skipped
WINDOW = 15
# 28 days are compared and the best one kept, so an ordinary 1-in-20 test would crown a
# winner nearly every time. This is that test divided by 28 (two-sided, normal).
CLEAR_T = 3.12


def slots(times, day):
    """Every day of the month a purchase falls on: 2 a month from the 3rd is 3 and 17."""
    step = DAYS // times
    first = (int(day) - 1) % step + 1
    return [first + step * i for i in range(times)]


# --- what the user typed ----------------------------------------------------------------

def _put(c, market, ticker, field, value):
    c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,value,updated_at)"
              " VALUES(?,?,?,?,?,?) ON CONFLICT(screen,market,ticker,field)"
              " DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
              (SCREEN, market, ticker, field, value,
               dt.datetime.now().isoformat(timespec="seconds")))


def saved(c, market):
    """({ticker: {amount, times, day}}, {years, growth})"""
    by = {}
    for r in c.execute("SELECT ticker,field,value FROM screen_inputs WHERE screen=? AND"
                       " market=? AND value IS NOT NULL ORDER BY ticker", (SCREEN, market)):
        by.setdefault(r["ticker"], {})[r["field"]] = r["value"]
    dials = {**DEFAULTS, **by.pop("", {})}
    dials["years"] = int(dials["years"])
    return ({t: {"amount": f["amount"], "times": int(f.get("times", 1)), "day": int(f.get("day", 1))}
             for t, f in by.items() if "amount" in f}, dials)


def _number(v, lo, hi):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and lo <= v <= hi else None


def save_row(c, market, ticker, fields):
    """-> error text, or None once saved. Nothing is written unless every field is good."""
    t = W.clean(ticker, market)
    if not W.TICKER_RE.match(t):
        return "That does not look like a ticker."
    other = W.clash(c, market, t)
    if other:
        return (f"{t} is already used in your {other} data. Prices are stored by symbol, so "
                "planning it here would mix up two companies.")
    f = {**saved(c, market)[0].get(t, {"times": 1, "day": 1}), **(fields or {})}
    amount = _number(f.get("amount"), 0.01, 1e12)
    if amount is None:
        return "Type an amount above zero."
    times = _number(f.get("times"), 1, max(TIMES))
    if times not in TIMES:
        return "Choose once, twice or four times a month."
    day = _number(f.get("day"), 1, DAYS)
    if day is None or day != int(day):
        return f"Choose a day from 1 to {DAYS}."
    for k, v in (("amount", amount), ("times", times), ("day", slots(int(times), day)[0])):
        _put(c, market, t, k, v)
    c.commit()
    return None


def save_dials(c, market, fields):
    good = {}
    for k, v in (fields or {}).items():
        if k not in LIMITS:
            continue
        n = _number(v, *LIMITS[k])
        if n is None or (k == "years" and n != int(n)):
            return f"{'Years' if k == 'years' else 'Growth'} must be between {LIMITS[k][0]:g} and {LIMITS[k][1]:g}."
        good[k] = n
    for k, n in good.items():
        _put(c, market, "", k, n)
    c.commit()
    return None


def remove(c, market, ticker):
    n = c.execute("DELETE FROM screen_inputs WHERE screen=? AND market=? AND ticker=? AND ticker!=''",
                  (SCREEN, market, W.clean(ticker, market))).rowcount
    c.commit()
    return n > 0


# --- past prices ------------------------------------------------------------------------

def stale(c, market, today=None):
    """Planned tickers whose closes are missing or more than a week old."""
    if H._meta(c, "demo") == "1":
        return []
    cut = ((today or dt.date.today()) - dt.timedelta(days=MAX_AGE_DAYS)).isoformat()
    return [t for t in saved(c, market)[0]
            if (H._meta(c, f"ph_fetched:{t}") or "") < cut
            and (H._asset_and_exchange(c, t)[0] == "mf" or H.candidates(c, t, market))]


def refresh(c, market, fetch=None):
    """-> {ticker: why} for each one that did not answer."""
    out = {}
    for t in stale(c, market):
        status, why = (fetch or H.refresh)(c, t, market)
        if status == "failed":
            out[t] = why or "no answer"
    return out


def _months(first, last):
    y, m = first.year, first.month
    while (y, m) <= (last.year, last.month):
        yield y, m
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)


class Closes:
    """One ticker's daily closes, looked up by calendar date."""

    def __init__(self, series):
        self.days = [dt.date.fromisoformat(d).toordinal() for d, _ in series]
        self.px = [p for _, p in series]
        self.sum = [0.0]
        for p in self.px:
            self.sum.append(self.sum[-1] + p)

    def __len__(self):
        return len(self.days)

    def on(self, y, m, d):
        """Index of the first close on or after a date, or None if there is a hole."""
        o = dt.date(y, m, d).toordinal()
        i = bisect.bisect_left(self.days, o)
        return i if i < len(self.days) and self.days[i] - o <= MAX_GAP else None

    def around(self, i):
        """Average close within WINDOW days either side, or None at the ends."""
        d = self.days[i]
        if d - WINDOW < self.days[0] or d + WINDOW > self.days[-1]:
            return None
        a = bisect.bisect_left(self.days, d - WINDOW)
        b = bisect.bisect_right(self.days, d + WINDOW)
        return (self.sum[b] - self.sum[a]) / (b - a)


def _mean(xs):
    return sum(xs) / len(xs)


def best_days(cl):
    """How each day of the month has compared with the prices around it.

    Each day's close is measured against the average of the 15 days either side, not
    against the rest of its calendar month. In anything that rises over time the 1st is
    cheaper than the 28th simply for being earlier, and a calendar average would call
    that a pattern.

    -> {"months", "days": [{day, diff}], "best": {times: {...}}} or None if too short.
    `clear` needs the saving to be far larger than chance allows for the best of 28 days
    AND to appear in the older and the newer half of the history separately.
    """
    if len(cl) < 2:
        return None
    last = dt.date.fromordinal(cl.days[-1])
    first = max(dt.date.fromordinal(cl.days[0]),
                dt.date(last.year - STUDY_YEARS, last.month, 1))
    table = []
    for y, m in _months(first, last):
        row = []
        for d in range(1, DAYS + 1):
            i = cl.on(y, m, d)
            avg = cl.around(i) if i is not None else None
            if not avg:
                break
            row.append(cl.px[i] / avg - 1)
        if len(row) == DAYS:
            table.append(row)
    n = len(table)
    if n < MIN_MONTHS:
        return None

    def score(days):
        got = [_mean([row[d - 1] for d in days]) for row in table]
        avg = _mean(got)
        sd = math.sqrt(sum((x - avg) ** 2 for x in got) / (n - 1))
        t = avg / (sd / math.sqrt(n)) if sd else 0.0
        older, newer = got[:n // 2], got[n // 2:]
        return {"days": days, "diff": avg, "cheaper_in": sum(x < 0 for x in got) / n,
                "clear": t <= -CLEAR_T and _mean(older) < 0 and _mean(newer) < 0}

    best = {k: min((score(slots(k, d)) for d in range(1, DAYS // k + 1)), key=lambda s: s["diff"])
            for k in TIMES}
    return {"months": n, "days": [{"day": d, "diff": score([d])["diff"]} for d in range(1, DAYS + 1)],
            "best": best}


def replay(cl, amount, days):
    """The plan run over the real closes of the last five years, or as many as exist."""
    if len(cl) < 2:
        return None
    last = dt.date.fromordinal(cl.days[-1])
    start = dt.date.fromordinal(cl.days[0])
    months = list(_months(start, last))[:-1]          # this month is not finished
    if start.day > 1:
        months = months[1:]
    each, units, flows, n = amount / len(days), 0.0, [], 0
    for y, m in months[-REPLAY_MONTHS:]:
        at = [cl.on(y, m, d) for d in days]
        if None in at:
            continue
        n += 1
        for i in at:
            units += each / cl.px[i]
            flows.append(CashFlow(dt.date.fromordinal(cl.days[i]), -each))
    if not n:
        return None
    worth = units * cl.px[-1]
    # A rate over less than a year is a small move blown up into a large number.
    rate = xirr_or_none(flows + [CashFlow(last, worth)])[0] if n >= 12 else None
    return {"months": n, "put_in": round(amount * n, 2), "worth": round(worth, 2),
            "yearly": rate}


# --- the future -------------------------------------------------------------------------

def grow(now, monthly, growth, years):
    """Value at the end of each month from today, the money going in at month end."""
    g = (1 + growth / 100) ** (1 / 12)
    out = [now]
    for _ in range(int(years) * 12):
        out.append(out[-1] * g + monthly)
    return out


def view(c, market):
    market = M.get(market)["key"]
    rows, dials = saved(c, market)
    held = {h["ticker"]: h for h in P.holdings(c, market)}
    total = sum(h["value"] for h in held.values())
    monthly = sum(r["amount"] for r in rows.values())
    years, growth = dials["years"], dials["growth"]
    mid = grow(total, monthly, growth, years)
    out = []
    for t, r in rows.items():
        cl, days, h = Closes(H.series(c, t)), slots(r["times"], r["day"]), held.get(t) or {}
        study = best_days(cl)
        if study:
            for k, b in study["best"].items():
                b["replay"] = replay(cl, r["amount"], b["days"])
        now = h.get("value", 0.0)
        then = grow(now, r["amount"], growth, years)[-1]
        out.append({"ticker": t, "name": h.get("name"), "held": bool(h), **r, "days": days,
                    "each": r["amount"] / r["times"], "value": round(now, 2),
                    "weight": now / total if total else 0,
                    "then": round(then, 2), "then_weight": then / mid[-1] if mid[-1] else 0,
                    "study": study, "replay": replay(cl, r["amount"], days),
                    "history": len(cl) > 1})
    out.sort(key=lambda r: (-r["amount"], r["ticker"]))
    rest = sum(h["value"] for t, h in held.items() if t not in rows)
    rest_then = grow(rest, 0, growth, years)[-1]
    return {"market": market, "dials": dials, "spread": SPREAD, "rows": out,
            "total": round(total, 2), "monthly": round(monthly, 2),
            "rest": {"count": sum(t not in rows for t in held), "value": round(rest, 2),
                     "weight": rest / total if total else 0, "then": round(rest_then, 2),
                     "then_weight": rest_then / mid[-1] if mid[-1] else 0},
            "path": [round(v, 2) for v in mid],
            "put_in": [round(total + monthly * i, 2) for i in range(len(mid))],
            "slow": round(grow(total, monthly, growth - SPREAD, years)[-1], 2),
            "fast": round(grow(total, monthly, growth + SPREAD, years)[-1], 2),
            "stale": stale(c, market),
            "choices": [{"ticker": t, "name": h.get("name")} for t, h in
                        sorted(held.items(), key=lambda x: -x[1]["value"]) if t not in rows]}
