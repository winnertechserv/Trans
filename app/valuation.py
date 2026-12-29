"""Intrinsic value per holding, computed four ways — estimates, never advice.

"The Buffett formula" is not one thing. Buffett never published a formula; what he
published, in the 1986 letter, was a *definition* — owner earnings, being reported
earnings plus depreciation, depletion, amortisation and other non-cash charges, less the
capital expenditure the business needs to hold its competitive position. What people do
with that definition varies enormously, and the four common answers disagree by multiples
on the same company. So all four are computed and shown side by side rather than one
being picked and called the answer:

  owner_earnings_dcf  Owner earnings projected `years` ahead at g, discounted at r, plus
                      a perpetuity terminal value. Closest to what Buffett describes
                      doing, and the most sensitive to its own assumptions.
  gordon              The same arithmetic with the projection collapsed to one step:
                      OE x (1+g) / (r - g). Diverges as g approaches r.
  graham              Benjamin Graham's EPS x (8.5 + 2g). Widely reattributed to Buffett
                      online; it is not his, and it is a rule of thumb from an era of
                      4.4% AAA yields, so it is here for comparison, not authority.
  ten_cap             Ten times pre-tax owner earnings — a 10% pre-tax yield on the
                      business. A back-of-envelope screen, not a valuation.

Maintenance capex is the one term in Buffett's definition nobody reports. Total capex
stands in for it, which is conservative for a company spending to grow and roughly right
for a steady one. Every row says so, because that substitution is the single biggest
reason two people get different numbers out of "the same" formula.

Nothing is guessed. No cash-flow filing, negative owner earnings, a growth rate at or
above the discount rate — each gets a reason instead of a figure. A number withheld is
information; a number invented is not.
"""
# SPDX-License-Identifier: Apache-2.0
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db as D
import config as CFG
import sectors as S

METHODS = ("owner_earnings_dcf", "gordon", "graham", "ten_cap")

METHOD_META = {
    "owner_earnings_dcf": ("Owner-earnings DCF",
                           "Owner earnings grown at g for the projection window, "
                           "discounted at r, plus a perpetuity terminal value."),
    "gordon":             ("Gordon growth",
                           "OE x (1+g) / (r - g) — the perpetuity with no explicit "
                           "projection window."),
    "graham":             ("Graham formula",
                           "EPS x (8.5 + 2g). Graham's, not Buffett's, and shown for "
                           "comparison."),
    "ten_cap":            ("Ten cap",
                           "10 x pre-tax owner earnings — a 10% pre-tax yield on the "
                           "business."),
}

# The six figures a valuation needs, and the SEC concept each one comes from. They are
# stored per fiscal year in `fundamentals`, keyed on the period end date, so the series
# is available for a growth rate as well as the latest level.
INPUT_METRICS = ("operating_cash_flow", "capex", "pretax_income",
                 "depreciation_amortisation", "eps_diluted", "shares_diluted")

# Sectors and asset classes where none of these four formulas mean anything. A fund has
# no owner earnings, and gold has no earnings at all. Saying so is better than running
# the arithmetic on whatever happens to be in the table.
SKIP_SECTORS = {"broad_etf", "thematic_etf", "commodity_etf", "reit_etf", "crypto"}
SKIP_ASSETS = {"crypto", "mf", "bond", "sgb"}

# Where a figure came from. The two routes are not equivalent and the difference is not
# cosmetic: "sec" is the number as tagged in the filing itself, "yahoo" is a vendor's
# normalised rendering of it, which for an Indian name also silently settles the
# consolidated-versus-standalone question. A row stored before this was recorded is
# UNKNOWN_SOURCE and says so — the one thing worse than a missing label is a guessed one.
UNKNOWN_SOURCE = "unknown"
SOURCE_LABEL = {"demo": "invented for the demo", "sec": "SEC filing", "yahoo": "Yahoo", "yahoo_est": "worked out from Yahoo",
                "yahoo_lt": "Yahoo, long-term debt only",
                UNKNOWN_SOURCE: "unrecorded"}
