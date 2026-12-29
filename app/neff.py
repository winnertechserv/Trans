"""John Neff's low-P/E screen — a mechanical filter, never a recommendation.

Neff ran Vanguard's Windsor fund from 1964 to 1995 and beat the market by about three
points a year doing one unglamorous thing: buying sound companies nobody wanted, and
refusing to pay up for them. "John Neff on Investing" sets out what he looked for, and
most of it collapses into a single ratio he called the **total return ratio** —
earnings growth plus dividend yield, divided by the P/E you pay for them. He wanted
about twice what the market was offering on that measure.

The screen is six steps, and the order matters because each one feeds the next:

    1  P/E             price / trailing EPS
    2  relative P/E    the stock's P/E as a percentage of the market's
    3  dividend yield  dividend per share / price
    4  EPS growth      what earnings are expected to do
    5  total return    (growth% + yield%) / P/E
    6  TRR vs market   that ratio against the market's own

Two things about this are worth saying plainly.

**It is arithmetic, not judgement.** Neff's own list includes "no cyclical exposure
without a compensating P/E" and "solid companies in growing fields", and no formula
tests either. A stock that clears every row below can still be a cigar butt. What the
screen does is the part that *is* mechanical, so the judgement has somewhere to start.

**Step 4 is a forecast, and a forecast is not a fact.** Neff meant expected growth.
Where you have given this screen an estimate it uses it and says so; where you have
not, it falls back to what earnings have actually done, which is a different claim
wearing the same number. Every row says which it used, because the difference between
"this company is expected to grow 8%" and "this company grew 8%" is the whole of the
investment case.

Nothing in this module knows which market you are in or which index you measure
against. The benchmark — the market P/E, yield and growth that steps 2, 4 and 6 need —
is yours to supply, per market, either on the screen itself or under `neff` in
config.json. There is no sensible default: the right comparison for a portfolio of
Indian mid-caps is not the one for US large-caps, and a shipped number would be stale
within a month and wrong for most people on the day it was written.
"""
# SPDX-License-Identifier: Apache-2.0
import os, sys, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db as D
import config as CFG
import sectors as S
import valuation as V

SCREEN = "neff"

# The dials. Neff's own numbers where he gave one, and config.json's `neff` block
# layered over the top — these are a starting point, not a law. `max_growth` is the
# one that is not a pass/fail test: see CAVEAT_FAST below.
DEFAULTS = {
    "pe_floor": 5.0,          # below this a low P/E is usually distress, not a bargain
    "rel_pe_low": 0.40,       # Neff's band: 40-60% of the market's P/E
    "rel_pe_high": 0.60,
    "min_growth": 0.07,       # "fundamental growth above 7%"
    "max_growth": 0.20,       # above this he grew suspicious; a caveat, not a failure
    "trr_multiple": 2.0,      # he aimed at twice the market's total return ratio
    "min_roe": 0.15,          # not Neff's; a quality gate. null drops the rule entirely
    "growth_cap": 0.25,       # bounds a growth rate this screen derived for itself
}

# Fields a user may type in, and whether each is a rate (stored as a fraction, shown as
# a percentage). Anything not in here is refused rather than quietly stored, so a typo
# in an API call cannot create a field the screen will never read again.
FIELDS = {
    "price": False, "eps": False, "dividend": False,
    "eps_fy1": False, "eps_fy2": False, "growth": True, "roe": True,
}
# The market-level row, stored against ticker ''.
BENCHMARK_FIELDS = {"pe": False, "yield": True, "growth": True}
# Stored as text rather than a number: what the benchmark is and when it was measured.
# Both matter more than they look. "20.65" is not a fact about the world until you say
# which index it is and as of when, and a screen that cannot tell you is one whose
# relative tests you cannot check.
TEXT_FIELDS = {"label", "asof", "proxy", "scope"}

# What a benchmark is measured over. Neff's own relative P/E was against the whole
# market, and that stays the default because it is his method: he bought out-of-favour
# *sectors*, and a sector-relative screen would price that away — the cheap bank in the
# cheap sector comes out fairly valued against other banks, which is exactly the stock
# he wanted. But a market-relative screen marks every utility a buy and no software
# company ever, because those industries structurally trade at 12x and 30x. Both
# questions are worth asking, so both are available and every row says which it was
# judged against.
SCOPES = ("market", "sector")
DEFAULT_SCOPE = "market"

CAVEAT_FAST = ("growth above {cap:.0%} — Neff distrusted growth this fast. It rarely "
               "persists for long, and the market usually charges for it, which is the "
               "opposite of what this screen is looking for")
CAVEAT_CLAMPED = (
    "the rate in the filings was {raw:.0%}; it is shown and used at the {cap:.0%} cap. "
    "A compound rate off a cyclical trough extrapolates to nonsense — one chip maker's EPS went "
    "0.70 to 7.59 to 74.33 — and an uncapped figure would carry straight into the total "
    "return ratio and put the stock at the top of the screen. Type an estimate to "
    "replace it")
