# SPDX-License-Identifier: Apache-2.0
"""The Research tab: your own rules, checked against what is on file.

Two lists per stock. **Buying checks** ask whether price, business and room line up for
adding money. **Selling checks** ask whether anything has happened that you said you
would want to look at. Neither is added up into a score or a call: the inputs disagree
often, and a single number would hide exactly the disagreement worth reading.

Every check has one of these states:

  buying   pass | watch | fail
  selling  clear | flag
  either   unjudged (a figure is missing) | unset (you have set no limit) | na

A limit nobody has set stays `unset`. No default is invented for how much of one stock
is too much, or how far a fall matters: those are the owner's to choose.

Text comes back with {placeholders} and the raw values beside it, so the page formats
money for its own locale.
"""
import datetime as dt, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analytics as A, figures as F, lynch as L, markets as MK, neff as N, plan as P, sectors as S
import thesis as T, valuation as V, watch as W

SCREEN = "research"
LIMITS = ("max_weight", "max_fall")
RATIO_OLD_DAYS = 100        # a quarter, and time for its results to be published
YEARLY_OLD_DAYS = 456       # fifteen months after a year end, the next one is due
PRICE_OLD_DAYS = 30


def limits(c, market):
    got = {r["field"]: r["value"] for r in c.execute(
        "SELECT field,value FROM screen_inputs WHERE screen=? AND market=? AND ticker=''",
        (SCREEN, market))}
    return {k: got.get(k) for k in LIMITS}


def save_limits(c, market, fields):
    """Fractions, 0 to 1; a blank clears one. -> error text, or None."""
    clean = {}
    for k, v in (fields or {}).items():
        if k not in LIMITS:
            continue
        f, ok = L.number(v)
        if not ok or (f is not None and not 0 < f <= 1):
            return "A limit has to be between 0 and 100 percent."
        clean[k] = f
    for k, f in clean.items():
        if f is None:
            c.execute("DELETE FROM screen_inputs WHERE screen=? AND market=? AND"
                      " ticker='' AND field=?", (SCREEN, market, k))
        else:
            c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,value,updated_at)"
                      " VALUES(?,?,'',?,?,?) ON CONFLICT(screen,market,ticker,field) DO"
                      " UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                      (SCREEN, market, k, f, dt.datetime.now().isoformat(timespec="seconds")))
    c.commit()
    return None


def trend(c, ticker, price, today=None):
    """Averages and the 52-week high from stored daily closes."""
    today = today or dt.date.today()
    rows = [(r["date"], r["close"]) for r in c.execute(
        "SELECT date, close FROM price_history WHERE ticker=? ORDER BY date DESC LIMIT 400",
        (ticker,))]
    out = {"ma50": None, "ma200": None, "high": None, "fall": None, "asof": None, "why": None}
    if not rows or not price:
        out["why"] = "no price history on file"
        return out
    out["asof"], last = rows[0]
    if (today - dt.date.fromisoformat(out["asof"])).days > PRICE_OLD_DAYS:
        out["why"] = "the price history has not been updated for a month"
        return out
    if not 2 / 3 < price / last < 1.5:
        out["why"] = "the latest price and the price history disagree, which usually means a split"
        return out
    closes = [p for _, p in rows]
    for n in (50, 200):
        if len(closes) >= n:
            out[f"ma{n}"] = sum(closes[:n]) / n
    year = (today - dt.timedelta(days=365)).isoformat()
    if rows[-1][0] <= year or len(rows) >= 200:
        out["high"] = max([price] + [p for d, p in rows if d >= year])
        out["fall"] = 1 - price / out["high"]
    else:
        out["why"] = "less than a year of prices on file"
    return out


def lots(row, open_lots, price, today=None):
    """What selling would involve: shares held past the long-term line and not yet.

    Lots are matched oldest first, as the rest of the app does. None when the shares held
    cannot be traced to dated purchases. The line is the one-year rule listed shares
    follow, so anything else reports its lots without a term.
    """
    today = today or dt.date.today()
    ls = open_lots.get(row["ticker"])
    if not ls or not row.get("held_since") or not price:
        return {"known": False, "why": row.get("held_xirr_note")
                or "the shares held cannot be traced to dated purchases"}
    dated = row.get("asset") in ("equity", None)
    z = lambda: {"quantity": 0.0, "value": 0.0, "gain": 0.0, "lots": 0}
    out = {"known": True, "termed": dated, "long": z(), "short": z(), "next": None,
           "days": A.LONG_TERM_DAYS}
    for d, q, p in ls:
        age = (today - dt.date.fromisoformat(d)).days
        b = out["long" if age > A.LONG_TERM_DAYS else "short"]
        b["quantity"] += q; b["value"] += q * price; b["gain"] += q * (price - p); b["lots"] += 1
        if age <= A.LONG_TERM_DAYS and dated and (out["next"] is None or d < out["next"]["bought"]):
            left = A.LONG_TERM_DAYS + 1 - age
            out["next"] = {"bought": d, "days": left, "quantity": 0.0,
                           "date": (today + dt.timedelta(days=left)).isoformat()}
    if out["next"]:
        out["next"]["quantity"] = sum(q for d, q, _ in ls if d == out["next"]["bought"])
    return out


