"""Read from SQLite, compute every number the dashboard shows.
Reuses the existing xirr.py / portfolio.py rather than reimplementing the solver.
"""
# SPDX-License-Identifier: Apache-2.0
import os, sys, datetime as dt, collections
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db as D, sectors as S, markets as M, config as CFG
from portfolio import Transaction, Position, analyse
import portfolio as P
from xirr import CashFlow, xirr_or_none

def _brokers(market):
    return tuple(M.brokers_of(market)) if market else ()


def _bw(br):
    """Leading WHERE clause restricting to a market's brokers."""
    return (" WHERE broker IN (%s)" % ",".join("?" * len(br))) if br else ""


def _ba(br):
    """The same as an additional AND."""
    return (" AND broker IN (%s)" % ",".join("?" * len(br))) if br else ""


def _txns(c, market=None):
    out = []
    br = _brokers(market)
    q = ("SELECT date,ticker,type,quantity,price,amount,fees FROM transactions"
         + _bw(br))
    for r in c.execute(q, br):
        out.append(Transaction.from_row({
            "date": r["date"], "ticker": r["ticker"], "type": r["type"],
            "quantity": r["quantity"] or "", "price": r["price"] or "",
            "amount": r["amount"] if r["amount"] is not None else "", "fees": r["fees"] or 0}))
    return out

def _positions(c, market=None):
    """Positions marked at the best price available.

    The broker's price is whatever it reported at the last sync. `quotes` can hold
    something newer — AMFI publishes fund NAVs daily, and a fund held at Paytm has no
    broker price at all, only the NAV of its last transaction. A quote is used only when
    it is dated later than the position snapshot, so a stale quote can never override a
    fresh broker price.
    """
    br = _brokers(market)
    latest = {}
    for r in c.execute(
            "SELECT q.ticker, q.date, q.price FROM quotes q"
            " JOIN (SELECT ticker, MAX(date) d FROM quotes GROUP BY ticker) m"
            "   ON m.ticker = q.ticker AND m.d = q.date"):
        if r["price"]:
            latest[r["ticker"]] = (r["date"], r["price"])

    out = {}
    for r in c.execute("SELECT ticker,quantity,price,asof FROM positions" + _bw(br), br):
        price = r["price"]
        q = latest.get(r["ticker"])
        if q and r["asof"] and q[0] > r["asof"]:
            price = q[1]
        out[r["ticker"]] = Position(r["ticker"], r["quantity"], price)
    return out


def price_asof(c, market=None):
    """How old the marks are, per asset class, worst first.

    Reported as the OLDEST effective price date in each group, not the newest: one fund
    priced today does not make the fund holdings current, and averaging would hide the
    month-old NAV that is the only figure worth warning about.

    A position's effective date is its broker snapshot, or a later quote if one exists —
    matching how _positions() actually marks it.
    """
    br = _brokers(market)
    latest = {r["ticker"]: r["d"] for r in
              c.execute("SELECT ticker, MAX(date) d FROM quotes GROUP BY ticker")}
    groups = collections.defaultdict(list)
    for r in c.execute("SELECT ticker,asset,asof FROM positions" + _bw(br), br):
        eff = r["asof"]
        q = latest.get(r["ticker"])
        if q and eff and q > eff:
            eff = q
        if eff:
            groups[r["asset"] or "equity"].append(eff)

    today = dt.date.today()
    out = []
    for asset, dates in groups.items():
        oldest, newest = min(dates), max(dates)
        out.append({"asset": asset, "n": len(dates), "oldest": oldest, "newest": newest,
                    "days": (today - dt.date.fromisoformat(oldest)).days})
    out.sort(key=lambda x: -x["days"])
    return out

def cost_basis(c, market=None):
    """{ticker: cost of the shares still held}, plus the tickers where it is a guess.

    Two sources, because neither broker gives both halves. Zerodha reports an average
    cost per holding and it is split-adjusted, so it is authoritative. Robinhood reports
    none, but its order history is complete and no US ticker ever sells more shares than
    it bought, so weighted-average cost off the transaction stream is exact there.

    Splits are why the stream cannot be trusted on the India side: order history keeps
    pre-split quantities while sells are post-split, so 39 of 356 tickers sell more
    shares than they appear to own and their per-share average is nonsense. Those are
    exactly the ones Zerodha's own average covers.
    """
    br = _brokers(market)
    have = {}
    q = ("SELECT ticker,quantity,avg_cost FROM positions WHERE avg_cost IS NOT NULL"
         " AND avg_cost>0" + _ba(br))
    for r in c.execute(q, br):
        have[r["ticker"]] = r["quantity"] * r["avg_cost"]

    held = {r["ticker"]: r["quantity"] for r in c.execute(
        "SELECT ticker,quantity FROM positions" + _bw(br),
        br)}
    run = collections.defaultdict(lambda: [0.0, 0.0])   # ticker -> [qty, cost]
    broken = set()
    tq = ("SELECT ticker,type,quantity,price FROM transactions WHERE type IN ('buy','sell')"
          + _ba(br) + " ORDER BY date,id")
    for r in c.execute(tq, br):
        st = run[r["ticker"]]
        q_, p_ = r["quantity"] or 0, r["price"] or 0
        if r["type"] == "buy":
            st[0] += q_; st[1] += q_ * p_
        else:
            if q_ > st[0] + 1e-9:
                broken.add(r["ticker"]); st[0] = 0.0; st[1] = 0.0; continue
            avg = st[1] / st[0] if st[0] else 0.0
            st[0] -= q_; st[1] -= q_ * avg

    dm = CFG.demergers()
    out, guessed = {}, []
    for t, qty in held.items():
        if abs(qty) < 1e-9:
            continue
        if M.demerged_from(t, dm):
            out[t] = 0.0          # cost stays with the parent it was carved from
        elif t in have:
            out[t] = have[t]
        elif t not in broken and run[t][0] > 1e-9:
            out[t] = run[t][1]
        else:
            out[t] = None          # no broker average and no usable stream
            guessed.append(t)
    return out, guessed, broken