NO_DIVIDEND = ("no dividend recorded by the source that covers this company, so the "
               "yield is taken as zero rather than unknown")

# Neff could not test these, and neither can this. They are here because leaving them
# out would imply the six rows below are the whole method, and they are not.
UNTESTABLE = (
    "No cyclical exposure without a compensating P/E — whether a business is cyclical, "
    "and whether its P/E already pays you for that, is a judgement about the company.",
    "Solid companies in growing fields, with a fundamental case you can state. Neff "
    "read the filings; a ratio cannot.",
)


def cohort_key(sector=None):
    """'' for the whole market, '@SECTOR' for one sector.

    Sector rows share the `screen_inputs` table with the per-ticker overrides, and the
    '@' keeps the two apart: no exchange lists a symbol starting with one, so a cohort
    key can never collide with a stock somebody adds to the screen.
    """
    sec = (sector or "").strip().upper()
    return ("@" + sec) if sec else ""


def cohort_sector(key):
    """The sector a cohort key names, or None for the market row."""
    return key[1:].lower() if key.startswith("@") else None


def scope(c=None, market=None):
    """Whether benchmarks are per market or per sector."""
    v = None
    if c is not None and market:
        v = stored(c, market).get("", {}).get("scope")
    if v is None:
        v = (CFG.load().get(SCREEN) or {}).get("scope") \
            if isinstance(CFG.load().get(SCREEN), dict) else None
    v = str(v or "").strip().lower()
    return v if v in SCOPES else DEFAULT_SCOPE


def thresholds(cfg=None):
    """The dials, with config.json's `neff` block over the defaults.

    A malformed dial falls back to its default rather than taking the screen down, and
    `min_roe` is allowed to be null — that is how you turn the ROE rule off, and it is
    different from it being absent, which means "use the default".
    """
    cfg = (CFG.load().get(SCREEN) or {}) if cfg is None else cfg
    cfg = cfg if isinstance(cfg, dict) else {}
    th = dict(DEFAULTS)
    for k in DEFAULTS:
        if k not in cfg:
            continue
        v = cfg[k]
        if v is None and k == "min_roe":
            th[k] = None                     # explicitly off
            continue
        try:
            th[k] = float(v)
        except (TypeError, ValueError):
            continue
    return th


# ---------------------------------------------------------------- stored inputs

def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


def save(c, market, ticker, fields):
    """Write the figures a user typed. Returns the field names actually stored.

    An empty string or None clears a field rather than storing a blank, so there is one
    way to undo a typed override and it is the obvious one: clear the box.
    """
    ticker = (ticker or "").strip().upper()
    is_cohort = (not ticker) or ticker.startswith("@")
    allowed = dict(BENCHMARK_FIELDS) if is_cohort else dict(FIELDS)
    if is_cohort:
        allowed.update({f: None for f in TEXT_FIELDS})
        if ticker:
            allowed.pop("scope", None)   # one scope for the market, not one per sector
    wrote = []
    for k, v in (fields or {}).items():
        k = str(k).strip().lower()
        if k not in allowed:
            continue
        if k == "scope" and str(v or "").strip().lower() not in SCOPES:
            continue
        if k in TEXT_FIELDS and v is not None and str(v).strip():
            c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,text_value,"
                      "updated_at) VALUES(?,?,?,?,?,?)"
                      " ON CONFLICT(screen,market,ticker,field) DO UPDATE SET"
                      " text_value=excluded.text_value, updated_at=excluded.updated_at",
                      (SCREEN, market, ticker, k, str(v).strip()[:80], _now()))
            wrote.append(k)
            continue
        if v is None or (isinstance(v, str) and not v.strip()):
            c.execute("DELETE FROM screen_inputs WHERE screen=? AND market=? AND"
                      " ticker=? AND field=?", (SCREEN, market, ticker, k))
            wrote.append(k)
            continue
        try:
            val = float(v)
        except (TypeError, ValueError):
            continue
        c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,value,updated_at)"
                  " VALUES(?,?,?,?,?,?) ON CONFLICT(screen,market,ticker,field)"
                  " DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                  (SCREEN, market, ticker, k, val, _now()))
        wrote.append(k)
    c.commit()
    return wrote


def remove(c, market, ticker):
    """Forget everything stored for one ticker in one market."""
    ticker = (ticker or "").strip().upper()
    n = c.execute("DELETE FROM screen_inputs WHERE screen=? AND market=? AND ticker=?",
                  (SCREEN, market, ticker)).rowcount
    c.commit()
    return n