SOURCE_DETAIL = {
    "sec": "read from the company's own filing, as tagged in its XBRL facts",
    "yahoo": "Yahoo's normalised statements, a step further from the filing than the "
             "document itself — and for an Indian holding the consolidated-versus-"
             "standalone choice is Yahoo's, not yours",
    "yahoo_lt": "long-term debt over equity, from Yahoo's copy of the latest quarterly "
                "balance sheet, to match figures read from filings",
    "yahoo_est": "net income divided by year-end shares, both from Yahoo, for a company "
                 "whose reported per-share figures it does not carry. Not diluted, so "
                 "earnings per share read slightly high",
    UNKNOWN_SOURCE: "stored before this dashboard recorded where figures came from — "
                    "refresh the valuations to stamp it",
}


def source_note(srcs):
    """One sentence naming the provenance of a holding's figures, or None.

    Returns None only for a holding with no figures at all. A mixture is spelled out
    rather than reduced to the dominant source: if three years came off the filing and
    one came from a vendor, the row that averages them is not purely either.
    """
    srcs = sorted(s for s in srcs if s)
    if not srcs:
        return None
    if len(srcs) == 1:
        s = srcs[0]
        return f"{SOURCE_LABEL.get(s, s)} — {SOURCE_DETAIL.get(s, 'source not described')}"
    return ("mixed sources: " + ", ".join(SOURCE_LABEL.get(s, s) for s in srcs)
            + ". Figures from different routes are not strictly comparable; open the "
              "history to see which years came from where")

# How close g may come to the discount rate before the Gordon perpetuity stops meaning
# anything. Not a dial: it is a property of the formula, not a preference.
NARROW_GAP = 0.03

# What counts as maintenance capex — the one term in Buffett's definition that no
# company reports, and the single biggest lever over every figure this module produces.
# For a large company in the middle of a buildout, "total" can show owner earnings
# shrinking while "depreciation" shows the same filings growing, with valuations more than
# ten times apart. Same company, same arithmetic, one judgement call. It is a dial because it is a judgement, and the
# dashboard names the one in force beside every figure.
#
#   total         every dollar of capex is maintenance. Conservative, and right for a
#                 steady business; it treats a company building new capacity as one
#                 whose earnings are evaporating.
#   depreciation  depreciation stands in, so capex above it counts as growth
#                 investment. The usual textbook proxy, and generous to a heavy
#                 spender — it assumes the buildout pays off.
#   lesser        the smaller of the two. Never claims more maintenance than was
#                 actually spent, never counts growth spend as maintenance.
CAPEX_BASES = ("total", "depreciation", "lesser")
DEFAULT_CAPEX_BASIS = "total"

CAPEX_BASIS_LABEL = {
    "total": "all capex",
    "depreciation": "depreciation stands in",
    "lesser": "the lesser of capex and depreciation",
}


def maintenance_capex(capex, da, basis=DEFAULT_CAPEX_BASIS):
    """What to subtract from operating cash flow, or None if it cannot be known.

    A basis that needs depreciation and does not have it returns None rather than
    quietly falling back to total capex. Falling back would be the one change that
    moves a figure by multiples without saying so.
    """
    if basis == "total":
        return capex
    if da is None:
        return None
    if basis == "depreciation":
        return da
    if basis == "lesser":
        return da if capex is None else min(capex, da)
    return capex

DEFAULTS = {
    "discount_rate": 0.10,     # the hurdle; Buffett's own was the long bond, then a floor
    "terminal_growth": 0.025,  # roughly long-run nominal GDP; must stay below the hurdle
    "years": 10,
    "growth_cap": 0.15,        # bounds |g|, because a 3-year CAGR extrapolates badly
    "margin_of_safety": 0.25,
    "maintenance_capex": DEFAULT_CAPEX_BASIS,
}