def company_names(c):
    """{ticker: company name}. Stored as a plain `name` metric on fundamentals, because
    that table already carries text values and is refreshed by the same sync — a separate
    table would need its own prompt, its own ingest handler and its own staleness. Empty
    until a fundamentals sync has run, and the UI falls back to the ticker."""
    return {r["ticker"]: r["text_value"] for r in c.execute(
        "SELECT ticker,text_value FROM fundamentals WHERE metric='name'"
        " AND text_value IS NOT NULL AND asof=(SELECT MAX(asof) FROM fundamentals f2"
        "  WHERE f2.ticker=fundamentals.ticker AND f2.metric='name')")}


# A mutual fund has no industry sector, and neither does a gold bond. Leaving them as
# "Unclassified" buried them among 55 equities under an ISIN nobody recognises, which is
# how two funds with real money in them became invisible in a table that was displaying them
# perfectly well. The asset type IS the useful category for these.
ASSET_LABEL = {"mf": "Mutual fund", "sgb": "Sovereign gold bond", "bond": "Bond"}


def asset_types(c, market=None):
    """{ticker: asset}. Positions win; transactions fill in anything already closed.

    Rows built from transaction history carry no asset of their own, so without this a
    mutual fund looks like an equity the moment it gains an order history — which is
    exactly what happened when the MF tradebook landed, putting ISINs back into pickers
    that assume a Yahoo symbol."""
    br = _brokers(market)
    out = {}
    for q in ("SELECT DISTINCT ticker,asset FROM transactions",
              "SELECT ticker,asset FROM positions"):
        for r in c.execute(q + _bw(br), br):
            if r["asset"]:
                out[r["ticker"]] = r["asset"]
    return out


def _no_history_note(asset, has_txns):
    if not has_txns:
        return "no transaction history — import a tradebook for XIRR"
    if asset == "mf":
        return ("mutual fund units — Kite exposes holdings only, with no order history, "
                "so cost basis is the broker average and there is no XIRR")
    if asset in ("sgb", "bond"):
        return ("bought in the primary market, not through the equity tradebook — "
                "cost basis is the broker average, so there is no XIRR")
    return ("no purchase on record (demerger or corporate action) — cost basis is the "
            "broker average, so there is no XIRR")


