# SPDX-License-Identifier: Apache-2.0
"""Three tests drawn from Peter Lynch: growth, the price paid for it, and debt.

Lynch never published an official list of three. These are the ones he leaned on most
that a database can answer, and the page says so. Each comes out as pass, watch, fail or
*not judged*. The last is not a soft fail: a missing figure must never read as a bad one.

  * **Growth.** Yearly growth in diluted EPS over the years on file. He liked steady
    growers and distrusted very fast ones, so growth above the band is "watch".
  * **Price for growth (PEG).** P/E divided by the growth rate. He called a P/E equal to
    the growth rate fairly priced, and one at twice the rate very negative.
  * **Debt.** Debt against equity. Not applied to a lender, whose business is borrowing.

He meant growth to come. Filings only hold growth that has been, so a row says which it
used, and a rate the user types replaces it. A derived rate is capped inside the PEG, as
the Neff screen does, because a compound rate off a bad year would make anything look
cheap; a typed one never is.

    python3 app/lynch.py [us|in]
"""
import datetime as dt, math, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analytics as A, figures as F, markets as MK, neff as N, sectors as S, valuation as V, watch as W

SCREEN = "lynch"
DIALS = {"growth_min": 0.10, "growth_max": 0.25, "peg_good": 1.0, "peg_bad": 2.0,
         "debt_good": 0.33, "debt_bad": 1.0}
PAIRS = (("growth_min", "growth_max"), ("peg_good", "peg_bad"), ("debt_good", "debt_bad"))
FAST = 0.20
GROWTH_CAP = 0.25
MIN_YEARS = 3
TYPES = {"slow": "Slow grower", "stalwart": "Stalwart", "fast": "Fast grower",
         "shrinking": "Shrinking", "cyclical": "Cyclical", "turnaround": "Turnaround",
         "asset": "Asset play"}
# These three are a judgement about the business. No ratio can tell them apart.
MANUAL_TYPES = ("cyclical", "turnaround", "asset")
TYPE_NOTE = {
    "cyclical": "A low P/E on a cyclical often marks the top of its cycle, so read the "
                "PEG the other way round.",
    "turnaround": "Past growth says little about a turnaround. Debt is the test that matters.",
    "asset": "An asset play is bought for what it owns, which none of these tests measure."}


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


def _stored(c, market):
    out = {}
    for r in c.execute("SELECT ticker,field,value,text_value FROM screen_inputs"
                       " WHERE screen=? AND market=?", (SCREEN, market)):
        out.setdefault(r["ticker"], {})[r["field"]] = (
            r["value"] if r["value"] is not None else r["text_value"])
    return out


def dials(c, market):
    d = dict(DIALS)
    d.update({k: v for k, v in _stored(c, market).get("", {}).items() if k in DIALS})
    return d


def _put(c, market, ticker, field, value=None, text=None):
    if value is None and text is None:
        c.execute("DELETE FROM screen_inputs WHERE screen=? AND market=? AND ticker=?"
                  " AND field=?", (SCREEN, market, ticker, field))
        return
    c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,value,text_value,"
              "updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(screen,market,ticker,field)"
              " DO UPDATE SET value=excluded.value, text_value=excluded.text_value,"
              " updated_at=excluded.updated_at",
              (SCREEN, market, ticker, field, value, text, _now()))