def assumptions(cfg=None):
    """The dials, with config.json's `valuation` block layered over the defaults.

    Returned whole and shown in the UI beside every figure: a valuation is an argument
    about assumptions, and one whose assumptions are hidden is not checkable.
    """
    cfg = CFG.valuation() if cfg is None else cfg
    a = dict(DEFAULTS)
    for k in DEFAULTS:
        v = cfg.get(k)
        if v is None or k == "maintenance_capex":   # a string dial, handled below
            continue
        try:
            a[k] = int(v) if k == "years" else float(v)
        except (TypeError, ValueError):
            continue                      # a malformed dial falls back, never crashes
    a["years"] = max(1, min(int(a["years"]), 50))
    basis = str(cfg.get("maintenance_capex") or DEFAULT_CAPEX_BASIS).strip().lower()
    a["maintenance_capex"] = basis if basis in CAPEX_BASES else DEFAULT_CAPEX_BASIS
    a["growth"] = {str(k).upper(): float(v)
                   for k, v in (cfg.get("growth") or {}).items()}
    return a


def _facts(c, ticker):
    """({metric: [(asof, value, source), ...]} oldest first, {sources used}).

    The sources come back alongside the figures rather than being looked up separately
    because they are a property of the individual rows, not of the ticker: a holding
    the SEC route could not reach is filled from Yahoo, and one whose filing was read
    directly is not. A row written before provenance was recorded has none, and that is
    reported as unknown rather than guessed at.
    """
    out, srcs = {}, set()
    qs = ",".join("?" * len(INPUT_METRICS))
    for r in c.execute("SELECT metric,asof,value,source FROM fundamentals"
                       f" WHERE ticker=? AND metric IN ({qs}) AND value IS NOT NULL"
                       " ORDER BY asof", (ticker.upper(), *INPUT_METRICS)):
        src = r["source"] or UNKNOWN_SOURCE
        out.setdefault(r["metric"], []).append((r["asof"], r["value"], src))
        srcs.add(src)
    return out, srcs


def sources(c, ticker):
    """{source} across every valuation input on file for this ticker."""
    return _facts(c, ticker)[1]


def history(c, ticker, basis=DEFAULT_CAPEX_BASIS):
    """Per-fiscal-year input rows, oldest first.

    One row per period end date present in the table. Owner earnings are operating cash
    flow less maintenance capex: Buffett's "earnings + non-cash charges - maintenance
    capex" reaches the same place through the cash flow statement, and does it without
    having to guess which accruals were non-cash. What counts as maintenance capex is
    `basis` — see CAPEX_BASES; it is the assumption the whole module turns on.

    Pre-tax owner earnings add depreciation back and take maintenance capex off, so on
    the "depreciation" basis the two cancel and the figure is simply pre-tax income.
    That is the right answer, not a coincidence: if replacing what wore out costs
    exactly what was written off, nothing is left to adjust.
    """
    f, _srcs = _facts(c, ticker)
    dates = sorted({d for s in f.values() for d, _, _ in s})
    rows = []
    for d in dates:
        row, year_srcs = {"asof": d}, set()
        for m in INPUT_METRICS:
            hit = next(((v, sc) for dd, v, sc in f.get(m, []) if dd == d), None)
            row[m] = hit[0] if hit else None
            if hit:
                year_srcs.add(hit[1])
        # Per year, not per holding: a gap filled from a vendor for one fiscal year
        # sits next to filing figures for the others, and the growth rate spans both.
        row["sources"] = sorted(year_srcs)
        cfo, capex = row["operating_cash_flow"], row["capex"]
        da, pre = row["depreciation_amortisation"], row["pretax_income"]
        maint = maintenance_capex(capex, da, basis)
        row["maintenance_capex"] = maint
        row["owner_earnings"] = (cfo - maint) if None not in (cfo, maint) else None
        row["pretax_owner_earnings"] = (pre + da - maint) \
            if None not in (pre, da, maint) else None
        rows.append(row)
    return rows


