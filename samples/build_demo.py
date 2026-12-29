#!/usr/bin/env python3
"""Build samples/demo.db — a small, entirely invented portfolio.

Kept as a script rather than a checked-in binary nobody can audit: you can read exactly
what goes in, and rebuild it after a schema change with one command.

Every company, ticker, quantity, price and company figure is invented. No real security is
named, so nobody can mistake the sample for a view on one, or for what its owner holds. The
figures are round on purpose: the US side is worth exactly $1,000,000 and
the India side exactly 5,00,00,000 rupees. Someone looking over a shoulder should see at once
that these are sample figures, not take them for the owner's or for a scaled copy of them.
main() refuses to build if the totals drift.

It covers both markets and, deliberately, the awkward cases that make this app's numbers
worth reading — a position sold and bought back, a stock renamed mid-history, a mutual
fund with no order history, and shares from a demerger that cost nothing. A demo where
everything is tidy would teach the wrong lesson.

    python3 samples/build_demo.py
"""
import datetime as dt, json, math, os, random, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
OUT = os.path.join(ROOT, "samples", "demo.db")

# Dates are days before the build. `app/samples.py load` then moves every date forward by
# the age of the file, so the demo is as fresh on the day you install it as on the day it
# was built, however long it sat in git.
# (days ago, ticker, type, qty, price)
US = [
    (1996, "PHONECO", "buy", 300, 100), (1857, "PHONECO", "buy", 200, 120),
    (1541, "PHONECO", "buy", 200, 150), (571,  "PHONECO", "sell", 200, 180),
    (2185, "CHIPCO", "buy", 2000, 50), (1197, "CHIPCO", "sell", 2000, 40),
    (1037, "CHIPCO", "buy", 1000, 40),                       # re-entered after selling out
    (1919, "CLOUDCO", "buy", 300, 250),
    (1688, "BIGFUND",  "buy", 300, 400), (1150, "BIGFUND", "buy", 100, 420),
    (250,  "SHOPCO", "buy", 50, 800),  (120, "SHOPCO", "buy", 30, 900),       # opened this year
    (26,   "SHOPCO", "buy", 20, 950),  (1,   "BIGFUND",  "buy", 40, 500),       # keeps it fresh
    *[(n, "BIGFUND", "buy", 5, 500 - 10 * (n // 21)) for n in range(8, 92, 7)],  # weekly buys
    (1620, "BANKCO",  "buy", 200, 100), (420, "BANKCO", "buy", 100, 150),
    (980,  "OLDCHIP", "buy", 600, 40),  (610, "OLDCHIP", "buy", 400, 30),       # held at a loss
    (760,  "RENTCO",    "buy", 1000, 60), (1340, "GOLDCO", "buy", 200, 200),
    (900,  "PILLCO",  "buy", 1000, 30), (300, "PILLCO",  "sell", 1000, 25),     # closed at a loss
]
US_DIV = [(1660, "PHONECO", 100), (1295, "PHONECO", 100), (571, "CLOUDCO", 200)] + [
    (n, "BIGFUND", 600) for n in range(40, 1100, 91)] + [
    (n, "CLOUDCO", 200) for n in range(25, 560, 91)] + [
    (n, "RENTCO", 250) for n in range(12, 750, 30)] + [
    (n, "BANKCO", 300) for n in range(60, 1600, 91)]
# Coins and a fund at a second broker, so neither market is one asset from one place.
CRYPTO = [(1450, "DEMOCOIN", "buy", 1, 30000), (640, "DEMOCOIN", "buy", 0.5, 60000),
          (210, "DEMOCOIN", "sell", 0.5, 90000), (330, "TESTCOIN", "buy", 5, 4000)]
SIP = [(n, "PM0000001", "buy", 1000, 200 - 10 * (n // 120)) for n in range(15, 1200, 30)]
# India: an equity renamed mid-history, one still held, and an ETF sold at a loss.
IN = [
    (1612, "FOODOLD", "buy", 20000, 60),   # renamed to FOODNEW below
    (1381, "FOODOLD", "buy", 10000, 80),
    (1085, "FOODNEW", "sell", 10000, 200),
    (1903, "CEMENTCO", "buy", 400, 6000),
    (1483, "CEMENTCO", "buy", 200, 7000),
    (957,  "CEMENTCO", "sell", 200, 9000),
    (2038, "GOLDETF", "buy", 5000, 50),
    (1556, "GOLDETF", "sell", 5000, 40),
    (1290, "CODECO", "buy", 3000, 1200), (505, "CODECO", "buy", 1000, 1400),
    (1120, "LENDCO", "buy", 3000, 1500), (240, "LENDCO", "buy", 1000, 1800),
    (870,  "PAINTCO", "buy", 1500, 3000), (430, "PAINTCO", "buy", 500, 2800),  # at a loss
    (1410, "TEACO", "buy", 10000, 250),
    (190,  "GRIDCO", "buy", 8000, 300),   # opened this year, still held
    (95,   "GRIDCO", "buy", 2000, 350),
    (2,    "CEMENTCO", "buy", 100, 10000),     # recent, so the demo never reads as stale
]
TOTALS = {"USD": 1_000_000, "INR": 50_000_000}     # what POSITIONS must add up to
# (ticker, qty, price, asset, broker, currency, exchange, average cost)
POSITIONS = [
    ("PHONECO", 500, 200, "equity", "robinhood", "USD", None, 128),
    ("CHIPCO", 1000, 100, "equity", "robinhood", "USD", None, 40),
    ("CLOUDCO", 300, 500, "equity", "robinhood", "USD", None, 250),
    ("BIGFUND", 500, 500, "equity", "robinhood", "USD", None, 420),
    ("SHOPCO", 100, 1000, "equity", "robinhood", "USD", None, 860),
    ("BANKCO", 300, 200, "equity", "robinhood", "USD", None, 120),
    ("OLDCHIP", 1000, 20, "equity", "robinhood", "USD", None, 36),
    ("RENTCO", 1000, 50, "equity", "robinhood", "USD", None, 60),
    ("GOLDCO", 200, 300, "equity", "robinhood", "USD", None, 200),
    ("DEMOCOIN", 1, 100000, "crypto", "robinhood", "USD", None, 45000),
    ("TESTCOIN", 5, 2000, "crypto", "robinhood", "USD", None, 4000),
    ("FOODNEW", 20000, 250, "equity", "zerodha", "INR", "NSE", 70),
    ("CEMENTCO", 500, 10000, "equity", "zerodha", "INR", "NSE", 7200),
    ("CODECO", 4000, 1500, "equity", "zerodha", "INR", "NSE", 1250),
    ("LENDCO", 4000, 2000, "equity", "zerodha", "INR", "NSE", 1575),
    ("PAINTCO", 2000, 2500, "equity", "zerodha", "INR", "NSE", 2950),
    ("TEACO", 10000, 400, "equity", "zerodha", "INR", "NSE", 250),
    ("PM0000001", 40000, 200, "mf", "paytm", "INR", "MF", 155),
    ("GRIDCO", 10000, 400, "equity", "zerodha", "INR", "NSE", 310),
    ("INF000D00001", 40000, 100, "mf", "zerodha", "INR", "MF", 70),   # no order history
    ("HOTELCO", 5000, 200, "equity", "zerodha", "INR", "NSE", 50),  # demerger, no cost
]
# Holdings whose position must NOT be derived from transactions, because their
# inconsistency is the thing being demonstrated.
DERIVE_EXEMPT = {
    "INF000D00001",   # a fund: holdings reported, no order history — like Zerodha MF
    "HOTELCO",   # demerged shares: allotted, never bought
    "FOODNEW",    # renamed ticker: its purchases sit under FOODOLD until you add an alias
}

NAMES = {"PHONECO": "Demo Phone Company", "CHIPCO": "Demo Chip Company",
         "CLOUDCO": "Demo Cloud Company", "BIGFUND": "Demo 500 Index ETF",
         "SHOPCO": "Demo Warehouse Stores", "BANKCO": "Demo Bank Corporation",
         "OLDCHIP": "Demo Legacy Chips", "RENTCO": "Demo Property Trust",
         "GOLDCO": "Demo Gold Shares", "DEMOCOIN": "Demo Coin", "TESTCOIN": "Test Coin",
         "PILLCO": "Demo Pharma Company", "SODACO": "Demo Soda Company",
         "FOODOLD": "Demo Food Delivery (old name)", "FOODNEW": "Demo Food Delivery Limited",
         "CEMENTCO": "Demo Cement Limited", "GOLDETF": "Demo Gold ETF",
         "CODECO": "Demo Software Services Limited", "LENDCO": "Demo Lending Bank Limited",
         "PAINTCO": "Demo Paints Limited", "TEACO": "Demo Tea Limited",
         "HOTELCO": "Demo Hotels Limited", "TRUSTCO": "Demo Trust Bank Limited",
         "GRIDCO": "Demo Power Limited",
         "INF000D00001": "Demo Flexi Cap Fund - Direct Growth",
         "PM0000001": "Demo Index Fund - Direct Growth"}
FUNDAMENTALS = [("BIGFUND", "dividend_yield", 0.0121), ("BIGFUND", "expense_ratio", 0.0003),
                ("GOLDCO", "expense_ratio", 0.0040), ("RENTCO", "price_to_ffo", 13.4),
                ("RENTCO", "dividend_yield", 0.0572), ("RENTCO", "debt_to_ebitda", 5.4),
                ("INF000D00001", "expense_ratio", 0.0063), ("PM0000001", "expense_ratio", 0.0020)]

# Invented company figures, four yearly EPS each, oldest first. Everything the screens
# need is derived from these in one place, so a P/E always agrees with its price and EPS.
# ticker: (EPS by year, debt/equity, net margin, gross margin, revenue growth, ROE,
#          dividend yield, shares outstanding, capex as a share of operating cash flow)
COMPANIES = {
    "PHONECO": ((5, 6, 7, 8), 1.42, 0.262, 0.462, 0.071, 1.38, 0.0044, 15.1e9, 0.11),
    "CHIPCO": ((1, 1.5, 2, 2.5), 0.09, 0.531, 0.751, 0.382, 0.92, 0.0003, 24.4e9, 0.09),
    "CLOUDCO": ((14, 16, 18, 20), 0.18, 0.358, 0.679, 0.148, 0.33, 0.0068, 7.43e9, 0.38),
    "SHOPCO": ((14, 16, 18, 20), 0.21, 0.029, 0.127, 0.081, 0.31, 0.0054, 0.444e9, 0.45),
    "SODACO": ((11, 10.8, 10.4, 10), 2.10, 0.101, 0.551, 0.012, 0.49, 0.0385, 1.37e9, 0.42),
    "BANKCO": ((10, 12, 14, 16), None, 0.312, None, 0.064, 0.16, 0.0205, 2.8e9, 0.05),
    # Losing money: no P/E, and most rules have nothing to work on.
    "OLDCHIP": ((2, 0.5, -1, -0.5), 0.47, -0.048, 0.334, -0.021, -0.026, None, 4.3e9, 1.60),
    "FOODNEW": ((1, 2, 3, 4), 0.08, 0.044, 0.312, 0.420, 0.09, None, 9.1e9, 0.40),
    "CODECO": ((45, 50, 55, 60), 0.09, 0.166, 0.303, 0.061, 0.29, 0.027, 4.1e9, 0.08),
    "LENDCO": ((80, 90, 100, 110), None, 0.224, None, 0.102, 0.15, 0.012, 7.6e9, 0.05),
    "PAINTCO": ((45, 60, 50, 40), 0.12, 0.112, 0.424, -0.031, 0.21, 0.010, 9.6e8, 0.35),
    "TEACO": ((14, 16, 18, 20), 0.01, 0.268, 0.571, 0.074, 0.28, 0.034, 1.25e10, 0.11),
    "CEMENTCO": ((250, 300, 350, 400), 0.22, 0.121, 0.384, 0.143, 0.19, 0.007, 2.9e8, 0.48),
    "GRIDCO": ((6, 7, 8.5, 10), 0.34, 0.114, 0.297, 0.183, 0.17, 0.006, 8.8e8, 0.62),
    "TRUSTCO": ((70, 80, 90, 100), None, 0.214, None, 0.112, 0.16, 0.001, 3.1e9, 0.05),
}
# HOTELCO and RENTCO are left out on purpose: one newly listed and one a property trust,
# so the screens cannot judge them.

# Followed but not owned, so the Research, Neff and Lynch lists show both kinds.
WATCHED = {"SODACO": ("us", 150), "TRUSTCO": ("in", 1000)}

# Days until the next results: (days, estimated).
RESULTS = {"SHOPCO": (12, False), "CLOUDCO": (26, True), "PHONECO": (33, True), "CHIPCO": (54, True),
           "SODACO": (40, True), "CEMENTCO": (18, True), "GRIDCO": (24, True), "FOODNEW": (47, True), "BANKCO": (15, False),
           "CODECO": (9, False), "LENDCO": (21, True)}

THESIS = [
    ("us", "CLOUDCO", {"why": "Cloud revenue renews every year, and customers rarely leave.",
                    "wrong": "Cloud growth under 15% for two quarters running.",
                    "buy_below": 450, "sell_above": 650, "sell_below": 400}, 45),
    ("us", "SHOPCO", {"why": "Members pay up front, and nine in ten renew.",
                    "wrong": "Renewals below 88%, or a fee rise that costs members.",
                    "buy_below": 900}, -3),
    ("in", "GRIDCO", {"why": "A full order book, and little debt to carry it.",
                       "wrong": "The cost pass-through is refused.",
                       "buy_below": 350, "sell_above": 500}, 30),
]
DECISIONS = [                                   # (days ago, market, ticker, action, reason)
    (250, "us", "SHOPCO", "bought", "Started small. The price is high, so I am spreading it out."),
    (120, "us", "SHOPCO", "added", "Renewal rate held up. Adding on schedule."),
    (64, "us", "CHIPCO", "held", "Growth is slowing from a very high rate. Waiting for one more quarter."),
    (21, "us", "SODACO", "passed", "Cheap for a reason: earnings have shrunk three years in a row."),
    (95, "in", "GRIDCO", "added", "Order win announced. Adding a little, not a lot."),
]
PLAN = {"us": {"BIGFUND": 35, "CLOUDCO": 15, "PHONECO": 12, "SHOPCO": 12, "BANKCO": 10, "GOLDCO": 6, "DEMOCOIN": 5},
        "in": {"CEMENTCO": 15, "CODECO": 15, "LENDCO": 15, "PM0000001": 25}}
# Regular investing. PILLCO was sold in full, so it stands for a ticker not held today.
INVEST = {"us": {"BIGFUND": {"amount": 2000, "times": 2, "day": 1}, "CLOUDCO": {"amount": 500, "day": 5},
                 "GOLDCO": {"amount": 300, "times": 4}, "PILLCO": {"amount": 200, "day": 15}},
          "in": {"PM0000001": {"amount": 100000, "times": 2, "day": 5}, "CODECO": {"amount": 50000, "day": 10}}}
LIMITS = {"us": {"max_weight": 0.25, "max_fall": 0.20}, "in": {"max_weight": 0.35, "max_fall": 0.25}}
BENCHMARK = {"us": {"pe": 24.0, "yield": 0.013, "growth": 0.08, "label": "Demo US market"},
             "in": {"pe": 22.5, "yield": 0.012, "growth": 0.11, "label": "Demo India market"}}
FUND_TOP = [["CHIPCO", "Demo Chip Company", 0.071], ["CLOUDCO", "Demo Cloud Company", 0.064],
            ["PHONECO", "Demo Phone Company", 0.058], ["SHOPCO", "Demo Warehouse Stores", 0.009]]


# What the Sync & cost tab lists: (days ago, operation, source, model, in, out, cost, agreed, note)
LEDGER = [(1, "sync_ingest", "local", None, 0, 0, 0, 0, "3 rows"),
          (2, "backup", "local", None, 0, 0, 0, 0, "invented for the demo"),
          (8, "daily_sync", "claude_code", None, 18400, 2100, 0, 0, None),
          (30, "analysis:GRIDCO", "claude_api", "claude-haiku-4-5-20251001", 212000, 31000, 0.367, 1,
           "invented for the demo")]


def closes(ticker, anchors, today):
    """An invented price path through every trade price and today's mark.

    Weekly until about a year and a half ago and daily after that: enough for the chart
    and the 200-day average without shipping a large file. Seeded on the ticker, so two
    builds on the same day are identical.
    """
    rnd, pts = random.Random(ticker), sorted(dict(anchors).items(), reverse=True)
    if pts[0][0] < 420:                         # give a recent purchase some past
        pts.insert(0, (420, pts[0][1] * 0.86))
    out = []
    for (a, pa), (b, pb) in zip(pts, pts[1:]):
        for n in range(a, b, -1):
            day = today - dt.timedelta(days=n)
            if day.weekday() > 4 or (n > 550 and day.weekday() != 4):
                continue
            f = (a - n) / (a - b)
            # One fund is always cheaper late in the month, so the demo has a clear pattern.
            dip = 0.03 if ticker == "BIGFUND" and 18 <= day.day <= 24 else 0.0
            wobble = (rnd.gauss(0, 0.008) + 0.045 * math.sin(n / 17.0 + len(ticker))) \
                * math.sqrt(max(0.0, 4 * f * (1 - f)))
            out.append((ticker, day.isoformat(),
                        round(math.exp(math.log(pa) * (1 - f) + math.log(pb) * f + wobble - dip), 2)))
    out.append((ticker, today.isoformat(), pts[-1][1]))
    return out


def fill_screens(c, today):
    """Everything the Research, Lynch, Neff, Intrinsic value and Plan tabs read."""
    import checklist as K, invest as I, neff as N, plan as P, thesis as T
    iso = lambda n: (today - dt.timedelta(days=n)).isoformat()
    now = today.isoformat()
    price = {p[0]: p[1] for p in ((r["ticker"], r["price"]) for r in
                                  c.execute("SELECT ticker, price FROM positions"))}
    price.update({t: px for t, (_, px) in WATCHED.items()})
    rows = []
    for t, (eps, de, nm, gm, rg, roe, dy, shares, capex) in COMPANIES.items():
        revenue = eps[-1] * shares / nm
        one = {"pe": price[t] / eps[-1] if eps[-1] > 0 else None, "pb": price[t] / (eps[-1] / roe), "market_cap": price[t] * shares,
               "net_margin": nm, "gross_margin": gm, "operating_margin": nm * 1.25,
               "revenue_growth": rg, "roe": roe, "dividend_yield": dy, "debt_to_equity": de,
               "revenue": revenue, "fcf_margin": nm * 1.3 * (1 - capex)}
        rows += [(t, now, m, v) for m, v in one.items() if v is not None]
        for back, e in zip((1275, 910, 545, 180), eps):
            ocf = 1.3 * e * shares
            rows += [(t, iso(back), m, v) for m, v in (
                ("eps_diluted", e), ("shares_diluted", shares), ("operating_cash_flow", ocf),
                ("capex", ocf * capex), ("pretax_income", 1.22 * e * shares),
                ("depreciation_amortisation", 0.2 * e * shares))]
    c.executemany("INSERT OR REPLACE INTO fundamentals(ticker,asof,metric,value,source)"
                  " VALUES(?,?,?,?,'demo')", rows)
    for t, (n, est) in RESULTS.items():
        c.execute("INSERT INTO fundamentals(ticker,asof,metric,text_value,source) VALUES(?,?,"
                  "'next_earnings',?,'demo')", (t, now, iso(-n)))
        c.execute("INSERT INTO fundamentals(ticker,asof,metric,value,source) VALUES(?,?,"
                  "'next_earnings_est',?,'demo')", (t, now, float(est)))
    c.execute("INSERT INTO fundamentals(ticker,asof,metric,text_value,source) VALUES('TRUSTCO',"
              "?,'yahoo_sector','Financial Services','demo')", (now,))

    anchors = {}
    for r in c.execute("SELECT date,ticker,price FROM transactions WHERE type IN ('buy','sell')"):
        anchors.setdefault(r["ticker"], {})[(today - dt.date.fromisoformat(r["date"])).days] = r["price"]
    for t, px in price.items():
        anchors.setdefault(t, {(700): px * 0.9, 330: px * 1.08})[0] = px
    for t in price:
        c.executemany("INSERT OR REPLACE INTO price_history VALUES(?,?,?)", closes(t, anchors[t], today))
        c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (f"ph_source:{t}", "invented for the demo"))
        fund = t == "BIGFUND"
        c.execute("INSERT INTO fund_profile VALUES(?,?,?,?,?,?,?,NULL,?)",
                  (t, t, "Exchange Traded Fund" if fund else None, "Large Blend" if fund else None,
                   "Demo Funds" if fund else None, 0.0003 if fund else None,
                   json.dumps(FUND_TOP if fund else []), now))
    for t, (mk, _) in WATCHED.items():
        c.execute("INSERT INTO screen_inputs(screen,market,ticker,field,value,updated_at)"
                  " VALUES('watch',?,?,'added',1,?)", (mk, t, now))
    c.commit()

    for mk in ("us", "in"):
        N.save(c, mk, "", {**BENCHMARK[mk], "asof": now})
        P.save_targets(c, mk, PLAN[mk])
        K.save_limits(c, mk, LIMITS[mk])
        for t, f in INVEST[mk].items():
            err = I.save_row(c, mk, t, f)
            assert not err, err
    for mk, t, f, review in THESIS:
        err = T.save(c, mk, t, {**f, "review": iso(-review)})
        assert not err, err
    for n, mk, t, action, why in DECISIONS:
        err = T.log(c, mk, t, action, why, date=iso(n))
        assert not err, err



# Sections of the fabricated report, in the shape app/analysis.py stores them: `ta:<kind>`
# rows in ai_notes. Written to exercise the renderer — the verdict strip reads Rating,
# Confidence and Horizon out of the decision section; the markdown pipeline handles the
# table, the numbered points and the bold labels — without asserting anything about a real
# security. Demo Power Limited does not exist.
REPORT = [
    ("ta:decision", """
**Rating**: Hold
**Confidence**: Medium
**Horizon**: 12 months

**Executive Summary**: Demo Power Limited has re-rated sharply since the position was
opened and now trades above the range this analysis considers supportable. The operating story is intact; the price already reflects it. Holding is reasonable. Adding at these levels is not, on the evidence below.

This is a fabricated report about a company that does not exist. It ships with the demo so the Research tab has something to render, and so you can see the shape of the output before spending anything to generate a real one.
"""),
    ("ta:fundamentals", """
**What the numbers say**

| Metric | Demo Power | Sector median | Read |
|---|---|---|---|
| P/E | 40.0x | 24.2x | Expensive |
| P/B | 6.8x | 3.1x | Expensive |
| Net margin | 11.4% | 8.9% | Better than peers |
| Revenue growth (YoY) | 18.3% | 9.7% | Clearly better |
| Debt / equity | 0.34x | 0.71x | Conservative |

The premium is real and partly earned: margins and growth both beat the sector, and the balance sheet carries less debt than most of it. The question is not whether the business is better. It is whether it is 65% better, which is what the multiple is asking.
"""),
    ("ta:market", """
**Price behaviour**

1) The stock is up roughly 15% against an entry three months ago, against a sector that
is flat over the same window.
2) Volume on up-days has been running well above the trailing average, which usually
means the move is being bought rather than drifting.
3) It sits near the top of its 52-week range, so there is no technical support close
beneath the current price.

None of this says anything about value. It says the market has already noticed.
"""),
    ("ta:news", """
**Recent developments**

- A large order win was announced during the quarter, which accounts for much of the
re-rating.
- Management guided margins slightly higher for the coming year.
- An input-cost pass-through remains unresolved and is the clearest near-term risk.

Order wins are lumpy. One of them is not a trend, and the guidance assumes the cost pass-through lands.
"""),
    ("ta:bull", """
**The case for holding on**

The order book gives visibility that most of the sector does not have, and the balance sheet means growth does not need financing. If margins hold at the guided level, today's multiple compresses on its own within two years without the price falling.
"""),
    ("ta:bear", """
**The case against adding**

At 40x the multiple assumes the guidance lands and the order book converts. Both are plausible; neither is certain. A single missed quarter re-rates a stock priced like this much harder than one priced at the sector median, and there is no technical support nearby to slow it.
"""),
    ("ta:risk_neutral", """
**Where the two meet**

Both cases agree on the business and disagree only on the price. That is the honest summary, and it is why the rating is Hold rather than Buy or Sell: the position is worth keeping, and the entry price for new money is worse than the one already paid.

**Position sizing**: this holding is a small share of the portfolio. Nothing here argues
for changing that in either direction.
"""),
    ("ta:plain", """
**In plain English**

You own this. It has gone up a lot, quickly.

The company is genuinely doing well — it grows faster than its competitors, keeps more of each rupee it earns, and does not owe much. That part is not in doubt.

The catch is the price. You are paying about 40 times yearly profits, where similar companies cost about 24 times. You are paying up front for growth that has not happened yet. If it happens, fine. If one quarter disappoints, a stock priced this way falls further than a cheaper one would.

So: keeping what you have is sensible. Buying more at this price is a different decision from the one you made when you bought it, and this analysis does not support it.

*Fabricated example. Demo Power Limited is not a real company.*
"""),
]


def main():
    for cur, want in TOTALS.items():
        got = sum(p[1] * p[2] for p in POSITIONS if p[5] == cur)
        assert got == want, f"{cur} holdings add up to {got:,}, not {want:,}"
    if os.path.exists(OUT):
        os.remove(OUT)
    import config as CFG, db as D
    # Whoever builds this may have a config.json. Only the shipped example may shape it.
    CFG._cache = json.load(open(CFG.EXAMPLE))
    D.DB_PATH = OUT
    c = D.init()
    today = dt.date.today().isoformat()

    def tx(oid, date, tick, typ, qty, px, asset, broker, cur, agent="user"):
        amt = -qty * px if typ == "buy" else qty * px
        c.execute("INSERT OR IGNORE INTO transactions(order_id,date,ticker,type,quantity,"
                  "price,amount,fees,asset,agent,broker,currency)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (oid, date, tick, typ, qty, px, amt, 0.0, asset, agent, broker, cur))

    ago = lambda n: (dt.date.today() - dt.timedelta(days=n)).isoformat()
    for i, (n, t, ty, q, p) in enumerate(US):
        tx(f"demo-us-{i}", ago(n), t, ty, q, p, "equity", "robinhood", "USD", "recurring")
    for i, (n, t, amt) in enumerate(US_DIV):
        c.execute("INSERT OR IGNORE INTO transactions(order_id,date,ticker,type,amount,"
                  "fees,asset,agent,broker,currency) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (f"demo-div-{i}", ago(n), t, "dividend", amt, 0.0, "equity", "drip",
                   "robinhood", "USD"))
    for i, (n, t, ty, q, p) in enumerate(IN):
        tx(f"demo-in-{i}", ago(n), t, ty, q, p, "equity", "zerodha", "INR")
    for i, (n, t, ty, q, p) in enumerate(CRYPTO):
        tx(f"demo-cr-{i}", ago(n), t, ty, q, p, "crypto", "robinhood", "USD")
    for i, (n, t, ty, q, p) in enumerate(SIP):
        tx(f"demo-sip-{i}", ago(n), t, ty, q, p, "mf", "paytm", "INR")
    for n, op, src, model, tin, tout, cost, agreed, note in LEDGER:
        c.execute("INSERT INTO token_ledger(ts,operation,source,model,input_tokens,output_tokens,"
                  "cost_usd,consented,note) VALUES(?,?,?,?,?,?,?,?,?)",
                  (f"{ago(n)}T08:30:00", op, src, model, tin, tout, cost, agreed, note))

    # Derive share count and average cost from the transactions rather than repeating
    # them here. Hardcoding both let the two drift apart the moment a trade was added:
    # three holdings ended up claiming quantities their own history did not support,
    # which is a bug this app is supposed to *detect*, not ship.
    #
    # DERIVE_EXEMPT keeps the two cases that are deliberately inconsistent: holdings with
    # no order history at all, and the renamed ticker whose buys sit under the old symbol.
    lots = {}
    for r in c.execute("SELECT ticker,type,quantity,price FROM transactions"
                       " WHERE type IN ('buy','sell') ORDER BY date,id"):
        q = lots.setdefault(r["ticker"], [])
        if r["type"] == "buy":
            q.append([r["quantity"], r["price"]])
        else:                                   # FIFO, as the trade log does
            need = r["quantity"]
            while need > 1e-9 and q:
                take = min(need, q[0][0])
                q[0][0] -= take
                need -= take
                if q[0][0] <= 1e-9:
                    q.pop(0)

    for tick, qty, px, asset, broker, cur, exch, avg in POSITIONS:
        if tick not in DERIVE_EXEMPT and tick in lots:
            held = sum(l[0] for l in lots[tick])
            cost = sum(l[0] * l[1] for l in lots[tick])
            if held > 1e-9:
                assert abs(held - qty) < 1e-9, f"{tick}: trades leave {held:g}, not {qty:g}"
                avg = round(cost / held, 4)
        c.execute("INSERT OR REPLACE INTO positions(ticker,quantity,price,asset,asof,"
                  "broker,currency,exchange,avg_cost) VALUES(?,?,?,?,?,?,?,?,?)",
                  (tick, qty, px, asset, today, broker, cur, exch, avg))
    for tick, name in NAMES.items():
        c.execute("INSERT OR REPLACE INTO fundamentals(ticker,asof,metric,value,text_value)"
                  " VALUES(?,?,?,NULL,?)", (tick, today, "name", name))
    for tick, metric, val in FUNDAMENTALS:
        c.execute("INSERT OR REPLACE INTO fundamentals(ticker,asof,metric,value,text_value)"
                  " VALUES(?,?,?,?,NULL)", (tick, today, metric, val))

    c.commit()
    fill_screens(c, dt.date.today())

    # A fabricated report, written by hand, on a company that does not exist.
    #
    # This used to copy a real TradingAgents run out of whatever portfolio.db happened to
    # be sitting next to it. That was wrong twice over: it published a dated model rating
    # on a named public company, and it meant nobody else could rebuild the demo — clone
    # the repo, run this script, and you got a demo with no report at all.
    n_notes = 0
    for kind, body in REPORT:
        c.execute("INSERT INTO ai_notes(ticker,created_at,kind,content,source)"
                  " VALUES(?,?,?,?,?)",
                  ("GRIDCO", f"{today}T09:00:00", kind, body.strip(),
                   "demo/sample-report"))
        n_notes += 1

    c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('demo','1')")
    c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('demo_built',?)", (today,))
    c.commit()
    c.execute("VACUUM")
    # Ship it in rollback-journal mode, not WAL. A WAL database grows -wal and -shm
    # sidecars the moment anyone reads it, which would litter a clean checkout with
    # untracked files the leak guard then refuses. The live database still uses WAL.
    c.execute("PRAGMA journal_mode=DELETE")
    n_t = c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    n_p = c.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
    c.close()
    print(f"built {OUT}")
    print(f"  {n_t} transactions, {n_p} positions, {n_notes} research sections, "
          f"{os.path.getsize(OUT)/1024:.0f} KB")


if __name__ == "__main__":
    main()