def _old(asof, days, today):
    try:
        return (today - dt.date.fromisoformat(asof[:10])).days > days
    except (TypeError, ValueError):
        return False


def checks(x, today=None):
    """(buying, selling) for one stock, from figures already gathered. Pure."""
    today = today or dt.date.today()
    buy, sell = [], []

    def add(to, key, label, state, text, asof=None, old_after=None, **vals):
        to.append({"key": key, "label": label, "state": state, "text": text, "values": vals,
                   "asof": asof, "old": bool(asof and old_after and _old(asof, old_after, today))})

    price, v, ly, nf, tr, lim = x["price"], x["value"], x["lynch"], x["neff"], x["trend"], x["limits"]
    company, held = x["company"], x["held"]
    na = "Not a company, so this does not apply"
    M, R = "$", "%"

    # --- price against value
    per = [m["per_share"] for m in v["methods"].values() if m["per_share"] is not None] if v else []
    fin = (v.get("inputs") or {}).get("asof") if v else None
    if not company:
        add(buy, "value", "Price against value", "na", na)
        add(sell, "value", "Above every value estimate", "na", na)
    elif not price or len(per) < 2:
        why = "No price on file" if not price else (
            "Only one of the four formulas gives an answer" if per
            else "The four formulas have too little to work with")
        add(buy, "value", "Price against value", "unjudged", why, fin)
        add(sell, "value", "Above every value estimate", "unjudged", why, fin)
    else:
        st = "pass" if price <= v["buy_below"] else "watch" if price <= v["median"] else "fail"
        add(buy, "value", "Price against value", st,
            {"pass": "{price} is below {below}, the middle estimate less your margin of safety",
             "watch": "{price} is under the middle estimate of {mid}, but not by your margin of safety",
             "fail": "{price} is above the middle estimate of {mid}"}[st] + ". Estimates run from {lo} to {hi}",
            fin, YEARLY_OLD_DAYS, price=[price, M], below=[v["buy_below"], M],
            mid=[v["median"], M], lo=[min(per), M], hi=[max(per), M])
        over = price > max(per)
        add(sell, "value", "Above every value estimate", "flag" if over else "clear",
            "{price} is " + ("above" if over else "not above") + " the highest of the estimates, {hi}",
            fin, YEARLY_OLD_DAYS, price=[price, M], hi=[max(per), M])

    # --- the two screens
    if not company:
        add(buy, "lynch", "Lynch tests", "na", na)
        add(buy, "neff", "Neff screen", "na", na)
    else:
        q = ly["verdict"]
        st = ("unjudged" if q["judged"] < 2 else "fail" if q["failed"]
              else "pass" if q["passed"] == q["judged"] else "watch")
        add(buy, "lynch", "Lynch tests", st,
            f"{q['passed']} of {q['judged']} pass" if q["judged"] else "Nothing to judge it on",
            ly["debt_asof"], RATIO_OLD_DAYS)
        q = nf["verdict"] if nf else {"judged": 0, "failed": [], "clean": False, "passed": 0}
        st = "unjudged" if not q["judged"] else "pass" if q["clean"] else "fail" if q["failed"] else "unjudged"
        add(buy, "neff", "Neff screen", st,
            f"{q['passed']} of {q['judged']} rules pass" if q["judged"] else "Nothing to judge it on")

    # --- timing
    if tr["ma200"] is None:
        why = (tr["why"] or "fewer than 200 days of prices on file").capitalize()
        add(buy, "trend", "Price trend", "unjudged", why, tr["asof"])
        add(sell, "trend", "Trend has turned down", "unjudged", why, tr["asof"])
    else:
        up = price >= tr["ma200"]
        add(buy, "trend", "Price trend", "pass" if up else "fail",
            "{price} is " + ("above" if up else "below") + " its 200-day average of {ma}",
            tr["asof"], price=[price, M], ma=[tr["ma200"], M])
        down = tr["ma50"] < tr["ma200"]
        add(sell, "trend", "Trend has turned down", "flag" if down else "clear",
            "The 50-day average, {a}, is " + ("below" if down else "not below") + " the 200-day, {b}",
            tr["asof"], a=[tr["ma50"], M], b=[tr["ma200"], M])

    # --- the business
    e = x["eps"]
    if not company:
        add(sell, "earnings", "Earnings fell", "na", na)
        add(sell, "debt", "Heavy debt", "na", na)
    else:
        if len(e) < 2:
            add(sell, "earnings", "Earnings fell", "unjudged", "Fewer than two years of earnings on file")
        elif not 300 < (dt.date.fromisoformat(e[-1]["asof"]) - dt.date.fromisoformat(e[-2]["asof"])).days < 430:
            add(sell, "earnings", "Earnings fell", "unjudged",
                "The two latest yearly figures are not one year apart", e[-1]["asof"])
        else:
            fell = e[-1]["value"] < e[-2]["value"]
            add(sell, "earnings", "Earnings fell", "flag" if fell else "clear",
                "Earnings per share went from {a} to {b} in the latest year", e[-1]["asof"],
                YEARLY_OLD_DAYS, a=[e[-2]["value"], M], b=[e[-1]["value"], M])
        r = next(z for z in ly["rules"] if z["key"] == "debt")
        st = {"na": "na", "unjudged": "unjudged", "fail": "flag"}.get(r["state"], "clear")
        add(sell, "debt", "Heavy debt", st,
            "Debt is {d} times equity" if r["value"] is not None and st != "na"
            else (r["why"] or "").capitalize(), ly["debt_asof"], RATIO_OLD_DAYS,
            **({"d": [r["value"], "x"]} if r["value"] is not None else {}))

    # --- your own limits
    w, cap, tgt = x["weight"] or 0.0, lim["max_weight"], x["target"]
    if cap is None:
        add(buy, "size", "Room under your size limit", "unset", "You have not set a size limit")
        add(sell, "size", "Over your size limit", "unset", "You have not set a size limit")
    else:
        over = w > cap
        t = "It is {w} of this portfolio, and your limit is {cap}"
        add(buy, "size", "Room under your size limit", "fail" if w >= cap else "pass", t, w=[w, R], cap=[cap, R])
        add(sell, "size", "Over your size limit", "flag" if over else "clear", t, w=[w, R], cap=[cap, R])
    if tgt is None:
        add(buy, "target", "Below your target", "unset", "No target set on the Plan tab")
        add(sell, "target", "Above your target", "unset", "No target set on the Plan tab")
    else:
        t = "It is {w} of this portfolio, and your target is {tgt}"
        add(buy, "target", "Below your target", "pass" if w < tgt else "fail", t, w=[w, R], tgt=[tgt, R])
        add(sell, "target", "Above your target", "flag" if w > tgt else "clear", t, w=[w, R], tgt=[tgt, R])
    lim_f = lim["max_fall"]
    if lim_f is None:
        add(sell, "fall", "Fallen past your limit", "unset", "You have not set a fall that matters")
    elif tr["fall"] is None:
        add(sell, "fall", "Fallen past your limit", "unjudged",
            (tr["why"] or "Less than a year of prices on file").capitalize(), tr["asof"])
    else:
        add(sell, "fall", "Fallen past your limit", "flag" if tr["fall"] >= lim_f else "clear",
            "It is {f} below its 52-week high of {hi}, and your limit is {lim}", tr["asof"],
            f=[tr["fall"], R], hi=[tr["high"], M], lim=[lim_f, R])

    # --- your own prices and review date
    th = x.get("thesis") or {}
    for to, key, label, need, hit in (
            (buy, "buy_below", "Below your buy price", "You have not set a buy price", lambda p, l: p <= l),
            (sell, "sell_above", "Above your upper price", "You have not set an upper price", lambda p, l: p >= l),
            (sell, "sell_below", "Below your lower price", "You have not set a lower price", lambda p, l: p <= l)):
        lv = th.get(key)
        if lv is None:
            add(to, key, label, "unset", need)
        elif not price:
            add(to, key, label, "unjudged", "No price on file")
        elif T.split_since(x.get("ticker"), th["set"].get(key)):
            add(to, key, label, "unjudged",
                "The shares have split since you set {lv}, so check that price again", lv=[lv, M])
        else:
            on = hit(price, lv)
            add(to, key, label, ("pass" if on else "fail") if to is buy else ("flag" if on else "clear"),
                "{price} against the {lv} you set", price=[price, M], lv=[lv, M])
    if not th.get("review"):
        add(sell, "review", "Time to review", "unset", "You have not set a review date")
    else:
        due = th["review"] <= today.isoformat()
        add(sell, "review", "Time to review", "flag" if due else "clear",
            "You asked to look again on {day}", day=[th["review"], "d"])
    return buy, (sell if held else [])


