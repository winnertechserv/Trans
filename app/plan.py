# SPDX-License-Identifier: Apache-2.0
"""The Plan tab: the user's own target mix, what they really own, and where new money
would go to close the gap.

Three pieces, all arithmetic on figures the user supplies or the app already holds:

  * **Targets and drift.** The user types a target percentage per holding (or per
    ticker they do not own yet). Everything without a target is pooled into one
    "everything else" row whose target is whatever the named targets leave over, so a
    plan that names only the core still adds up.
  * **Look-through.** A fund is a basket; owning BIGFUND and CLOUDCO means owning more
    CLOUDCO than its own line says. Each fund's largest holdings come from Yahoo (yfinance in
    tools/.venv, as a subprocess, like every other third-party call here) and are cached
    for a week. Yahoo publishes only the top ten, so look-through exposure is a floor:
    the rest of each fund is spread over holdings nobody listed, and the page says how
    much of each fund the list covers.
  * **Contribution split.** For an amount of new money, buy only what is under target,
    in proportion to how far under it is; any money left once every named target is met
    is shared in proportion to the targets. Nothing is ever sold: that is a tax decision
    and the user's, not a rebalancing default.

None of this is advice. The targets are the user's; the app only measures against them.
"""
import datetime as dt, json, os, re, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analytics as A, history as H, markets as M, yahoo_valuations as YV

SCREEN = "plan"
MAX_AGE_DAYS = 7
TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-&]{0,24}$")

KIND_LABEL = {"fund": "ETFs & funds", "stock": "Individual stocks",
              "crypto": "Crypto", "other": "Bonds & other"}

_WORKER = r'''
import json, sys, warnings
warnings.filterwarnings("ignore")
import yfinance as yf
out = {}
for sym in sys.argv[1:]:
    rec = {"legal_type": None, "category": None, "family": None,
           "expense_ratio": None, "holdings": [], "problem": None}
    try:
        fd = yf.Ticker(sym).funds_data
        ov = fd.fund_overview or {}
        rec["legal_type"] = ov.get("legalType")
        rec["category"] = ov.get("categoryName")
        rec["family"] = ov.get("family")
        try:
            ops = fd.fund_operations
            v = ops.loc["Annual Report Expense Ratio", sym]
            rec["expense_ratio"] = float(v) if v == v else None
        except Exception:
            pass
        th = fd.top_holdings
        if th is not None and len(th):
            rec["holdings"] = [[str(s), str(r["Name"]), float(r["Holding Percent"])]
                               for s, r in th.iterrows() if r["Holding Percent"] == r["Holding Percent"]]
    except Exception as e:
        # Yahoo raises for a symbol that is not a fund. That is an answer, not a failure.
        rec["problem"] = str(e)[:160]
    out[sym] = rec
print(json.dumps(out))
'''


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


# --- targets --------------------------------------------------------------------------

def targets(c, market):
    """{TICKER: percent} as the user typed it."""
    return {r["ticker"]: r["value"] for r in c.execute(
        "SELECT ticker, value FROM screen_inputs WHERE screen=? AND market=?"
        " AND field='target' AND value IS NOT NULL", (SCREEN, market))}


def save_targets(c, market, values):
    """Write {ticker: percent}; a blank or None removes that ticker's target.

    Returns (written, rejected). A percentage outside 0–100 or a ticker that does not
    look like one is rejected rather than clamped: a typo should be seen, not absorbed.
    """
    wrote, bad = [], {}
    for t, v in (values or {}).items():
        t = str(t or "").strip().upper()
        if not TICKER_RE.match(t):
            bad[t or "?"] = "not a ticker"
            continue
        if v is None or (isinstance(v, str) and not v.strip()):
            c.execute("DELETE FROM screen_inputs WHERE screen=? AND market=? AND ticker=?"
                      " AND field='target'", (SCREEN, market, t))
            wrote.append(t)
            continue
        try:
            p = float(v)
        except (TypeError, ValueError):
            bad[t] = "not a number"
            continue
        if not 0 <= p <= 100:
            bad[t] = "must be between 0 and 100"
            continue
        c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,value,updated_at)"
                  " VALUES(?,?,?,'target',?,?) ON CONFLICT(screen,market,ticker,field)"
                  " DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                  (SCREEN, market, t, p, _now()))
        wrote.append(t)
    c.commit()
    return wrote, bad