def results(c, as_of=None, market=None):
    per, overall = analyse(_txns(c, market), _positions(c, market),
                           as_of=as_of or dt.date.today())
    overall_extra = [0.0, 0.0]   # invested, value from holdings-only rows
    rows = []
    for t in per:
        rows.append({
            "ticker": t.ticker, "xirr": t.xirr, "note": t.note,
            "invested": t.invested, "proceeds": t.proceeds, "dividends": t.dividends,
            "market_value": t.market_value, "net_profit": t.net_profit,
            "simple_return": t.simple_return, "open": t.is_open,
            "quantity": t.open_quantity, "n_flows": t.n_flows,
            "first": t.first_activity.isoformat() if t.first_activity else None,
            "last": t.last_activity.isoformat() if t.last_activity else None,
            "holding_days": t.holding_days, "days_held": t.days_held,
            "episodes": t.episodes, "re_entered": t.re_entered,
            "sector": S.sector_of(t.ticker), "sector_label": S.label(S.sector_of(t.ticker)),
        })
    # A market can have holdings but no transaction history — Zerodha's API only serves
    # one day of orders, so until a tradebook CSV is imported there are no cash flows.
    # Fall back to the broker's own average cost so value and P/L are still real; XIRR
    # genuinely cannot be computed without dated flows, and says so rather than showing 0.
    seen = {r["ticker"] for r in rows}
    marks = _positions(c, market)          # one source of truth for what a share is worth
    br = _brokers(market)
    # Once a tradebook is loaded, "import a tradebook" stops being the right explanation.
    # What is left are holdings the equity tradebook structurally cannot contain: bonds
    # and SGBs bought in the primary market, and shares received from a demerger, which
    # arrive with a carved-out cost basis and no purchase of their own.
    has_txns = bool(rows)
    q = ("SELECT ticker,quantity,price,avg_cost,asset,exchange FROM positions"
         + _bw(br))
    for p in c.execute(q, br):
        if p["ticker"] in seen:
            continue
        inv = 0.0 if M.demerged_from(p["ticker"], CFG.demergers()) \
              else (p["avg_cost"] or 0) * p["quantity"]
        # Mark through the same path as everything else. This branch used to read
        # positions.price directly, so a holding with no transactions — which is every
        # mutual fund — silently ignored a fresher quote while the rest of the portfolio
        # used it. Two pricing paths is one too many.
        marked = marks.get(p["ticker"])
        val = (marked.price if marked else (p["price"] or 0)) * p["quantity"]
        rows.append({
            "ticker": p["ticker"], "xirr": None,
            "note": _no_history_note(p["asset"], has_txns),
            "invested": inv, "proceeds": 0.0, "dividends": 0.0, "market_value": val,
            "net_profit": val - inv, "simple_return": (val / inv - 1) if inv else None,
            "open": True, "quantity": p["quantity"], "n_flows": 0,
            "first": None, "last": None, "holding_days": None, "days_held": None,
            "episodes": None, "re_entered": False,
            "asset": p["asset"], "exchange": p["exchange"],
            "sector": S.sector_of(p["ticker"]),
            "sector_label": S.label(S.sector_of(p["ticker"])),
        })
        ov_extra_inv = inv; ov_extra_val = val
        overall_extra[0] += inv; overall_extra[1] += val

    nm = company_names(c)
    basis, no_basis, _broken = cost_basis(c, market)
    short = _unreconciled(c, market)
    assets = asset_types(c, market)
    tot = sum(r["market_value"] for r in rows) or 1
    for r in rows:
        r["weight"] = r["market_value"] / tot
        r["name"] = nm.get(r["ticker"])
        # Shares that arrived without a purchase — a demerger allots them out of the
        # parent's cost, so nothing was paid for them here. Net P/L then equals the full
        # proceeds and reads as pure profit, which it is not: the cost sits in the parent
        # holding. Flagged rather than adjusted, because the split of basis between parent
        # and child is a decision the broker never reports.
        # These rows already carry a note from the XIRR solver ("need at least one
        # negative and one positive cash flow"), which is a symptom, not the cause — so
        # the cause replaces it rather than being skipped for its presence.
        if r["invested"] == 0 and (r["proceeds"] > 0 or r["market_value"] > 0):
            par = M.demerged_from(r["ticker"], CFG.demergers())
            r["note"] = (
                f"demerged from {par} — the whole cost stays with {par}, so these shares "
                "carry none and their entire value counts as gain."
                if par else
                "no purchase on record — shares received through a demerger or corporate "
                "action, whose cost sits with the parent holding. Net P/L here is the "
                "full sale proceeds, not a return on capital.")
            r["no_cost"] = True
        b = basis.get(r["ticker"])
        r["cost_basis"] = b
        r["short_units"] = short.get(r["ticker"])
        r.setdefault("asset", assets.get(r["ticker"], "equity"))
        # A category the user assigned (a fund's flexi-cap or small-cap, say) says more
        # than "Mutual fund"; the asset label is only the fallback for unmapped ones.
        if r["asset"] in ASSET_LABEL and r["sector"] == "unknown":
            r["sector"] = r["asset"]
            r["sector_label"] = ASSET_LABEL[r["asset"]]
        r["unrealized"] = (r["market_value"] - b) if b is not None else None
    _held_now(c, market, as_of or dt.date.today(), rows)
    # Realised vs unrealised. Cost of the shares still held comes from cost_basis(); the
    # cost of everything already sold is then whatever is left of lifetime spend, so
    # realised = sold - (invested - still held). The two halves plus dividends reconstruct
    # net profit exactly, which is the check that this is not double counting.
    held_cost = sum(v for v in basis.values() if v is not None)
    scoped = _xirr_scoped(c, market, as_of or dt.date.today())

    inv_t = overall.invested + overall_extra[0]
    val_t = overall.market_value + overall_extra[1]
    net_t = overall.proceeds + overall.dividends + val_t - inv_t
    realized_t = overall.proceeds - inv_t + held_cost
    ov = {"xirr": overall.xirr, "invested": inv_t, "proceeds": overall.proceeds,
          "dividends": overall.dividends, "market_value": val_t,
          "net_profit": net_t,
          "cost_basis": held_cost,                 # what the shares still held cost
          "unrealized": val_t - held_cost,         # paper gain on those
          "realized": realized_t,                  # booked, from everything sold
          "no_basis": no_basis, "unreconciled": sorted(short), **scoped,
          "simple_return": (net_t / inv_t) if inv_t else None,
          "holdings_only": overall_extra[0] > 0 and overall.n_flows == 0,
          "first": overall.first_activity.isoformat() if overall.first_activity else None,
          "last": overall.last_activity.isoformat() if overall.last_activity else None,
          "n_flows": overall.n_flows}
    return rows, ov

def _open_lots(c, market):
    """{ticker: [[date, qty, price], ...]} — the purchases still held, matched FIFO.

    Tickers whose sales outrun their purchases are left out: a split nobody has confirmed
    or missing purchase rows, and either way the remaining lots would be fiction.
    """
    br = _brokers(market)
    sp = CFG.splits()
    lots, applied, broken = collections.defaultdict(list), {}, set()
    for r in c.execute("SELECT date,ticker,type,quantity,price FROM transactions"
                       " WHERE type IN ('buy','sell')" + _ba(br) + " ORDER BY date,id", br):
        t = r["ticker"]
        if t in broken:
            continue
        if sp.get(t.upper()):
            _apply_splits(lots[t], sp[t.upper()], r["date"],
                          applied.setdefault(t, [0]), qi=1, pi=2)
        q = r["quantity"] or 0.0
        if r["type"] == "buy":
            lots[t].append([r["date"], q, r["price"] or 0.0])
            continue
        while q > 1e-9 and lots[t]:
            take = min(q, lots[t][0][1])
            lots[t][0][1] -= take; q -= take
            if lots[t][0][1] <= 1e-9:
                lots[t].pop(0)
        if q > 1e-6:
            broken.add(t)
    out = {}
    for t, ls in lots.items():
        if t in broken:
            continue
        if sp.get(t.upper()):
            _apply_splits(ls, sp[t.upper()], "9999-12-31", applied.setdefault(t, [0]),
                          qi=1, pi=2)
        out[t] = [l for l in ls if l[1] > 1e-9]
    return out