def cagr(series):
    """Compound annual rate across a series of yearly figures, or None.

    Undefined where either end is non-positive — a swing through zero has no compound
    rate, and forcing one produces a confident number with no meaning behind it.

    A gap in the middle is a gap, not a missing year: the rate compounds over the
    distance between the first and last figures present, not over how many survived the
    filter. Counting survivors turns 100 -> (nothing) -> 121 into 21% a year instead of
    10%, and nothing downstream would question it.
    """
    present = [(i, v) for i, v in enumerate(series) if v is not None]
    if len(present) < 2:
        return None
    (i0, first), (i1, last) = present[0], present[-1]
    if first <= 0 or last <= 0:
        return None
    return (last / first) ** (1.0 / (i1 - i0)) - 1.0


def growth(c, ticker, hist=None, a=None):
    """(rate, source, clamped) — the growth assumption and where it came from.

    Order of preference: an explicit per-ticker figure in config, then the compound rate
    of owner earnings, then of diluted EPS, then reported revenue growth. Each is weaker
    than the last, so the source travels with the number.

    Whatever it is, it is clamped to +/- `growth_cap`. Three fiscal years is a short base
    to extrapolate a decade from, and an unclamped CAGR off a cyclical trough — one
    chip maker's EPS went 0.70 -> 7.59 -> 74.33 — compounds a recovery into a perpetuity and produces
    a valuation off by an order of magnitude.
    """
    a = a or assumptions()
    hist = history(c, ticker, a["maintenance_capex"]) if hist is None else hist
    over = a["growth"].get(ticker.upper())
    if over is not None:
        return over, "config override", False
    g = cagr([r["owner_earnings"] for r in hist])
    src = "owner-earnings CAGR"
    if g is None:
        g = cagr([r["eps_diluted"] for r in hist])
        src = "diluted-EPS CAGR"
    if g is None:
        r = c.execute("SELECT value FROM fundamentals WHERE ticker=? AND metric="
                      "'revenue_growth' AND value IS NOT NULL ORDER BY asof DESC LIMIT 1",
                      (ticker.upper(),)).fetchone()
        if r:
            g, src = r["value"], "reported revenue growth"
    if g is None:
        return None, None, False
    cap = abs(a["growth_cap"])
    clamped = abs(g) > cap
    return (max(-cap, min(cap, g)), src, clamped)


# --- the four formulas --------------------------------------------------------------
# Each takes the prepared inputs and returns (value per share, note, caveat). A note
# means no figure and says why. A caveat means there is a figure but something about it
# needs saying out loud — the two are different, and collapsing them would either hide a
# weak number or throw away a usable one.

CAPEX_HEAVY = "owner earnings are negative — capex exceeds operating cash flow"


def negative_oe_reason(cfo, basis=DEFAULT_CAPEX_BASIS):
    """Why owner earnings came out negative. There are two very different answers.

    Usually it is capex above operating cash flow — a company spending hard, which is
    what the figure is meant to catch. But for a lender it is operating cash flow itself
    that is negative, because loan book growth is an operating outflow: one
    large lender's operating cash outflow was over sixty times its capex. Blaming
    capex there is simply false, and the deeper point is that owner earnings do not
    measure the same thing for a balance-sheet business at all.
    """
    if cfo is not None and cfo < 0:
        return ("operating cash flow is itself negative, not capex — usual for a lender, "
                "whose loan book growth is an operating outflow. Owner earnings do not "
                "measure the same thing for a balance-sheet business")
    if basis == "depreciation":
        return "owner earnings are negative — depreciation exceeds operating cash flow"
    if basis == "lesser":
        return ("owner earnings are negative — maintenance capex, the lesser of capex "
                "and depreciation, exceeds operating cash flow")
    return CAPEX_HEAVY