# --- fund profiles ----------------------------------------------------------------------

def profiles(c):
    out = {}
    for r in c.execute("SELECT * FROM fund_profile"):
        d = dict(r)
        d["holdings"] = json.loads(d["holdings"] or "[]")
        out[r["ticker"]] = d
    return out


def _wanted(c, market):
    """Tickers whose fund profile is worth having: held or targeted, and not crypto, a
    mutual fund, a bond or a gold bond — none of which Yahoo can describe."""
    rows, _ = A.results(c, market=market)
    held = {r["ticker"]: r.get("asset") for r in rows if r["market_value"] > 0}
    for t in targets(c, market):
        held.setdefault(t, None)
    return [t for t, a in held.items() if a not in ("crypto", "mf", "sgb", "bond")]


def stale(c, market, today=None):
    today = today or dt.date.today()
    have = {r["ticker"]: r["fetched"] for r in c.execute("SELECT ticker, fetched FROM fund_profile")}
    cut = (today - dt.timedelta(days=MAX_AGE_DAYS)).isoformat()
    return [t for t in _wanted(c, market) if (have.get(t) or "") < cut]


def _run_worker(symbols, timeout=300):
    vp = YV.venv_python()
    if not vp:
        return None, "yfinance is not installed — see docs/SETUP.md (tools/.venv)"
    try:
        p = subprocess.run([vp, "-c", _WORKER] + symbols, capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"Yahoo did not answer within {timeout}s"
    try:
        return json.loads(p.stdout.strip().splitlines()[-1]), None
    except (ValueError, IndexError):
        why = ((p.stderr or "").strip().splitlines() or ["no output"])[-1]
        return None, why[:160]


def refresh(c, market, force=False, worker=None):
    """Fetch fund profiles for anything stale. Returns {"fetched": n, "error": str|None}."""
    todo = _wanted(c, market) if force else stale(c, market)
    if not todo:
        return {"fetched": 0, "error": None}
    sym_of = {}
    for t in todo:
        cands = H.candidates(c, t, market)
        if cands:
            sym_of[t] = cands[0]
    if not sym_of:
        return {"fetched": 0, "error": None}
    got, err = (worker or _run_worker)(sorted(set(sym_of.values())))
    if got is None:
        return {"fetched": 0, "error": err}
    n = 0
    for t, sym in sym_of.items():
        rec = got.get(sym)
        if rec is None:
            continue
        c.execute("INSERT INTO fund_profile(ticker,symbol,legal_type,category,family,"
                  "expense_ratio,holdings,problem,fetched) VALUES(?,?,?,?,?,?,?,?,?)"
                  " ON CONFLICT(ticker) DO UPDATE SET symbol=excluded.symbol,"
                  " legal_type=excluded.legal_type, category=excluded.category,"
                  " family=excluded.family, expense_ratio=excluded.expense_ratio,"
                  " holdings=excluded.holdings, problem=excluded.problem,"
                  " fetched=excluded.fetched",
                  (t, sym, rec.get("legal_type"), rec.get("category"), rec.get("family"),
                   rec.get("expense_ratio"), json.dumps(rec.get("holdings") or []),
                   rec.get("problem"), dt.date.today().isoformat()))
        n += 1
    c.commit()
    return {"fetched": n, "error": None}


# --- classification -------------------------------------------------------------------

def kind_of(asset, sector, prof):
    if asset == "crypto":
        return "crypto"
    if asset == "mf":
        return "fund"
    if asset in ("sgb", "bond"):
        return "other"
    if prof and prof.get("legal_type"):
        return "fund"
    # Before a profile is fetched, the user's own sector map is the best guess.
    s = sector or ""
    if s.endswith("_etf") or s.startswith("fund_"):
        return "fund"
    return "stock"


def _norm(sym):
    s = str(sym or "").upper().strip()
    s = re.sub(r"\.(NS|BO)$", "", s)
    return s.replace(".", "-")


# --- the plan -------------------------------------------------------------------------

def holdings(c, market):
    rows, _ = A.results(c, market=market)
    prof = profiles(c)
    out = []
    for r in rows:
        if r["market_value"] <= 0:
            continue
        p = prof.get(r["ticker"])
        q = r.get("quantity") or 0
        out.append({"ticker": r["ticker"], "name": r.get("name"),
                    "value": r["market_value"], "asset": r.get("asset"),
                    "sector_label": r.get("sector_label"),
                    "price": (r["market_value"] / q) if q else None,
                    "kind": kind_of(r.get("asset"), r.get("sector"), p)})
    return out


def drift(c, market, held=None, tg=None):
    held = held if held is not None else holdings(c, market)
    tg = tg if tg is not None else targets(c, market)
    prof = profiles(c)
    total = sum(h["value"] for h in held)
    by = {h["ticker"]: h for h in held}
    named = sum(tg.values())
    rows = []
    for t in sorted(set(by) | set(tg), key=lambda t: (-(tg.get(t) or -1), -by.get(t, {}).get("value", 0))):
        h = by.get(t)
        if t not in tg:
            continue
        v = h["value"] if h else 0.0
        target = tg[t] / 100
        p = prof.get(t)
        rows.append({"ticker": t, "name": (h or {}).get("name"), "held": bool(h),
                     "kind": (h or {}).get("kind") or kind_of(None, None, p),
                     "value": round(v, 2), "weight": v / total if total else 0,
                     "target": target,
                     "gap": (v / total if total else 0) - target,
                     "gap_value": round(v - target * total, 2),
                     "price": (h or {}).get("price")})
    rest = [h for h in held if h["ticker"] not in tg]
    rest_v = sum(h["value"] for h in rest)
    rest_target = max(0.0, 1 - named / 100)
    mix = {}
    for h in held:
        k = mix.setdefault(h["kind"], {"kind": h["kind"], "label": KIND_LABEL[h["kind"]],
                                       "value": 0.0, "target": 0.0})
        k["value"] += h["value"]
    for r in rows:
        k = mix.setdefault(r["kind"], {"kind": r["kind"], "label": KIND_LABEL[r["kind"]],
                                       "value": 0.0, "target": 0.0})
        k["target"] += r["target"]
    for k in mix.values():
        k["weight"] = k["value"] / total if total else 0
        k["value"] = round(k["value"], 2)
    problems = []
    if named > 100.0001:
        problems.append(f"Targets add up to {named:.1f}%, more than 100%.")
    return {
        "total": round(total, 2),
        "targets_sum": named,
        "rows": rows,
        "rest": {"count": len(rest), "value": round(rest_v, 2),
                 "weight": rest_v / total if total else 0, "target": rest_target,
                 "gap": (rest_v / total if total else 0) - rest_target,
                 "tickers": [h["ticker"] for h in sorted(rest, key=lambda h: -h["value"])]},
        "mix": sorted(mix.values(), key=lambda k: -k["value"]),
        "untargeted_mix": round(rest_target, 6),
        "problems": problems,
    }


def contribute(d, amount):
    """Split `amount` of new money across named targets, buying only.

    Each named target's shortfall is measured against the portfolio as it will be
    *after* the money goes in. Shortfalls are filled in proportion when the money does
    not cover them all; once they are covered, what is left is shared by target weight.
    Holdings without a target never receive money.
    """
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return {"error": "amount must be a number"}
    if amount <= 0:
        return {"error": "amount must be more than zero"}
    rows = [r for r in d["rows"] if r["target"] > 0]
    if not rows:
        return {"error": "set at least one target above 0% first"}
    if d["targets_sum"] > 100.0001:
        return {"error": d["problems"][0]}
    total_after = d["total"] + amount
    short = {r["ticker"]: max(0.0, r["target"] * total_after - r["value"]) for r in rows}
    need = sum(short.values())
    if need >= amount:
        alloc = {t: amount * s / need for t, s in short.items()}
    else:
        tw = sum(r["target"] for r in rows)
        left = amount - need
        alloc = {r["ticker"]: short[r["ticker"]] + left * r["target"] / tw for r in rows}
    out = []
    for r in rows:
        a = alloc[r["ticker"]]
        after = r["value"] + a
        out.append({"ticker": r["ticker"], "amount": round(a, 2),
                    "shares": (a / r["price"]) if r.get("price") else None,
                    "weight_before": r["weight"], "weight_after": after / total_after,
                    "target": r["target"]})
    out.sort(key=lambda x: -x["amount"])
    return {"amount": round(amount, 2), "total_after": round(total_after, 2),
            "buys": out, "covers_shortfall": need <= amount,
            "shortfall": round(need, 2)}


def lookthrough(c, market, held=None):
    held = held if held is not None else holdings(c, market)
    prof = profiles(c)
    total = sum(h["value"] for h in held)
    expo, funds = {}, []
    for h in held:
        if h["kind"] != "stock":      # crypto and bonds are not inside any fund here
            continue
        k = _norm(h["ticker"])
        e = expo.setdefault(k, {"ticker": h["ticker"], "name": h.get("name"),
                                "direct": 0.0, "via": {}})
        e["direct"] += h["value"]
    for h in held:
        if h["kind"] != "fund":
            continue
        p = prof.get(h["ticker"]) or {}
        top = p.get("holdings") or []
        covered = sum(w for _, _, w in top)
        funds.append({"ticker": h["ticker"], "value": round(h["value"], 2),
                      "category": p.get("category"), "family": p.get("family"),
                      "expense_ratio": p.get("expense_ratio"),
                      "listed": len(top), "covered": covered,
                      "fetched": p.get("fetched"),
                      "note": None if top else ("no holdings published"
                                                if p else "not fetched yet")})
        for sym, name, w in top:
            k = _norm(sym)
            e = expo.setdefault(k, {"ticker": sym, "name": name, "direct": 0.0, "via": {}})
            e["name"] = e["name"] or name
            e["via"][h["ticker"]] = e["via"].get(h["ticker"], 0.0) + h["value"] * w
    rows = []
    for e in expo.values():
        via = sum(e["via"].values())
        tot = e["direct"] + via
        rows.append({"ticker": e["ticker"], "name": e["name"],
                     "direct": round(e["direct"], 2), "via_funds": round(via, 2),
                     "total": round(tot, 2), "weight": tot / total if total else 0,
                     "direct_weight": e["direct"] / total if total else 0,
                     "via": sorted([{"fund": f, "value": round(v, 2)} for f, v in e["via"].items()],
                                   key=lambda x: -x["value"])})
    rows.sort(key=lambda r: -r["total"])
    fv = sum(f["value"] for f in funds)
    known = [f for f in funds if f["expense_ratio"] is not None]
    kv = sum(f["value"] for f in known)
    blended = (sum(f["value"] * f["expense_ratio"] for f in known) / kv) if kv else None
    return {"rows": rows, "funds": sorted(funds, key=lambda f: -f["value"]),
            "fund_value": round(fv, 2),
            "blended_expense_ratio": blended,
            "annual_fees": round(blended * kv, 2) if blended is not None else None,
            "fees_cover": kv / fv if fv else None}


def plan(c, market):
    held = holdings(c, market)
    d = drift(c, market, held=held)
    return {"market": market, "drift": d, "lookthrough": lookthrough(c, market, held=held),
            "stale": stale(c, market), "targets": targets(c, market),
            "holdings": [{k: h[k] for k in ("ticker", "name", "kind", "value")} for h in held]}


def main(argv=None):
    import db as D
    argv = sys.argv[1:] if argv is None else argv
    market = M.get(argv[0] if argv else None)["key"]
    c = D.connect()
    r = refresh(c, market, force="--force" in argv)
    if r["error"]:
        print("fund profiles:", r["error"])
    else:
        print(f"fund profiles: fetched {r['fetched']}")
    lt = lookthrough(c, market)
    for f in lt["funds"]:
        er = f"{f['expense_ratio']*100:.2f}%" if f["expense_ratio"] is not None else "—"
        print(f"  {f['ticker']:10} {er:>6}  top {f['listed']} = {f['covered']*100:4.1f}%  {f['category'] or ''}")


if __name__ == "__main__":
    main()