def _held_now(c, market, as_of, rows):
    """Figures for the shares held today only, as a broker's holdings screen shows them.

    The lifetime columns answer "how has this ticker done for me"; these answer "are the
    shares I own now above what they cost". Cost is the same cost_basis the realised /
    unrealised split uses (the broker's average where it reports one), so held_pl is
    exactly `unrealized`. The rate is an XIRR over the open lots' purchase dates, scaled so
    their total equals that cost: the broker's average and a FIFO walk can differ, and a
    rate built on one cost beside a P/L built on another would not reconcile.
    """
    lots = _open_lots(c, market)
    for r in rows:
        b, mv, qty = r.get("cost_basis"), r["market_value"], r.get("quantity") or 0
        r.update(held_cost=b, held_pl=r.get("unrealized"), held_return=None,
                 held_xirr=None, held_xirr_note=None, held_since=None, held_days=None)
        if not (mv > 0 and qty > 0):
            continue
        if b is None:
            r["held_xirr_note"] = "no cost on record for the shares held"
            continue
        if b > 0:
            r["held_return"] = (mv - b) / b
        ls = lots.get(r["ticker"]) or []
        lq = sum(l[1] for l in ls)
        lc = sum(l[1] * l[2] for l in ls)
        if not ls or abs(lq - qty) > max(1e-3, 1e-3 * qty) or lc <= 0 or b <= 0:
            r["held_xirr_note"] = (
                "the shares held cannot be traced to dated purchases (no order history, "
                "a corporate action, or an unconfirmed split), so there is no rate — "
                "cost and P/L use the broker's average")
            continue
        r["held_since"] = min(l[0] for l in ls)
        r["held_days"] = (as_of - dt.date.fromisoformat(r["held_since"])).days
        k = b / lc
        flows = [CashFlow(dt.date.fromisoformat(d), -q * p * k) for d, q, p in ls]
        flows.append(CashFlow(as_of, mv))
        r["held_xirr"], r["held_xirr_note"] = xirr_or_none(flows)


def _unreconciled(c, market):
    """Holdings whose order history buys fewer units than the broker says are held.

    Only checked for mutual funds, because they never split: units in equal units out, so
    a shortfall means purchase rows are genuinely absent — a missing year of the Console
    export, typically, since Zerodha files those per financial year. That matters beyond
    a cosmetic gap: realised profit is derived as sold - (invested - still held), so an
    understated `invested` inflates realised by exactly the missing purchase value even
    though the fund has never been sold.

    Equities are deliberately excluded: their derived counts drift for split-adjusted
    tickers as a matter of course, and flagging those would be noise.
    """
    br = _brokers(market)
    held = {r["ticker"]: r["quantity"] for r in c.execute(
        "SELECT ticker,quantity FROM positions WHERE asset='mf'"
        + _ba(br), br)}
    if not held:
        return {}
    got = collections.defaultdict(float)
    for r in c.execute(
            "SELECT ticker,type,quantity FROM transactions WHERE asset='mf'"
            + _ba(br), br):
        got[r["ticker"]] += r["quantity"] if r["type"] == "buy" else -r["quantity"]
    out = {}
    for t, qty in held.items():
        gap = qty - got.get(t, 0.0)
        if gap > 1e-6 and got.get(t, 0.0) > 0:      # has history, but not enough of it
            out[t] = round(gap, 4)
    return out


def _xirr_scoped(c, market, as_of):
    """The same flows, four ways.

    One headline rate answers a question nobody asks. Splitting it says which part of the
    portfolio the number comes from: what is still held, what has been closed, everything
    together, and just the last year.

    Each slice is a real XIRR over that subset's own flows — never a blend of separate
    rates, which would mean nothing. The one-year slice takes positions OPENED in the last
    365 days, closed or still held, rather than every flow falling in the window:
    including a sale whose purchase sits outside it would count proceeds with none of the
    cost and read as a spectacular year.
    """
    txns = _txns(c, market)
    pos = _positions(c, market)
    if not txns:
        return {}
    per, _ov = P.analyse(txns, pos, as_of=as_of)
    open_t = {t.ticker for t in per if t.market_value > 0}
    closed_t = {t.ticker for t in per if t.market_value <= 0}
    cutoff = as_of - dt.timedelta(days=365)
    recent = {t.ticker for t in per if t.first_activity and t.first_activity >= cutoff}

    def rate(keep, empty):
        sub = [x for x in txns if x.ticker in keep]
        if not sub:
            return None, empty
        _, o = P.analyse(sub, {k: v for k, v in pos.items() if k in keep}, as_of=as_of)
        return o.xirr, o.note

    o_r, o_n = rate(open_t, "nothing currently held")
    c_r, c_n = rate(closed_t, "nothing sold yet")
    y_r, y_n = rate(recent, "no position opened in the last year")
    return {"xirr_open": o_r, "xirr_open_note": o_n,
            "xirr_closed": c_r, "xirr_closed_note": c_n,
            "xirr_1y": y_r, "xirr_1y_note": y_n,
            "n_open": len(open_t), "n_closed": len(closed_t), "n_1y": len(recent)}