def _dcf(oe, shares, g, a, why=None, missing=None):
    r, tg, n = a["discount_rate"], a["terminal_growth"], a["years"]
    if oe is None or shares in (None, 0):
        return None, missing or "needs owner earnings and a diluted share count", None
    if oe <= 0:
        return None, why or CAPEX_HEAVY, None
    if r <= tg:
        return None, f"discount rate {r:.1%} must exceed terminal growth {tg:.1%}", None
    pv, cash = 0.0, oe
    for t in range(1, n + 1):
        cash *= (1 + g)
        pv += cash / (1 + r) ** t
    pv += (cash * (1 + tg) / (r - tg)) / (1 + r) ** n
    caveat = ("owner earnings are shrinking, so the projection falls every year"
              if g < 0 else None)
    return pv / shares, None, caveat


def _gordon(oe, shares, g, a, why=None, missing=None):
    """OE x (1+g) / (r - g).

    The perpetuity only converges while g stays below the hurdle, and a near-term growth
    rate frequently does not — a company compounding owner earnings at 15% breaks a 10%
    discount rate outright. Rather than withhold the column for every fast grower, the
    rate falls back to the terminal one, which is the only growth a business can
    actually sustain forever, and the substitution is named on the row. Using the
    near-term rate in a perpetuity would not be a better answer; it would be infinity.
    """
    r, tg = a["discount_rate"], a["terminal_growth"]
    if oe is None or shares in (None, 0):
        return None, missing or "needs owner earnings and a diluted share count", None
    if oe <= 0:
        return None, why or CAPEX_HEAVY, None
    caveat = None
    if g >= r:
        if tg >= r:
            return None, (f"neither growth {g:.1%} nor terminal growth {tg:.1%} is below "
                          f"the discount rate {r:.1%}"), None
        caveat = (f"g of {g:.1%} is not below the {r:.1%} hurdle, so the perpetuity uses "
                  f"the sustainable {tg:.1%} instead")
        g = tg
    elif r - g < NARROW_GAP:
        # Just below the hurdle is the formula's worst neighbourhood: the denominator is
        # a rounding error, and the figure that comes out is arithmetically correct and
        # worth nothing. One company landed 0.19 points under a 10% hurdle and Gordon
        # valued it at 25x what the DCF did off the same owner earnings. The value still prints
        # — refusing it would hide a real property of the formula the user chose — but
        # it does not get to print unqualified.
        caveat = (f"g of {g:.1%} sits only {(r - g) * 100:.2f} points below the {r:.1%} "
                  f"hurdle, so this capitalises owner earnings at {(1 + g) / (r - g):.0f}x. "
                  "A tenth of a point either way moves it by multiples — the perpetuity "
                  "is unusable this close to the discount rate")
    return oe * (1 + g) / (r - g) / shares, None, caveat


def _graham(eps, g):
    """EPS x (8.5 + 2g), with g in percentage points.

    Graham's, from Security Analysis, and routinely misattributed to Buffett. It was
    calibrated against AAA yields near 4.4% and it multiplies a single year's earnings,
    so a cyclical at the top of its cycle comes out looking enormous. Flagged when the
    multiplier runs past 30x, which is where the formula stops describing anything.
    """
    if eps is None:
        return None, "needs diluted EPS", None
    if eps <= 0:
        return None, "earnings per share are negative", None
    mult = 8.5 + 2 * (g * 100)
    if mult <= 0:
        return None, f"the multiplier 8.5 + 2g is {mult:.1f} at g = {g:.1%}", None
    caveat = (f"a {mult:.1f}x multiple on one year of EPS — Graham's formula has no "
              "ceiling and overstates a peak-cycle year" if mult > 30 else None)
    return eps * mult, None, caveat


def _ten_cap(pre_oe, shares, missing=None):
    if pre_oe is None or shares in (None, 0):
        return None, missing or ("needs pre-tax income, depreciation and capex, and a "
                                 "diluted share count"), None
    if pre_oe <= 0:
        return None, "pre-tax owner earnings are negative", None
    return 10 * pre_oe / shares, None, None