def _tally(buy, sell):
    n = lambda xs, *s: sum(k["state"] in s for k in xs)
    return {"buy_passed": n(buy, "pass"), "buy_judged": n(buy, "pass", "watch", "fail"),
            "flags": n(sell, "flag"), "sell_judged": n(sell, "flag", "clear"),
            "unset": n(buy + sell, "unset"), "unjudged": n(buy + sell, "unjudged"),
            "old": sum(k["old"] for k in buy + sell)}


def results(c, market=None, today=None):
    """Every holding and watched stock. Reads only what is stored; no network."""
    mk = MK.get(market)["key"]
    rows, _ = A.results(c, market=mk)
    lim, tg, assume = limits(c, mk), P.targets(c, mk), V.assumptions()
    th, day = T.load(c, mk), (today or dt.date.today()).isoformat()
    ly = {r["ticker"]: r for r in L.results(c, mk, rows=rows)["rows"]}
    nf = {r["ticker"]: r for r in N.results(c, mk)["rows"]}
    open_lots = A._open_lots(c, mk)
    through = {r["ticker"]: r for r in P.lookthrough(c, mk)["rows"] if r["via_funds"] > 0}
    out = []

    def build(t, price, base, row):
        company = t in ly
        tr = trend(c, t, price, today)
        x = {"ticker": t, "thesis": th.get(t), "price": price, "company": company, "held": base["held"], "weight": base["weight"],
             "value": V.value(c, t, price, assume) if company else None,
             "lynch": ly.get(t), "neff": nf.get(t), "trend": tr, "limits": lim,
             "eps": L._eps(c, t) if company else [],
             "target": tg[t] / 100 if t in tg else None}
        buy, sell = checks(x, today)
        via = through.get(P._norm(t)) or through.get(t)
        out.append({"ticker": t, **base, "price": price, "company": company, "buy": buy,
                    "sell": sell, "tally": _tally(buy, sell), "trend": tr, "lynch": ly.get(t),
                    "review_due": bool((th.get(t) or {}).get("review")) and th[t]["review"] <= day,
                    "results": F.next_results(c, t, today) if company else None,
                    "lots": lots(row, open_lots, price, today) if row else None,
                    "through_funds": {"value": via["via_funds"], "weight": via["weight"],
                                      "funds": [f["fund"] for f in via["via"]]} if via else None})

    for r in rows:
        if r["market_value"] <= 0:
            continue
        build(r["ticker"], r["market_value"] / r["quantity"] if r.get("quantity") else None,
              {"name": r.get("name"), "held": True, "weight": r["weight"], "asset": r.get("asset"),
               "sector_label": r.get("sector_label"), "market_value": r["market_value"]}, r)
    names = A.company_names(c)
    for t in W.tickers(c, mk):
        build(t, W.last_price(c, t)[0],
              {"name": names.get(t), "held": False, "weight": None, "asset": "equity",
               "sector_label": None, "market_value": None}, None)
    out.sort(key=lambda r: (-r["tally"]["flags"], -(r["market_value"] or 0)))
    return {"market": mk, "limits": lim, "rows": out, "decisions": T.decisions(c, mk),
            "figures": F.pe_age(c, [r["ticker"] for r in out if r["company"]])}


def detail(c, market, ticker, refresh=None):
    """One stock, after bringing its price history up to date (once a day at most)."""
    import history as H
    mk, t = MK.get(market)["key"], (ticker or "").upper()
    # A stock since sold or unfollowed still has a log worth pricing.
    known = (t in W.tickers(c, mk) or W.held(c, mk, t)
             or (bool(T.decisions(c, mk, t)) and not W.clash(c, mk, t)))
    note = None
    if known:
        status, why = (refresh or H.refresh)(c, t, mk)
        note = why if status == "failed" else None
    d = results(c, mk)
    return {"market": mk, "limits": d["limits"], "ticker": t, "note": note,
            "thesis": T.load(c, mk).get(t), "decisions": T.decisions(c, mk, t),
            "actions": T.ACTIONS,
            "row": next((r for r in d["rows"] if r["ticker"] == t), None)}