def trades(c, ticker, market=None):
    """Every transaction in one ticker, with each sale matched back to the buys it sold.

    Matching is FIFO — the oldest unsold shares go first — which is both the intuitive
    reading of "which purchase did this sell?" and the rule Indian equity taxation uses.
    Weighted-average cost, used elsewhere for portfolio totals, deliberately cannot answer
    this: it collapses every purchase into one number and has no lots to point at.

    A sale can go unmatched when purchase rows are missing, which happens for anything
    that split (order history keeps pre-split quantities) and for shares from a demerger.
    Those are reported as unmatched rather than silently matched against nothing, and the
    sale's realised figure is withheld instead of being computed from a partial cost.
    """
    br = _brokers(market)
    rows = list(c.execute(
        "SELECT date,type,quantity,price,amount,fees,broker,asset FROM transactions"
        " WHERE ticker=?" + _ba(br) + " ORDER BY date,id", (ticker, *br)))
    sp = CFG.splits().get(ticker.upper(), [])
    applied = [0]
    lots, out = [], []
    for r in rows:
        if sp:
            _apply_splits(lots, sp, r["date"], applied, qi=1, pi=2)   # [date, qty, price]
        q = r["quantity"] or 0.0
        px = r["price"] or 0.0
        rec = {"date": r["date"], "type": r["type"], "quantity": q, "price": px,
               "amount": round((r["amount"] if r["amount"] is not None else q * px), 2),
               "broker": r["broker"]}
        if r["type"] == "buy":
            lots.append([r["date"], q, px])
        elif r["type"] == "sell":
            need, matched, cost = q, [], 0.0
            while need > 1e-9 and lots:
                lot = lots[0]
                take = min(need, lot[1])
                held = (dt.date.fromisoformat(r["date"]) - dt.date.fromisoformat(lot[0])).days
                matched.append({"date": lot[0], "quantity": round(take, 4),
                                "price": lot[2], "held_days": held,
                                "gain": round(take * (px - lot[2]), 2)})
                cost += take * lot[2]
                need -= take
                lot[1] -= take
                if lot[1] <= 1e-9:
                    lots.pop(0)
            rec["matched"] = matched
            rec["unmatched"] = round(need, 4) if need > 1e-9 else 0
            rec["realized"] = round(q * px - cost, 2) if need <= 1e-9 else None
        out.append(rec)
    qty = 0.0
    if sp:                       # a split after the final trade still moves the count
        _apply_splits(lots, sp, "9999-12-31", applied, qi=1, pi=2)
    for rec in out:
        if rec["type"] == "buy":
            qty += rec["quantity"]
        elif rec["type"] == "sell":
            qty -= rec["quantity"]
        rec["running"] = round(qty, 4)
    return {"ticker": ticker, "name": company_names(c).get(ticker),
            "rows": out, "open_lots": [{"date": d, "quantity": round(q, 4), "price": p}
                                       for d, q, p in lots if q > 1e-9]}


def daily_buys(c, days=30, market=None):
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    by_day = collections.OrderedDict()
    br = _brokers(market)
    for r in c.execute("SELECT date,ticker,type,quantity,price,agent,asset FROM transactions"
                       " WHERE type='buy' AND date>=?" + _ba(br)
                       + " ORDER BY date DESC,ticker", (since, *br)):
        amt = (r["quantity"] or 0) * (r["price"] or 0)
        d = by_day.setdefault(r["date"], {"date": r["date"], "total": 0.0, "n": 0, "items": []})
        d["total"] += amt; d["n"] += 1
        d["items"].append({"ticker": r["ticker"], "amount": round(amt, 2),
                           "quantity": r["quantity"], "price": r["price"],
                           "agent": r["agent"], "asset": r["asset"]})
    return list(by_day.values())

def buy_program(c, days=30, market=None):
    """What the recurring engine is actually buying, per ticker per day."""
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    agg = collections.defaultdict(lambda: {"amount": 0.0, "n": 0})
    ndays = set()
    br = _brokers(market)
    for r in c.execute("SELECT date,ticker,quantity,price,agent FROM transactions"
                       " WHERE type='buy' AND date>=?" + _ba(br),
                       (since, *br)):
        a = agg[r["ticker"]]; a["amount"] += (r["quantity"] or 0) * (r["price"] or 0); a["n"] += 1
        a["agent"] = r["agent"]; ndays.add(r["date"])
    tot = sum(v["amount"] for v in agg.values()) or 1
    out = [{"ticker": k, "amount": round(v["amount"], 2), "n": v["n"],
            "per_buy": round(v["amount"] / v["n"], 2), "share": v["amount"] / tot,
            "agent": v.get("agent"), "sector_label": S.label(S.sector_of(k))}
           for k, v in agg.items()]
    out.sort(key=lambda x: -x["amount"])
    return {"days": len(ndays), "total": round(tot, 2),
            "per_day": round(tot / max(len(ndays), 1), 2), "tickers": out}

def dividends(c, market=None):
    by_year = collections.defaultdict(lambda: {"amount": 0.0, "n": 0})
    by_ticker = collections.defaultdict(lambda: {"amount": 0.0, "n": 0})
    by_month = collections.defaultdict(float)
    total = 0.0
    br = _brokers(market)
    for r in c.execute("SELECT date,ticker,amount FROM transactions WHERE type='dividend'"
                       + _ba(br), br):
        a = r["amount"] or 0; total += a
        by_year[r["date"][:4]]["amount"] += a; by_year[r["date"][:4]]["n"] += 1
        by_ticker[r["ticker"]]["amount"] += a; by_ticker[r["ticker"]]["n"] += 1
        by_month[r["date"][:7]] += a
    return {
      "total": round(total, 2),
      "by_year": [{"year": k, **{kk: round(vv, 2) if kk == "amount" else vv for kk, vv in v.items()}}
                  for k, v in sorted(by_year.items())],
      "by_ticker": sorted([{"ticker": k, "amount": round(v["amount"], 2), "n": v["n"]}
                           for k, v in by_ticker.items()], key=lambda x: -x["amount"]),
      "by_month": [{"month": k, "amount": round(v, 2)} for k, v in sorted(by_month.items())],
    }

def allocation(c, market=None):
    rows, ov = results(c, market=market)
    open_rows = [r for r in rows if r["market_value"] > 0]
    tot = sum(r["market_value"] for r in open_rows) or 1
    by_sector = collections.defaultdict(float)
    for r in open_rows: by_sector[r["sector_label"]] += r["market_value"]
    ranked = sorted(open_rows, key=lambda r: -r["market_value"])
    cum, conc = 0.0, {}
    for i, r in enumerate(ranked, 1):
        cum += r["market_value"]
        if i in (1, 3, 5, 10): conc[f"top{i}"] = cum / tot
    tail = [r for r in ranked if r["market_value"] < tot * 0.01]
    return {
      "total": round(tot, 2),
      "positions": [{"ticker": r["ticker"], "value": round(r["market_value"], 2),
                     "weight": r["market_value"] / tot, "sector_label": r["sector_label"]} for r in ranked],
      "by_sector": sorted([{"sector": k, "value": round(v, 2), "weight": v / tot}
                           for k, v in by_sector.items()], key=lambda x: -x["value"]),
      "concentration": conc,
      "tail": {"count": len(tail), "value": round(sum(r["market_value"] for r in tail), 2),
               "weight": sum(r["market_value"] for r in tail) / tot,
               "tickers": [r["ticker"] for r in tail]},
    }