def stored(c, market):
    """{TICKER: {field: value}} for this market. The market row is under ''."""
    out = {}
    for r in c.execute("SELECT ticker,field,value,text_value FROM screen_inputs"
                       " WHERE screen=? AND market=?", (SCREEN, market)):
        v = r["value"] if r["value"] is not None else r["text_value"]
        out.setdefault(r["ticker"], {})[r["field"]] = v
    return out


def _cfg_benchmark(market, key):
    """The config.json block for one cohort, or {}."""
    cfg = CFG.load().get(SCREEN)
    cfg = cfg if isinstance(cfg, dict) else {}
    marks = cfg.get("benchmarks")
    base = marks.get(market) if isinstance(marks, dict) else None
    base = base if isinstance(base, dict) else {}
    sec = cohort_sector(key)
    if sec is None:
        return base
    secs = base.get("sectors")
    sub = secs.get(sec) if isinstance(secs, dict) else None
    return sub if isinstance(sub, dict) else {}


def benchmark(c, market, key=""):
    """What one cohort offers: P/E, yield, growth — and where each came from.

    `key` is '' for the whole market or '@SECTOR' for one sector. Saved on the screen
    wins over config.json: the screen is where you will be when the index moves, and a
    figure you can only change by editing a file and restarting is a figure that
    silently goes stale.

    Always returns a dict. `ready` is False when any of the three is missing, and the
    three rules that need it then say so rather than guessing at one.
    """
    base = _cfg_benchmark(market, key)
    out = {"key": key, "sector": cohort_sector(key),
           "label": base.get("label"), "asof": base.get("asof"),
           "proxy": base.get("proxy"),
           "pe": None, "yield": None, "growth": None,
           "source": None, "total_return_ratio": None, "ready": False}
    from_cfg = False
    for f in BENCHMARK_FIELDS:
        try:
            v = base.get(f)
            if v is not None:
                out[f] = float(v)
                from_cfg = True
        except (TypeError, ValueError):
            pass
    saved = stored(c, market).get(key, {})
    from_db = False
    for f in BENCHMARK_FIELDS:
        if saved.get(f) is not None:
            out[f] = saved[f]
            from_db = True
    for f in TEXT_FIELDS:
        if f != "scope" and saved.get(f) is not None:
            out[f] = saved[f]
    out["source"] = ("saved on this screen" if from_db else
                     "config.json" if from_cfg else None)
    # Readiness in three parts, because the three relative rules do not need the same
    # things. Relative P/E needs only a multiple; the yield test needs only a yield;
    # the total return ratio needs all three. Gating all of them on the full set made
    # a benchmark fetched from an ETF — which gives a real P/E and a real yield, and no
    # growth rate, because nobody publishes one for an index — useless for the two
    # rules it could perfectly well answer.
    out["ready"] = out["pe"] is not None and out["pe"] > 0
    out["yield_ready"] = out["yield"] is not None
    out["trr_ready"] = out["ready"] and out["yield_ready"] and out["growth"] is not None
    out["complete"] = out["trr_ready"]
    if out["trr_ready"]:
        out["total_return_ratio"] = ((out["growth"] + out["yield"]) * 100.0) / out["pe"]
    return out


def benchmarks(c, market, sectors=()):
    """{cohort key: benchmark} — the market's own, plus every sector asked for or set.

    Sectors with holdings are included even when nothing is set for them, so the screen
    can show an empty row to fill rather than hiding the gap.
    """
    keys = [""] + [cohort_key(s) for s in dict.fromkeys(sectors) if s]
    for k in stored(c, market):
        if k.startswith("@") and k not in keys:
            keys.append(k)
    return {k: benchmark(c, market, k) for k in dict.fromkeys(keys)}


def _peer_group(sector):
    """The sector a holding can be benchmarked against, or None.

    "unknown" is not a peer group. A cohort of everything nobody has classified has no
    shared multiple to speak of, so those holdings fall back to the market rather than
    being measured against each other.
    """
    s = (sector or "").strip().lower()
    return s if s and s != "unknown" else None


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2.0


def derive_from(rows, sector=None):
    """A benchmark taken from the holdings themselves: the median of the cohort.

    Honest only if labelled, and the UI labels it. This is not the market — it is the
    middle of what you already own, so screening your holdings against it tells you
    which of them are cheap relative to each other, and roughly half of them pass by
    construction. It earns its place as the answer for growth, which no public source
    publishes for an index, and as a starting point in a market where you have no
    proxy ETF to point at.

    Only the absolute figures are used, so this never depends on a benchmark existing.
    """
    use = [r for r in rows
           if sector is None or r.get("peer_group") == sector]
    pe = _median([r["pe"] for r in use])
    y = _median([r["dividend_yield"] for r in use])
    g = _median([r["eps_growth"] for r in use])
    return {"pe": pe, "yield": y, "growth": g,
            "n": sum(1 for r in use if r["pe"] is not None),
            "n_cohort": len(use)}