def value(c, ticker, price=None, a=None):
    """Every formula's answer for one ticker, with the inputs that produced them."""
    a = a or assumptions()
    ticker = ticker.upper()
    basis = a["maintenance_capex"]
    hist = history(c, ticker, basis)
    srcs = sources(c, ticker)
    out = {"ticker": ticker, "price": price,
           "methods": {m: {"per_share": None, "note": None, "caveat": None}
                       for m in METHODS},
           "inputs": None, "note": None, "median": None, "spread": None,
           "n_methods": 0, "buy_below": None, "upside": None,
           "sources": sorted(srcs), "source_note": source_note(srcs)}
    if not hist:
        out["note"] = ("no cash-flow figures on file — say `refresh valuations` in "
                       "Claude Code, which pulls SEC filing facts for US holdings and "
                       "Yahoo statements for Indian ones")
        for m in METHODS:
            out["methods"][m]["note"] = "no inputs"
        return out

    last = hist[-1]
    g, gsrc, clamped = growth(c, ticker, hist, a)
    shares = last["shares_diluted"]
    oe, pre_oe, eps = (last["owner_earnings"], last["pretax_owner_earnings"],
                       last["eps_diluted"])
    out["inputs"] = {
        "asof": last["asof"], "years_of_history": len(hist),
        "sources": sorted(srcs), "source_note": source_note(srcs),
        "source_labels": [SOURCE_LABEL.get(x, x) for x in sorted(srcs)],
        "history": [{"asof": h["asof"], "sources": h["sources"],
                     "owner_earnings": h["owner_earnings"]} for h in hist],
        "operating_cash_flow": last["operating_cash_flow"], "capex": last["capex"],
        "maintenance_capex": last["maintenance_capex"],
        "maintenance_capex_basis": basis,
        "maintenance_capex_label": CAPEX_BASIS_LABEL.get(basis, basis),
        "owner_earnings": oe, "pretax_income": last["pretax_income"],
        "depreciation_amortisation": last["depreciation_amortisation"],
        "pretax_owner_earnings": pre_oe, "eps_diluted": eps, "shares_diluted": shares,
        "owner_earnings_per_share": (oe / shares) if oe is not None and shares else None,
        "growth": g, "growth_source": gsrc, "growth_clamped": clamped,
        "discount_rate": a["discount_rate"], "terminal_growth": a["terminal_growth"],
        "years": a["years"], "margin_of_safety": a["margin_of_safety"],
    }
    if g is None:
        out["note"] = "no growth rate could be derived from the history on file"
        for m in METHODS:
            out["methods"][m]["note"] = "no growth rate"
        return out

    why = negative_oe_reason(last["operating_cash_flow"], basis)
    # A basis that needs depreciation and cannot find it blocks three of the four
    # formulas. "Needs owner earnings" would be true and useless; the useful sentence
    # names the missing line and the dial that made it load-bearing.
    missing = None
    if last["maintenance_capex"] is None and basis != "total":
        missing = (f'needs depreciation to size maintenance capex on the "{basis}" '
                   "basis, and the filing does not report it — switch "
                   "`maintenance_capex` to \"total\" in config.json, or leave the gap")
    for name, (v, note, caveat) in (
            ("owner_earnings_dcf", _dcf(oe, shares, g, a, why, missing)),
            ("gordon", _gordon(oe, shares, g, a, why, missing)),
            ("graham", _graham(eps, g)),
            ("ten_cap", _ten_cap(pre_oe, shares, missing))):
        out["methods"][name] = {"per_share": v, "note": note, "caveat": caveat}

    vals = sorted(m["per_share"] for m in out["methods"].values()
                  if m["per_share"] is not None)
    # How many of the four actually answered. A median over one survivor is that one
    # formula wearing a median's clothes, and the row should not let it pass as more.
    out["n_methods"] = len(vals)
    if vals:
        mid = len(vals) // 2
        out["median"] = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2
        out["buy_below"] = out["median"] * (1 - a["margin_of_safety"])
        # How far apart the formulas land. Agreement is the only thing that makes any
        # single figure worth leaning on, and a 5x spread is the honest headline — more
        # informative than the median it brackets.
        if len(vals) > 1 and vals[0] > 0:
            out["spread"] = vals[-1] / vals[0]
        if price:
            out["upside"] = out["median"] / price - 1
    return out