# Twelve months is the line between short and long term for listed equity in both
# markets this app covers. It is not universal: Indian debt funds, gold bonds and unlisted
# holdings each follow their own rule, and the US has its own exceptions. The split here
# is "held more than a year", which is the right question to ask of a stock and a starting
# point rather than an answer for anything else.
LONG_TERM_DAYS = 365


def _apply_splits(lots, splits, upto, applied, qi=0, pi=1):
    # qi/pi say where quantity and price sit in a lot, because the two FIFO walks in this
    # file store lots in different orders. Worth collapsing one day; parameterised here
    # rather than silently assuming, which is how this first went wrong.
    """Multiply held lots by any confirmed split falling on or before `upto`.

    A split changes the share count without a transaction, so FIFO has nothing to match
    a later sale against and drops the holding entirely. Applying the ratio to the lots
    already open — and dividing their price by it, since the money paid did not change —
    puts the counts back in step. Confirmed ratios only: see app/splits.py, which proposes
    but never writes on its own.
    """
    while applied[0] < len(splits) and splits[applied[0]]["date"] <= upto:
        f = splits[applied[0]]["ratio"]
        for lot in lots:
            lot[qi] *= f
            lot[pi] /= f
        applied[0] += 1
    return lots


def _round_parts(v):
    """Round a bucket for the wire, keeping realised equal to its two halves."""
    rs, rl = round(v["realized_short"], 2), round(v["realized_long"], 2)
    return {"bought": round(v["bought"], 2), "sold": round(v["sold"], 2),
            "realized": round(rs + rl, 2), "realized_short": rs, "realized_long": rl}


def contributions(c, market=None):
    """Bought, sold and booked P/L per month, split by holding period.

    Booked P/L is matched FIFO — the oldest shares are sold first. That is a change from
    the weighted-average basis this used to use, and the reason is that an average has no
    holding period: it collapses every purchase into one number, so there is no lot to ask
    "how long was this held" of. FIFO is also what Indian equity taxation mandates and
    what the trade log already shows, so the two now agree instead of quietly differing.

    A ticker that sells more shares than it ever bought is skipped entirely. That is what
    a split looks like in order history, and matching a sale against lots that do not
    exist would invent both a loss and a holding period. Those tickers still count in
    Bought and Sold, so the booked columns deliberately total less than the headline
    figure, and the caller is told how many were skipped rather than the gap being silent.
    """
    br = _brokers(market)
    rows = list(c.execute(
        "SELECT date,ticker,type,quantity,price,asset FROM transactions"
        " WHERE type IN ('buy','sell')" + _ba(br)
        + " ORDER BY date,id", br))

    # First pass: which tickers cannot be matched at all. Done up front so a ticker that
    # breaks in 2024 does not contribute a figure for 2021 that is then withdrawn.
    all_splits = CFG.splits()
    broken, held = set(), collections.defaultdict(list)
    seen_sp = collections.defaultdict(lambda: [0])
    for r in rows:
        t, q = r["ticker"], r["quantity"] or 0
        sp = all_splits.get(t)
        if sp:
            while seen_sp[t][0] < len(sp) and sp[seen_sp[t][0]]["date"] <= r["date"]:
                f = sp[seen_sp[t][0]]["ratio"]
                held[t] = [x * f for x in held[t]]
                seen_sp[t][0] += 1
        if r["type"] == "buy":
            held[t].append(q)
        else:
            if q > sum(held[t]) + 1e-9:
                broken.add(t)
                held[t] = []
                continue
            need = q
            while need > 1e-9 and held[t]:
                take = min(need, held[t][0])
                held[t][0] -= take
                need -= take
                if held[t][0] <= 1e-9:
                    held[t].pop(0)

    def _z():
        return {"bought": 0.0, "sold": 0.0, "realized": 0.0,
                "realized_short": 0.0, "realized_long": 0.0}

    by_m = collections.defaultdict(lambda: collections.defaultdict(_z))
    lots = collections.defaultdict(list)          # ticker -> [[qty, price, date]]
    done = collections.defaultdict(lambda: [0])
    for r in rows:
        m, a = r["date"][:7], (r["asset"] or "equity")
        t, q, px = r["ticker"], r["quantity"] or 0, r["price"] or 0
        if all_splits.get(t):
            _apply_splits(lots[t], all_splits[t], r["date"], done[t])
        if r["type"] == "buy":
            by_m[m][a]["bought"] += q * px
            lots[t].append([q, px, r["date"]])
            continue

        by_m[m][a]["sold"] += q * px
        if t in broken:
            continue
        sold_on = dt.date.fromisoformat(r["date"])
        need = q
        while need > 1e-9 and lots[t]:
            lot = lots[t][0]
            take = min(need, lot[0])
            gain = take * (px - lot[1])
            days = (sold_on - dt.date.fromisoformat(lot[2])).days
            by_m[m][a]["realized"] += gain
            by_m[m][a]["realized_long" if days > LONG_TERM_DAYS
                       else "realized_short"] += gain
            lot[0] -= take
            need -= take
            if lot[0] <= 1e-9:
                lots[t].pop(0)

    # Broken out by asset because a total hides whichever half you stopped trading: nearly
    # all of this portfolio's mutual fund activity predates the default two-year window,
    # so it looked absent from a figure it was fully inside.
    ser = []
    for k, per in sorted(by_m.items()):
        tot = _z()
        for a in per.values():
            for f in tot:
                tot[f] += a[f]
        # The total is the sum of the two halves, not a separately rounded third figure.
        # Rounding all three independently let a paisa of drift accumulate, so a reader
        # adding the columns by hand found them not to tie.
        rs, rl = round(tot["realized_short"], 2), round(tot["realized_long"], 2)
        ser.append({"month": k, "amount": round(tot["bought"], 2),
                    "bought": round(tot["bought"], 2), "sold": round(tot["sold"], 2),
                    "realized": round(rs + rl, 2),
                    "realized_short": rs, "realized_long": rl,
                    "by_asset": {a: _round_parts(v) for a, v in per.items()}})
    last12 = sum(x["bought"] for x in ser[-12:])
    seen = sorted({a for x in ser for a in x["by_asset"]})
    return {"series": ser, "trailing_12m": round(last12, 2), "run_rate": round(last12, 2),
            "realized_total": round(sum(x["realized"] for x in ser), 2),
            "realized_skipped": sorted(broken), "assets": seen,
            "long_term_days": LONG_TERM_DAYS}