def on_file(c, symbol):
    """{pe, yield, asof} for a proxy already in `fundamentals`, or None.

    The cheapest route by far, and it costs no network: an index ETF you hold, or one a
    sync has already fetched, carries exactly the two figures a benchmark needs. It can
    be months old, so it comes back with the date it was measured and the screen shows
    it.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return None
    out, asof = {}, None
    for metric, field in (("pe", "pe"), ("dividend_yield", "yield")):
        r = c.execute("SELECT value, asof FROM fundamentals WHERE ticker=? AND metric=?"
                      " AND value IS NOT NULL ORDER BY asof DESC LIMIT 1",
                      (sym, metric)).fetchone()
        if r:
            out[field] = r["value"]
            asof = max(asof or r["asof"], r["asof"])
    if not out:
        return None
    out.setdefault("pe", None)
    out.setdefault("yield", None)
    out["asof"] = asof
    return out


# ---------------------------------------------------------------- the arithmetic

def growth_from_estimates(fy1, fy2):
    """(fy2 - fy1) / fy1 — the forward rate the screen most wants, or None.

    Undefined from a loss: a company going from -2 to +1 has no growth rate, it has a
    turnaround, and the percentage you get by dividing is meaningless with a sign.
    """
    if fy1 is None or fy2 is None or fy1 <= 0:
        return None
    return fy2 / fy1 - 1.0


def steps(price, eps, dividend, growth, bm=None):
    """The six numbered steps. Any step that cannot be taken is None, never a guess.

    `growth` and the benchmark's rates are fractions (0.08, not 8). The total return
    ratio is the one place that changes: Neff's ratio divides percentage *points* by a
    P/E multiple, so (8.0 + 2.6) / 24.8 = 0.43. Keeping the inputs as fractions and
    converting here means the stored figures all mean the same thing, and only the
    formula that needs points knows about them.
    """
    out = {"pe": None, "relative_pe": None, "dividend_yield": None,
           "eps_growth": growth, "total_return_ratio": None,
           "trr_vs_market": None, "market_total_return_ratio": None}
    if price and eps and eps > 0:
        out["pe"] = price / eps
    if price and price > 0 and dividend is not None:
        out["dividend_yield"] = dividend / price
    if bm and bm.get("ready"):
        if out["pe"]:
            out["relative_pe"] = out["pe"] / bm["pe"]
    if bm and bm.get("trr_ready"):
        out["market_total_return_ratio"] = bm["total_return_ratio"]
    if out["pe"] and out["pe"] > 0 and growth is not None \
            and out["dividend_yield"] is not None:
        out["total_return_ratio"] = ((growth + out["dividend_yield"]) * 100.0) / out["pe"]
    if out["total_return_ratio"] is not None and out["market_total_return_ratio"]:
        out["trr_vs_market"] = (out["total_return_ratio"]
                                / out["market_total_return_ratio"])
    return out


# --- the rules ----------------------------------------------------------------------
# Data, not a chain of ifs, for the same reason the broker quirks are data: the screen
# prints them, the detail panel prints them, and the tests assert on them. One copy.
#
# `core` marks the two that are Neff's method rather than hygiene around it. He bought
# plenty of companies that failed a secondary test; a stock that fails the relative P/E
# or the total return ratio is not a Neff stock at all, whatever else it clears.

def _need_pe_floor(th, bm):
    return f"above {th['pe_floor']:g}"


def _need_rel_pe(th, bm):
    band = f"{th['rel_pe_low']:.0%} to {th['rel_pe_high']:.0%} of market"
    if bm and bm.get("ready"):
        return (f"{band} — a P/E of {bm['pe'] * th['rel_pe_low']:.1f} to "
                f"{bm['pe'] * th['rel_pe_high']:.1f}")
    return band


def _need_growth(th, bm):
    return f"above {th['min_growth']:.0%}"


def _need_yield(th, bm):
    if bm and bm.get("yield_ready"):
        return f"above the market's {bm['yield']:.2%}"
    return "above the market's"


def _need_trr(th, bm):
    if bm and bm.get("trr_ready"):
        return (f"{th['trr_multiple']:g}x the market's {bm['total_return_ratio']:.2f}"
                f" — at least {th['trr_multiple'] * bm['total_return_ratio']:.2f}")
    return f"{th['trr_multiple']:g}x the market's"


def _need_roe(th, bm):
    return f"above {th['min_roe']:.0%}" if th.get("min_roe") is not None else None


NO_BENCHMARK = "needs the market's own figures — set the benchmark above"
# What each benchmark-dependent rule is actually waiting for. One message for all three
# was wrong the moment a benchmark could be half-set: "set the benchmark" is unhelpful
# advice to someone who just did, and whose P/E arrived but whose growth rate cannot.
NEEDS_BM = {
    "rel_pe": ("ready", "needs the benchmark's P/E — set one above"),
    "yield": ("yield_ready", "needs the benchmark's dividend yield — set one above"),
    "trr": ("trr_ready", "needs the benchmark's P/E, yield and growth rate together. "
                         "Growth is the one no public source publishes for an index, "
                         "so it has to be yours"),
}

RULES = (
    {"key": "pe_floor", "label": "P/E above the floor", "core": False,
     "need": _need_pe_floor, "reads": "pe",
     "why": "Beneath a certain multiple a low P/E has stopped being a bargain and "
            "started being a verdict. Neff wanted cheap, not broken."},
    {"key": "rel_pe", "label": "P/E at a fraction of the market's", "core": True,
     "need": _need_rel_pe, "reads": "relative_pe",
     "why": "The heart of it. Neff bought at 40-60% of the market multiple, which is "
            "where expectations are low enough that ordinary results surprise people."},
    {"key": "growth", "label": "Earnings growth above the floor", "core": False,
     "need": _need_growth, "reads": "eps_growth",
     "why": "Cheap and shrinking is a value trap. The growth is what makes a low "
            "multiple an opportunity rather than a correct price."},
    {"key": "yield", "label": "Yield above the market's", "core": False,
     "need": _need_yield, "reads": "dividend_yield",
     "why": "Neff called it free return: you are paid to wait while the market comes "
            "round, and the dividend costs nothing in the total return ratio."},
    {"key": "trr", "label": "Total return ratio at a multiple of the market's",
     "core": True, "need": _need_trr, "reads": "trr_vs_market",
     "why": "His single measure, and the one he aimed to double the market on. Growth "
            "and yield are what you get; the P/E is what you pay for them."},
    {"key": "roe", "label": "Return on equity above the floor", "core": False,
     "need": _need_roe, "reads": "roe",
     "why": "Not Neff's, and off if you set `min_roe` to null. It is here because a "
            "screen built entirely on price will happily hand you a bad business at a "
            "fair discount."},
)


def judge(m, th, bm, roe=None):
    """Run every rule over one stock's measurements.

    Three outcomes, not two. `pass` is True, False or None, and None is not a soft
    fail: it means the rule could not be judged, because the figure it reads is
    missing or because there is no benchmark to judge it against. Counting an unjudged
    rule as a failure would quietly mark every stock with no dividend data as a Neff
    reject, which is a different claim from the one the data supports.
    """
    out = []
    for r in RULES:
        need = r["need"](th, bm)
        if need is None:
            continue                              # rule switched off in config
        v = roe if r["key"] == "roe" else m.get(r["reads"])
        res = {"key": r["key"], "label": r["label"], "core": r["core"],
               "need": need, "actual": v, "pass": None, "why": r["why"],
               "unjudged": None}
        gate = NEEDS_BM.get(r["key"])
        if gate and not (bm and bm.get(gate[0])):
            res["unjudged"] = gate[1]
        elif v is None:
            res["unjudged"] = "no figure on file"
        elif r["key"] == "pe_floor":
            res["pass"] = v > th["pe_floor"]
        elif r["key"] == "rel_pe":
            res["pass"] = th["rel_pe_low"] <= v <= th["rel_pe_high"]
        elif r["key"] == "growth":
            res["pass"] = v > th["min_growth"]
        elif r["key"] == "yield":
            res["pass"] = v > bm["yield"]
        elif r["key"] == "trr":
            res["pass"] = v >= th["trr_multiple"]
        elif r["key"] == "roe":
            res["pass"] = v > th["min_roe"]
        out.append(res)
    return out


def verdict(rules):
    """How the rules came out, in the terms the screen reports them.

    `judged` is the denominator on purpose: "4 of 6" when two rules could not be run is
    a worse number than "4 of 4, two unjudged", and the second is what happened.
    """
    judged = [r for r in rules if r["pass"] is not None]
    failed = [r["key"] for r in judged if not r["pass"]]
    core = [r for r in rules if r["core"]]
    core_judged = [r for r in core if r["pass"] is not None]
    return {
        "passed": sum(1 for r in judged if r["pass"]),
        "judged": len(judged),
        "rules": len(rules),
        "failed": failed,
        "unjudged": [r["key"] for r in rules if r["pass"] is None],
        "core_failed": [r["key"] for r in judged if not r["pass"] and r["core"]],
        "core_unjudged": [r["key"] for r in core if r["pass"] is None],
        # A clean sweep means the two tests that are Neff's method both ran and both
        # passed. Without that it is not a Neff pass, however many of the secondary
        # rules cleared — and a stock that passed two hygiene checks while the whole
        # relative half of the screen went unjudged would otherwise be reported as one.
        "clean": bool(judged) and not failed and len(core_judged) == len(core),
    }


# ---------------------------------------------------------------- reading the data

def _metric(c, ticker, metric):
    r = c.execute("SELECT value FROM fundamentals WHERE ticker=? AND metric=?"
                  " AND value IS NOT NULL ORDER BY asof DESC LIMIT 1",
                  (ticker.upper(), metric)).fetchone()
    return r["value"] if r else None


def _covered(c, ticker):
    """Does the quote-metric source have this company at all?

    Used to tell "pays no dividend" from "we know nothing about it". Market cap and P/E
    arrive together with the dividend yield from the same pull, so either of them
    present and the yield absent is a real answer.
    """
    r = c.execute("SELECT 1 FROM fundamentals WHERE ticker=? AND metric IN"
                  " ('market_cap','pe') AND value IS NOT NULL LIMIT 1",
                  (ticker.upper(),)).fetchone()
    return r is not None


def _eps_series(c, ticker):
    return [r["value"] for r in
            c.execute("SELECT value FROM fundamentals WHERE ticker=? AND"
                      " metric='eps_diluted' AND value IS NOT NULL ORDER BY asof",
                      (ticker.upper(),))]


def resolve(c, ticker, price=None, typed=None, th=None):
    """Every input one stock needs, each with where it came from.

    Typed figures always win. That is the rule the whole screen rests on: you can ask
    "what if it fell to 300" or "what if next year's EPS is 19" and get an answer, and
    the row tells you which of its numbers are yours.
    """
    t = (ticker or "").upper()
    typed = typed or {}
    src, out = {}, {}

    def take(field, fallback, label):
        if typed.get(field) is not None:
            out[field], src[field] = typed[field], "yours"
            return
        out[field], src[field] = fallback, (label if fallback is not None else None)

    take("price", price, "last mark")
    eps = _metric(c, t, "eps_diluted")
    eps_src = "diluted EPS, latest filing on file"
    if eps is None:
        # A stored P/E plus a price implies the EPS behind it. Weaker than the filing
        # and said so, but it is the difference between a row and a blank for every
        # holding whose statements have not been pulled.
        pe = _metric(c, t, "pe")
        if pe and out["price"] and pe > 0:
            eps, eps_src = out["price"] / pe, "implied by the stored P/E"
    take("eps", eps, eps_src)

    div, div_src = None, "from the stored dividend yield"
    dy = _metric(c, t, "dividend_yield")
    if dy is not None and out["price"]:
        div = dy * out["price"]
    elif dy is None and _covered(c, t):
        # A missing yield is not the same as an unknown one. The source that supplies
        # these quote metrics omits the field for a company that pays nothing rather
        # than writing a zero, so for a company it otherwise covers in full, absence is
        # the answer. Without this every non-payer sits unjudged on the one rule it
        # plainly fails, and has no total return ratio at all.
        div, div_src = 0.0, NO_DIVIDEND
    take("dividend", div, div_src)

    out["roe"] = typed.get("roe")
    src["roe"] = "yours" if out["roe"] is not None else None
    if out["roe"] is None:
        out["roe"] = _metric(c, t, "roe")
        src["roe"] = "latest on file" if out["roe"] is not None else None

    g, gs, forward, raw = _growth(c, t, typed, th)
    out["eps_fy1"], out["eps_fy2"] = typed.get("eps_fy1"), typed.get("eps_fy2")
    out["growth"], src["growth"] = g, gs
    out["growth_is_forward"] = forward
    out["growth_uncapped"] = raw
    return out, src


def _growth(c, t, typed, th=None):
    """(rate, where it came from, is it a forecast, the rate before any cap).

    Order of preference, strongest first. The third value is the one that matters most:
    Neff's rule is about expected growth, and a compound rate off past filings is a
    stand-in for it, not the thing itself.

    A rate this screen derived for itself is capped; a rate you typed never is. The
    asymmetry is deliberate — the cap exists because a three-year CAGR off a trough
    extrapolates to nonsense and that nonsense would land in the total return ratio,
    not because anyone needs protecting from their own forecast.
    """
    g = growth_from_estimates(typed.get("eps_fy1"), typed.get("eps_fy2"))
    if g is not None:
        return g, "your EPS estimates", True, g
    if typed.get("growth") is not None:
        return typed["growth"], "yours", True, typed["growth"]
    src = None
    series = _eps_series(c, t)
    g = V.cagr(series)
    if g is not None:
        src = f"diluted-EPS CAGR over {len(series)} years on file"
    else:
        g = _metric(c, t, "revenue_growth")
        src = "reported revenue growth — not earnings" if g is not None else None
    if g is None:
        return None, None, False, None
    cap = (th or thresholds()).get("growth_cap")
    if cap is not None and abs(g) > abs(cap):
        return (cap if g > 0 else -cap), src + ", capped", False, g
    return g, src, False, g


def screen_one(c, ticker, price=None, typed=None, th=None, bm=None, market=None):
    """One stock, measured and judged. Pure of the portfolio: pass what you have."""
    th = th or thresholds()
    bm = bm if bm is not None else (benchmark(c, market) if market else None)
    ins, src = resolve(c, ticker, price, typed, th)
    m = steps(ins["price"], ins["eps"], ins["dividend"], ins["growth"], bm)
    rules = judge(m, th, bm, ins["roe"])
    caveats = []
    raw = ins.get("growth_uncapped")
    if ins["growth"] is not None and raw is not None and raw != ins["growth"]:
        caveats.append(CAVEAT_CLAMPED.format(raw=raw, cap=th["growth_cap"]))
    elif ins["growth"] is not None and th.get("max_growth") is not None \
            and ins["growth"] > th["max_growth"]:
        caveats.append(CAVEAT_FAST.format(cap=th["max_growth"]))
    if ins["growth"] is not None and not ins["growth_is_forward"]:
        caveats.append("growth here is what earnings have done, not what they are "
                       "expected to do — Neff's rule is about the forecast. Type an "
                       "estimate to screen it the way he meant it")
    if ins["eps"] is not None and ins["eps"] <= 0:
        caveats.append("earnings are negative, so there is no P/E and nothing below "
                       "step 1 can be computed")
    return {"ticker": (ticker or "").upper(), "inputs": ins, "sources": src,
            **m, "roe": ins["roe"], "rules": rules, "verdict": verdict(rules),
            "caveats": caveats}


def results(c, market=None):
    """The whole screen for one market: every holding, plus every stock you added.

    Funds, commodities and crypto are listed apart with a reason rather than dropped.
    An index fund has a P/E and a yield and no earnings growth of its own that means
    anything here, and running Neff over it would produce a number that looks like an
    answer.
    """
    import analytics as A
    import markets as MK
    mk = MK.get(market)["key"]
    th = thresholds()
    sc = scope(c, mk)
    rows_in, _ov = A.results(c, market=mk)
    names = A.company_names(c)
    typed_all = stored(c, mk)
    held, plan, na, seen_sectors = set(), [], [], []
    for r in sorted((x for x in rows_in if x["market_value"] > 0),
                    key=lambda x: -x["market_value"]):
        t = r["ticker"]
        held.add(t)
        sector = r.get("sector") or S.sector_of(t)
        base = {"name": names.get(t), "sector": sector, "held": True,
                "sector_label": r.get("sector_label") or S.label(sector),
                "quantity": r["quantity"], "market_value": r["market_value"],
                "weight": r.get("weight")}
        if sector in V.SKIP_SECTORS or (r.get("asset") in V.SKIP_ASSETS):
            na.append({"ticker": t, **base})
            continue
        peer = _peer_group(sector)
        if peer and peer not in seen_sectors:
            seen_sectors.append(peer)
        price = (r["market_value"] / r["quantity"]) if r.get("quantity") else None
        plan.append((t, price, typed_all.get(t), {**base, "peer_group": peer}))
    import watch as W
    for t in W.tickers(c, mk):          # one watchlist, shared with the other screens
        if t in held:
            continue
        typed = typed_all.get(t)
        sector = S.sector_of(t)
        peer = _peer_group(sector)
        if peer and peer not in seen_sectors:
            seen_sectors.append(peer)
        plan.append((t, W.last_price(c, t)[0], typed, {
            "name": names.get(t), "sector": sector, "peer_group": peer,
            "held": False,
            "sector_label": S.label(sector) if sector else None,
            "quantity": None, "market_value": None, "weight": None}))

    bms = benchmarks(c, mk, seen_sectors)
    market_bm = bms[""]

    def pick(sector):
        """(benchmark, which cohort, did it fall back) for one row."""
        if sc == "sector" and sector:
            k = cohort_key(sector)
            rec = bms.get(k)
            if rec and rec["ready"]:
                return rec, k, False
            return market_bm, "", True
        return market_bm, "", False

    out = []
    for t, price, typed, base in plan:
        bm, key, fell_back = pick(base.get("peer_group"))
        row = screen_one(c, t, price, typed, th, bm)
        row["benchmark_key"] = key
        row["benchmark_label"] = bm.get("label")
        row["benchmark_fallback"] = fell_back
        out.append({**base, **row})
    return {"market": mk, "scope": sc, "scopes": list(SCOPES),
            "benchmark": market_bm, "benchmarks": bms,
            "sectors": [{"key": k, "label": S.label(k),
                         "cohort": cohort_key(k),
                         "n": sum(1 for r in out if r.get("peer_group") == k)}
                        for k in sorted(seen_sectors, key=S.label)],
            "thresholds": th,
            "rules": [{"key": r["key"], "label": r["label"], "core": r["core"],
                       "need": r["need"](th, market_bm), "why": r["why"]}
                      for r in RULES if r["need"](th, market_bm) is not None],
            "untestable": list(UNTESTABLE),
            "fields": FIELDS, "benchmark_fields": BENCHMARK_FIELDS,
            "text_fields": sorted(f for f in TEXT_FIELDS if f != "scope"),
            "rows": out, "not_applicable": na}


# What a proposed benchmark can be built from, strongest first. Named here because the
# screen shows which one answered, and "where did 22.6 come from" is the first question
# anyone sensible asks of a benchmark.
PROPOSE_SOURCES = {
    "yahoo": "fetched from Yahoo just now",
    "file": "already on file for that symbol, from an earlier fetch",
    "derived": "the median of the holdings in this cohort — not the market",
}


def propose(c, market, key="", symbol=None, live=True, rows=None):
    """Figures for a cohort's benchmark, from whatever source can supply them.

    Proposes; never saves. P/E and yield come from a proxy instrument — an ETF that
    tracks the index, because Yahoo gives an index itself price and nothing else.
    Growth comes from neither: no public source publishes a forward earnings growth
    rate for an index, so it falls back to the median of the cohort's own holdings and
    says so. Each figure carries where it came from, and anything with no source comes
    back as None rather than as a plausible number.
    """
    import markets as MK
    mk = MK.get(market)["key"]
    rec = benchmark(c, mk, key)
    sym = (symbol or rec.get("proxy") or "").strip().upper()
    out = {"key": key, "sector": cohort_sector(key), "proxy": sym or None,
           "pe": None, "yield": None, "growth": None, "asof": None,
           "sources": {}, "problems": {}, "name": None}
    if sym:
        f = on_file(c, sym)
        if f:
            for field in ("pe", "yield"):
                if f.get(field) is not None:
                    out[field] = f[field]
                    out["sources"][field] = "file"
            out["asof"] = f.get("asof")
        if live:
            import yahoo_valuations as Y
            got, problems = Y.quote_metrics([sym])
            hit = got.get(sym)
            if hit:
                out["name"] = hit.get("name")
                for field in ("pe", "yield"):
                    if hit.get(field) is not None:
                        out[field] = hit[field]
                        out["sources"][field] = "yahoo"
                        out["asof"] = dt.date.today().isoformat()
            out["problems"] = problems
    if rows is None:
        rows = results(c, mk)["rows"]
    d = derive_from(rows, cohort_sector(key))
    out["derived"] = d
    for field in ("pe", "yield", "growth"):
        if out.get(field) is None and d.get(field) is not None:
            out[field] = d[field]
            out["sources"][field] = "derived"
    out["source_labels"] = {f: PROPOSE_SOURCES.get(sname, sname)
                            for f, sname in out["sources"].items()}
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    market = argv[0] if argv and not argv[0].startswith("-") else None
    c = D.connect()
    try:
        res = results(c, market=market)
    finally:
        c.close()
    bm = res["benchmark"]
    if bm["trr_ready"]:
        print(f"benchmark {bm.get('label') or res['market']}: P/E {bm['pe']:.2f} · "
              f"yield {bm['yield']:.2%} · growth {bm['growth']:.2%} · "
              f"TRR {bm['total_return_ratio']:.2f}  ({bm['source']})\n")
    else:
        print("no benchmark set for this market — steps 2, 5 and 6 need one.\n"
              '  set "neff": {"benchmarks": {"%s": {"pe": .., "yield": .., '
              '"growth": ..}}} in config.json,\n'
              "  or type it into the Neff screen in the dashboard.\n" % res["market"])
    head = (f"{'TICKER':<12}{'PRICE':>10}{'EPS':>9}{'P/E':>8}{'REL':>8}"
            f"{'YIELD':>8}{'GROWTH':>8}{'TRR':>7}{'VS MKT':>8}{'PASS':>7}")
    print(head + "\n" + "-" * len(head))
    def n(v, f, w):
        return f"{v:{f}}".rjust(w) if v is not None else "—".rjust(w)
    for r in sorted(res["rows"], key=lambda x: -(x["verdict"]["passed"])):
        v = r["verdict"]
        print(f"{r['ticker']:<12}" + n(r['inputs']['price'], ',.2f', 10)
              + n(r['inputs']['eps'], ',.2f', 9) + n(r['pe'], '.1f', 8)
              + n(r['relative_pe'], '.0%', 8) + n(r['dividend_yield'], '.2%', 8)
              + n(r['eps_growth'], '.1%', 8) + n(r['total_return_ratio'], '.2f', 7)
              + n(r['trr_vs_market'], '.2f', 8)
              + f"{v['passed']}/{v['judged']}".rjust(7))
    print(f"\n{len(res['rows'])} screened, {len(res['not_applicable'])} not applicable.")
    print("A mechanical screen over the figures on file. Not advice, not a "
          "recommendation, and no better than the estimates behind step 4.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