def number(v):
    """(float or None for blank, ok). Refuses anything that is not a finite number."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, True
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None, False
    return (f, True) if math.isfinite(f) else (None, False)


def save_dials(c, market, fields):
    """Store cutoffs; a blank goes back to the default. -> error text, or None."""
    new, clean = dials(c, market), {}
    for k, v in (fields or {}).items():
        if k not in DIALS:
            continue
        f, ok = number(v)
        if not ok or (f is not None and f < 0):
            return "Every cutoff has to be a number, zero or more."
        clean[k] = f
        new[k] = DIALS[k] if f is None else f
    for lo, hi in PAIRS:
        if new[lo] >= new[hi]:
            return "In each pair the first cutoff has to be below the second."
    for k, f in clean.items():
        _put(c, market, "", k, f)
    c.commit()
    return None


def save_stock(c, market, ticker, fields):
    """Store a typed growth rate or company type. -> error text, or None."""
    t = W.clean(ticker, market)
    if not t:
        return "No symbol given."
    g, ok = number(fields.get("growth"))
    if not ok or (g is not None and not -1 < g <= 5):
        return "Growth has to be a yearly percentage, such as 15."
    ty = str(fields.get("type") or "").strip().lower() or None
    if ty and ty not in MANUAL_TYPES:
        return "Unknown company type."
    if "growth" in fields:
        _put(c, market, t, "growth", g)
    if "type" in fields:
        _put(c, market, t, "type", text=ty)
    c.commit()
    return None


def _eps(c, ticker):
    return [dict(r) for r in c.execute(
        "SELECT asof, value, source FROM fundamentals WHERE ticker=? AND"
        " metric='eps_diluted' AND value IS NOT NULL ORDER BY asof", (ticker,))]


def yearly_rate(series):
    """Compound growth a year between the first and last figures, by the calendar.

    Counting figures instead of time goes wrong when a company changes its year end or a
    year is missing: three figures can span more than three years.
    """
    a, b = series[0], series[-1]
    if a["value"] <= 0 or b["value"] <= 0:
        return None
    years = (dt.date.fromisoformat(b["asof"]) - dt.date.fromisoformat(a["asof"])).days / 365.25
    if abs(years - round(years)) < 0.05:       # a 52-week year is still a year
        years = round(years)
    return round((b["value"] / a["value"]) ** (1 / years) - 1, 6) if years >= 1 else None


def _band(v, good, bad):
    return "pass" if v <= good else "fail" if v > bad else "watch"


def judge(price, eps, series, growth_typed, debt, negative_equity, lender, d):
    """The three rules as a pure function. -> (rules, growth, peg, pe)"""
    rules = []

    def rule(key, label, state, value=None, why=None):
        rules.append({"key": key, "label": label, "state": state, "value": value, "why": why})

    g, why = growth_typed, None
    vals = [r["value"] for r in series]
    losing = bool(vals) and vals[-1] <= 0
    if g is None:
        if losing:
            why = "it lost money in its latest year on file"
        elif len(vals) < MIN_YEARS:
            why = f"needs {MIN_YEARS} years of earnings, and {len(vals) or 'none'} on file"
        else:
            g = yearly_rate(series)
            if g is None:
                why = "earnings went from a loss to a profit, so there is no yearly rate"
    if g is None:
        rule("growth", "Growth", "fail" if losing else "unjudged", None, why)
    else:
        rule("growth", "Growth", "fail" if g < 0 else
             "pass" if d["growth_min"] <= g <= d["growth_max"] else "watch", g,
             "slower than the band" if 0 <= g < d["growth_min"] else
             "faster than Lynch trusted to last" if g > d["growth_max"] else None)

    pe = price / eps if price and eps and eps > 0 else None
    used = g if growth_typed is not None or g is None else min(g, GROWTH_CAP)
    peg = pe / (used * 100) if pe and used and used > 0 else None
    if peg is None:
        rule("peg", "Price for growth", "unjudged", None,
             "no price on file" if not price else
             "no earnings figure on file" if eps is None else
             "no profit, so no P/E" if eps <= 0 else
             "needs a growth rate" if g is None else "earnings are not growing")
    else:
        rule("peg", "Price for growth", _band(peg, d["peg_good"], d["peg_bad"]), peg,
             f"worked out at {GROWTH_CAP:.0%} growth, the most this screen will assume "
             "from past years" if used != g else None)

    if lender:
        rule("debt", "Debt", "na", debt, "a lender borrows for a living, so this test does not apply")
    elif negative_equity:
        rule("debt", "Debt", "fail", None, "it owes more than it owns")
    elif debt is None:
        rule("debt", "Debt", "unjudged", None, "debt is not on file")
    else:
        rule("debt", "Debt", _band(debt, d["debt_good"], d["debt_bad"]), debt)
    return rules, g, peg, pe


def verdict(rules):
    n = lambda s: sum(r["state"] == s for r in rules)
    judged = n("pass") + n("watch") + n("fail")
    return {"passed": n("pass"), "watch": n("watch"), "failed": n("fail"),
            "judged": judged, "unjudged": n("unjudged"),
            "clean": judged > 1 and n("pass") == judged and not n("unjudged")}


def one(c, ticker, price, typed, d):
    typed = typed or {}
    ins, src = N.resolve(c, ticker, price)
    series = _eps(c, ticker)
    debt, neg = F.on_file(c, ticker, "debt_to_equity"), F.on_file(c, ticker, "equity_negative")
    if debt and neg:                       # whichever was read last is the current state
        debt, neg = (None, neg) if neg["asof"] > debt["asof"] else (debt, None)
    rules, g, peg, pe = judge(price, ins["eps"], series, typed.get("growth"),
                              debt["value"] if debt else None, bool(neg),
                              F.is_lender(c, ticker), d)
    auto = (None if g is None else "shrinking" if g < 0 else
            "slow" if g < d["growth_min"] else "stalwart" if g < FAST else "fast")
    ty = typed.get("type") or auto
    dy = ins["dividend"] / price if price and ins["dividend"] is not None else None
    return {"ticker": ticker, "price": price, "eps": ins["eps"], "eps_source": src["eps"],
            "pe": pe, "growth": g, "peg": peg, "debt": debt["value"] if debt else None,
            "growth_typed": typed.get("growth") is not None,
            "growth_years": len(series), "eps_estimated": bool(series) and series[-1]["source"] == F.DERIVED, "eps_asof": series[-1]["asof"] if series else None,
            "debt_asof": debt["asof"] if debt else None,
            "debt_source": (debt["source"] or "unrecorded") if debt else None,
            "dividend_yield": dy, "type": ty, "type_label": TYPES.get(ty),
            "type_typed": bool(typed.get("type")), "type_note": TYPE_NOTE.get(ty),
            "rules": rules, "verdict": verdict(rules)}


def results(c, market=None, rows=None):
    """Every company held, plus every stock watched."""
    mk = MK.get(market)["key"]
    d, typed = dials(c, mk), _stored(c, mk)
    rows = rows if rows is not None else A.results(c, market=mk)[0]
    names, out, na = A.company_names(c), [], []
    for r in sorted((x for x in rows if x["market_value"] > 0), key=lambda x: -x["market_value"]):
        t = r["ticker"]
        if (r.get("sector") or S.sector_of(t)) in V.SKIP_SECTORS or r.get("asset") in V.SKIP_ASSETS:
            na.append(t)
            continue
        price = r["market_value"] / r["quantity"] if r.get("quantity") else None
        out.append({"name": names.get(t), "held": True, "weight": r["weight"],
                    **one(c, t, price, typed.get(t), d)})
    for t in W.tickers(c, mk):
        out.append({"name": names.get(t), "held": False, "weight": None,
                    **one(c, t, W.last_price(c, t)[0], typed.get(t), d)})
    return {"market": mk, "rows": out, "not_applicable": na, "dials": d, "defaults": DIALS,
            "types": {k: TYPES[k] for k in MANUAL_TYPES}, "cap": GROWTH_CAP,
            "missing": F.missing(c, mk)}


def main(argv=None):
    import db as D
    argv = sys.argv[1:] if argv is None else argv
    d = results(D.connect(), argv[0] if argv else "us")
    f = lambda v, s: "-" if v is None else s.format(v)
    print(f"{'':14}{'growth':>9}{'P/E':>8}{'PEG':>7}{'debt':>7}  result")
    for r in d["rows"]:
        v = r["verdict"]
        print(f"{r['ticker'][:13]:14}{f(r['growth'], '{:.0%}'):>9}{f(r['pe'], '{:.1f}'):>8}"
              f"{f(r['peg'], '{:.2f}'):>7}{f(r['debt'], '{:.2f}'):>7}  "
              f"{v['passed']} of {v['judged']} pass" + (f", {v['unjudged']} not judged" if v["unjudged"] else ""))


if __name__ == "__main__":
    main()