def fundamentals(c, ticker):
    sec = S.sector_of(ticker)
    name = company_names(c).get(ticker)
    wanted = S.metrics_for(ticker)
    latest = {}
    for r in c.execute("SELECT metric,value,text_value,asof FROM fundamentals WHERE ticker=?"
                       " ORDER BY asof", (ticker,)):
        latest[r["metric"]] = {"value": r["value"], "text": r["text_value"], "asof": r["asof"]}
    # derive what can be computed from what we already hold
    def v(k):
        x = latest.get(k); return x["value"] if x and x["value"] is not None else None
    mc, rev, ni = v("market_cap"), v("revenue"), v("net_income")
    if mc and rev and "ps" not in latest:
        latest["ps"] = {"value": mc / rev, "text": None, "asof": latest["market_cap"]["asof"]}
    if mc and v("pb") and "book_value_per_share" not in latest:
        pass  # needs share count; left to the SEC-facts pull
    out = []
    for m in wanted:
        meta = S.METRIC_META.get(m, (m, True, ""))
        v = latest.get(m)
        out.append({"metric": m, "label": meta[0], "fmt": meta[2],
                    "higher_better": meta[1],
                    "value": v["value"] if v else None,
                    "text": v["text"] if v else None,
                    "asof": v["asof"] if v else None,
                    "missing": v is None})
    return {"ticker": ticker, "name": name, "sector": sec, "sector_label": S.label(sec),
            "metrics": out,
            "coverage": sum(1 for m in out if not m["missing"]) / max(len(out), 1)}

def fundamentals_matrix(c, market=None, extra=None):
    """Every stock down the page, every metric across it.

    Built by running the single-ticker view over each holding rather than querying the
    table directly, so derived metrics and the sector-specific labels stay identical
    between the two views — they would drift apart within a week otherwise.

    Metric sets differ by sector, so the union is sparse on purpose: a bank has no P/E
    column to fill and a REIT has no P/B. Columns are ordered by how many stocks actually
    carry them, which puts the comparable ones first.
    """
    br = _brokers(market)
    held = [r["ticker"] for r in c.execute(
        "SELECT ticker FROM positions WHERE quantity>0" + _ba(br) + " ORDER BY ticker", br)]
    assets = asset_types(c, market)
    tickers = [t for t in held
               if assets.get(t, "equity") == "equity" and S.sector_of(t) != "crypto"]
    for t in (extra or []):
        t = t.strip().upper()
        if t and t not in tickers:
            tickers.append(t)

    rows, seen = [], collections.Counter()
    meta = {}
    for t in tickers:
        f = fundamentals(c, t)
        vals = {}
        for m in f["metrics"]:
            meta.setdefault(m["metric"], {"metric": m["metric"], "label": m["label"],
                                          "fmt": m["fmt"],
                                          "higher_better": m["higher_better"]})
            if not m["missing"]:
                seen[m["metric"]] += 1
            vals[m["metric"]] = {"v": m["value"], "asof": m["asof"]}
        rows.append({"ticker": t, "name": f["name"], "sector": f["sector"],
                     "sector_label": f["sector_label"], "coverage": f["coverage"],
                     "held": t in held, "values": vals})
    cols = sorted(meta.values(), key=lambda m: (-seen[m["metric"]], m["label"]))
    for cmeta in cols:
        cmeta["n"] = seen[cmeta["metric"]]
    return {"columns": cols, "rows": rows, "n_held": len(held)}


def costs(c):
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM token_ledger ORDER BY id DESC LIMIT 200")]
    tot = c.execute("SELECT COALESCE(SUM(cost_usd),0) s, COALESCE(SUM(input_tokens),0) i,"
                    " COALESCE(SUM(output_tokens),0) o FROM token_ledger").fetchone()
    by_src = [dict(r) for r in c.execute(
        "SELECT source, COUNT(*) n, COALESCE(SUM(cost_usd),0) cost,"
        " COALESCE(SUM(input_tokens+output_tokens),0) tokens FROM token_ledger GROUP BY source")]
    return {"entries": rows, "total_cost": round(tot["s"], 6),
            "total_input": tot["i"], "total_output": tot["o"], "by_source": by_src}