def results(c, market=None):
    """Every holding in the market, valued four ways.

    Funds, commodities and crypto are listed with a reason rather than dropped: a blank
    where a holding used to be reads as a bug, and "an index fund has no owner earnings"
    is the honest answer to the question the tab is asking.
    """
    import analytics as A           # imported here: analytics does not depend on this
    a = assumptions()
    rows, _ov = A.results(c, market=market)
    names = A.company_names(c)
    out = []
    for r in sorted((x for x in rows if x["market_value"] > 0),
                    key=lambda x: -x["market_value"]):
        t = r["ticker"]
        sector = r.get("sector") or S.sector_of(t)
        base = {"ticker": t, "name": names.get(t), "sector": sector,
                "sector_label": r.get("sector_label") or S.label(sector),
                "quantity": r["quantity"], "market_value": r["market_value"],
                "weight": r.get("weight")}
        price = (r["market_value"] / r["quantity"]) if r.get("quantity") else None
        if sector in SKIP_SECTORS or (r.get("asset") in SKIP_ASSETS):
            v = {"ticker": t, "price": price, "median": None, "buy_below": None,
                 "upside": None, "inputs": None,
                 "spread": None, "n_methods": 0,
                 "sources": [], "source_note": None,
                 "methods": {m: {"per_share": None, "note": "not applicable",
                                 "caveat": None} for m in METHODS},
                 "note": "a fund, commodity or crypto holding has no owner earnings — "
                         "none of these four formulas applies to it",
                 "skipped": True}
        else:
            v = value(c, t, price, a)
            v["skipped"] = False
        out.append({**base, **v})
    return {"assumptions": a, "rows": out,
            "methods": [{"key": k, "label": METHOD_META[k][0],
                         "detail": METHOD_META[k][1]} for k in METHODS]}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    market = argv[0] if argv and not argv[0].startswith("-") else None
    c = D.connect()
    try:
        res = results(c, market=market)
    finally:
        c.close()
    a = res["assumptions"]
    print(f"discount {a['discount_rate']:.1%} · terminal {a['terminal_growth']:.1%} · "
          f"{a['years']}y · growth capped at {a['growth_cap']:.0%} · "
          f"margin of safety {a['margin_of_safety']:.0%}\n")
    head = f"{'TICKER':<8}{'PRICE':>10}{'DCF':>11}{'GORDON':>11}{'GRAHAM':>11}{'10-CAP':>11}"
    print(head + "  NOTE")
    print("-" * (len(head) + 6))
    for r in res["rows"]:
        if r.get("skipped"):
            continue
        def cell(m):
            v = r["methods"][m]["per_share"]
            return f"{v:>11,.2f}" if v is not None else f"{'—':>11}"
        p = f"{r['price']:>10,.2f}" if r.get("price") else f"{'—':>10}"
        note = r.get("note") or ""
        print(f"{r['ticker']:<8}{p}" + "".join(cell(m) for m in METHODS)
              + ("  " + note[:60] if note else ""))
    shown = sum(1 for r in res["rows"] if not r.get("skipped"))
    print(f"\n{shown} holding(s) considered, "
          f"{sum(1 for r in res['rows'] if r.get('skipped'))} not applicable.")
    print("Mechanical estimates from the assumptions above, not advice, not a target "
          "price.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