def _history_per_broker(c, br):
    """Per broker: the newest trade on file, how old it is, and whether a sync can help.

    The distinction this exists to draw: where a broker's orders are fetched live, a gap
    in its history means the sync has not run. Where history arrives as an export, a gap
    means either that nothing was traded or that nothing has been exported since — and
    no amount of syncing will tell you which. Telling someone to run a sync for the
    second case sends them to a dead end.

    Which broker is which comes from the registry, so this says nothing about any
    particular broker and a user's own registered one is described on the same terms.
    """
    import brokers as B
    today = dt.date.today()
    out = []
    for b in br:
        d = c.execute("SELECT MAX(date) d FROM transactions WHERE broker=?",
                      (b,)).fetchone()["d"]
        rec = B.get(b)
        out.append({"broker": b, "label": rec["label"], "last_date": d,
                    "days": (today - dt.date.fromisoformat(d)).days if d else None,
                    "live": rec.get("history") == B.LIVE, "how": rec.get("how")})
    return sorted(out, key=lambda x: (x["days"] is None, -(x["days"] or 0)))


def health(c, market=None):
    br = _brokers(market)
    last = c.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 10").fetchone()
    runs = [dict(r) for r in c.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 10")]
    maxd = c.execute("SELECT MAX(date) d FROM transactions"
                     + _bw(br), br).fetchone()["d"]
    stale = (dt.date.today() - dt.date.fromisoformat(maxd)).days if maxd else None
    pa = price_asof(c, market)
    worst = max((x["days"] for x in pa if x["days"] is not None), default=None)
    # When the data was last FETCHED, which is the only thing "run a sync" can change.
    # The date of the last trade answers a different question — how long since you
    # traded — and a quiet month in a market is not a stale database.
    fetched = c.execute("SELECT MAX(asof) d FROM positions" + _bw(br), br).fetchone()["d"]
    newest_q = c.execute("SELECT MAX(date) d FROM quotes").fetchone()["d"]
    if newest_q and (not fetched or newest_q > fetched):
        fetched = newest_q
    fetch_stale = ((dt.date.today() - dt.date.fromisoformat(fetched)).days
                   if fetched else None)
    hist = _history_per_broker(c, br)
    return {"last_transaction_date": maxd, "days_stale": stale, "runs": runs,
            "prices": pa, "price_days_stale": worst,
            "fetched_asof": fetched, "fetch_days_stale": fetch_stale,
            "history": hist,
            # Only brokers a sync cannot backfill, and only when they are actually
            # behind the rest of the market's data.
            "history_needs_file": [h for h in hist if not h["live"] and h["days"]
                                   and fetch_stale is not None
                                   and h["days"] > fetch_stale + 2],
            "n_transactions": c.execute("SELECT COUNT(*) n FROM transactions"
                + _bw(br), br).fetchone()["n"],
            "n_positions": c.execute("SELECT COUNT(*) n FROM positions"
                + _bw(br), br).fetchone()["n"],
            "n_fundamentals": c.execute("SELECT COUNT(DISTINCT ticker) n FROM fundamentals").fetchone()["n"]}

if __name__ == "__main__":
    c = D.connect()
    rows, ov = results(c)
    print(f"overall XIRR {ov['xirr']*100:.2f}%  MV ${ov['market_value']:,.0f}  div ${ov['dividends']:,.2f}")
    print("tickers:", len(rows))
    bp = buy_program(c, 30)
    print(f"buy program: ${bp['per_day']}/day over {bp['days']} days, {len(bp['tickers'])} tickers")
    print("dividends total:", dividends(c)["total"])
    a = allocation(c); print("top10:", f"{a['concentration']['top10']*100:.1f}%", "tail:", a["tail"]["count"])


def stock(c, ticker, market=None, fetch=True):
    """Everything the stock page shows for one ticker: price history, your trades on it,
    and your position.

    Trades are moved onto the same footing as the chart. Yahoo's closes are split-adjusted
    all the way back, while a trade keeps the quantity and price it had on the day, so a
    pre-split purchase would sit far above the line. Confirmed splits (config.json) are
    applied to each trade dated before them: price divided, quantity multiplied, the money
    unchanged. An unconfirmed split leaves its trades off the line, which is the honest
    signal that one is missing.
    """
    import history as H
    status, why = H.refresh(c, ticker, market) if fetch else ("cached", None)
    ser = H.series(c, ticker)

    rows, _ = results(c, market=market)
    pos = next((r for r in rows if r["ticker"] == ticker), None)
    marks = _positions(c, market)
    live = marks.get(ticker)
    asof = c.execute("SELECT asof FROM positions WHERE ticker=?", (ticker,)).fetchone()
    # The broker's or AMFI's latest price can be a day ahead of the history source.
    # Not when it merely repeats the last close: a weekend sync re-reports Friday's price
    # under Saturday's date, which would read as a day with no change.
    if live and live.price and asof and asof["asof"] and (
            not ser or (asof["asof"] > ser[-1][0] and abs(live.price - ser[-1][1]) > 1e-9)):
        ser.append([asof["asof"], live.price])

    sp = CFG.splits().get(ticker.upper(), [])
    br = _brokers(market)
    trades = []
    for r in c.execute("SELECT date,type,quantity,price,amount FROM transactions"
                       " WHERE ticker=?" + _ba(br) + " ORDER BY date,id", (ticker, *br)):
        f = 1.0
        for s in sp:
            if s["date"] > r["date"]:
                f *= s["ratio"]
        q, p = r["quantity"] or 0.0, r["price"] or 0.0
        amt = r["amount"] if r["amount"] is not None else q * p
        trades.append({"date": r["date"], "type": r["type"], "quantity": q * f,
                       "price": (p / f) if p else None, "amount": abs(amt),
                       "split_factor": f if f != 1 else None})
    asset = (pos or {}).get("asset") or asset_types(c, market).get(ticker, "equity")
    return {"ticker": ticker, "name": company_names(c).get(ticker) or (pos or {}).get("name"),
            "asset": asset, "market": market,
            "sector_label": (pos or {}).get("sector_label"),
            "series": ser, "source": H.source(c, ticker), "fund": H.fund_meta(c, ticker),
            "history_status": status, "history_note": why,
            "trades": trades, "position": pos}
