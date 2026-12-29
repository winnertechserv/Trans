# SPDX-License-Identifier: Apache-2.0
"""The three Lynch tests, the shared watchlist, and the gap-filling fetch.

What matters most: a missing figure never counts as a fail, a fetch never replaces a
figure already on file for a holding, and a watched symbol can never overwrite the
prices of a holding in the other market. No network.
"""
import unittest
from tests.fixtures import TempDB, ago

import figures as F, lynch as L, neff as N, watch as W


def fact(db, t, metric, value, asof=None, source="yahoo", text=None):
    db.conn.execute("INSERT OR REPLACE INTO fundamentals(ticker,asof,metric,value,text_value,"
                    "source) VALUES(?,?,?,?,?,?)", (t, asof or ago(10), metric, value, text, source))
    db.conn.commit()


def eps(db, t, *vals, source="sec"):
    for i, v in enumerate(vals):
        fact(db, t, "eps_diluted", v, f"{2025 - len(vals) + i + 1}-12-31", source)


def ser(*vals):
    return [{"asof": f"20{20 + i}-12-31", "value": v} for i, v in enumerate(vals)]


def judge(price=100.0, e=10.0, s=(5, 6, 7.2), typed=None, debt=0.2, neg=False, lender=False, d=None):
    rules, g, peg, pe = L.judge(price, e, ser(*s), typed, debt, neg, lender, d or L.DIALS)
    return {r["key"]: r["state"] for r in rules}, g, peg, L.verdict(rules)


def reply(t, kind="EQUITY", rows=()):
    return {"info": {t: {"symbol": t, "quote_type": kind, "name": t + " Inc"}},
            "rows": [{"ticker": t, **r} for r in rows], "problems": {}}


def adder(db, t, market="us", got=None, kind="EQUITY", rows=()):
    got = got or reply(t.upper(), kind, rows)
    return W.add(db.conn, market, t, fetch=lambda *a, **k: got,
                 history=lambda *a, **k: ("fetched", None))


class Rules(unittest.TestCase):
    def test_worked_example(self):
        st, g, peg, v = judge()          # 20% growth, P/E 10
        self.assertAlmostEqual(g, 0.2)
        self.assertAlmostEqual(peg, 0.5)
        self.assertEqual(set(st.values()), {"pass"})
        self.assertTrue(v["clean"])

    def test_bands(self):
        self.assertEqual(judge(typed=0.05)[0]["growth"], "watch")
        self.assertEqual(judge(typed=0.40)[0]["growth"], "watch")
        self.assertEqual(judge(typed=-0.01)[0]["growth"], "fail")
        self.assertEqual(judge(price=300, typed=0.2)[0]["peg"], "watch")
        self.assertEqual(judge(price=500, typed=0.2)[0]["peg"], "fail")
        self.assertEqual(judge(debt=0.6)[0]["debt"], "watch")
        self.assertEqual(judge(debt=1.2)[0]["debt"], "fail")

    def test_missing_is_not_a_fail(self):
        st, _, _, v = judge(price=None, e=None, s=(), debt=None)
        self.assertEqual(set(st.values()), {"unjudged"})
        self.assertEqual((v["judged"], v["failed"]), (0, 0))
        self.assertFalse(v["clean"])

    def test_two_years_is_not_a_trend(self):
        self.assertEqual(judge(s=(5, 10))[0]["growth"], "unjudged")

    def test_a_loss_fails_growth_and_has_no_peg(self):
        st = judge(e=-1.0, s=(3, 2, -1))[0]
        self.assertEqual((st["growth"], st["peg"]), ("fail", "unjudged"))

    def test_growth_counts_time_not_figures(self):
        s = [{"asof": a, "value": v} for a, v in (("2021-12-31", 10), ("2022-12-31", 11), ("2025-12-31", 14.641))]
        self.assertAlmostEqual(L.yearly_rate(s), 0.1, places=5)

    def test_loss_to_profit_has_no_rate(self):
        self.assertEqual(judge(s=(-1, 2, 3))[0]["growth"], "unjudged")

    def test_derived_growth_is_capped_in_the_peg_and_typed_is_not(self):
        self.assertAlmostEqual(judge(s=(1, 3, 9))[2], 10 / 25)
        self.assertAlmostEqual(judge(typed=0.5)[2], 10 / 50)

    def test_lender_and_negative_equity(self):
        st, _, _, v = judge(lender=True, debt=8.0)
        self.assertEqual((st["debt"], v["judged"]), ("na", 2))
        self.assertEqual(judge(neg=True, debt=None)[0]["debt"], "fail")


class Typed(unittest.TestCase):
    def test_dials_validate_and_reset(self):
        with TempDB() as db:
            self.assertIsNone(L.save_dials(db.conn, "us", {"peg_good": 1.5}))
            self.assertEqual(L.dials(db.conn, "us")["peg_good"], 1.5)
            self.assertEqual(L.dials(db.conn, "in")["peg_good"], 1.0)
            for bad in ({"peg_good": 3}, {"peg_good": "x"}, {"peg_good": "nan"}, {"debt_bad": -1}):
                self.assertTrue(L.save_dials(db.conn, "us", bad), bad)
            self.assertEqual(L.dials(db.conn, "us")["peg_good"], 1.5)
            L.save_dials(db.conn, "us", {"peg_good": None})
            self.assertEqual(L.dials(db.conn, "us"), L.DIALS)

    def test_stock_growth_and_type(self):
        with TempDB() as db:
            db.buy("AAA", "2024-01-02", 10, 50.0); db.position("AAA", 10, 100.0)
            eps(db, "AAA", 5, 6, 7.2)
            self.assertTrue(L.save_stock(db.conn, "us", "AAA", {"growth": "x"}))
            self.assertTrue(L.save_stock(db.conn, "us", "AAA", {"type": "rocket"}))
            self.assertIsNone(L.save_stock(db.conn, "us", "AAA", {"growth": 0.12, "type": "cyclical"}))
            r = L.results(db.conn, "us")["rows"][0]
            self.assertEqual((r["growth"], r["type"], r["growth_typed"]), (0.12, "cyclical", True))
            L.save_stock(db.conn, "us", "AAA", {"growth": None, "type": ""})
            r = L.results(db.conn, "us")["rows"][0]
            self.assertAlmostEqual(r["growth"], 0.2)
            self.assertEqual(r["type"], "fast")


class Watchlist(unittest.TestCase):
    def test_added_everywhere_and_removed_everywhere(self):
        with TempDB() as db:
            self.assertTrue(adder(db, "zzz", rows=[{"metric": "pe", "value": 20.0}])["ok"])
            L.save_stock(db.conn, "us", "ZZZ", {"growth": 0.2})
            for m in (L, N):
                row = [r for r in m.results(db.conn, "us")["rows"] if r["ticker"] == "ZZZ"]
                self.assertEqual([r["held"] for r in row], [False])
            self.assertGreater(W.remove(db.conn, "us", "ZZZ"), 0)
            self.assertEqual(L.results(db.conn, "us")["rows"], [])
            self.assertEqual(N.results(db.conn, "us")["rows"], [])
            self.assertEqual(L._stored(db.conn, "us"), {})

    def test_unknown_or_fund_stores_nothing(self):
        with TempDB() as db:
            n = db.count("fundamentals")
            self.assertFalse(adder(db, "NOPE", got={"info": {}, "rows": [], "problems": {"NOPE": "x"}})["ok"])
            self.assertFalse(adder(db, "FND", kind="ETF", rows=[{"metric": "pe", "value": 1.0}])["ok"])
            self.assertFalse(adder(db, "a b;")["ok"])
            self.assertEqual(W.tickers(db.conn, "us"), [])
            self.assertEqual(db.count("fundamentals"), n)

    def test_a_symbol_used_in_the_other_market_is_refused(self):
        with TempDB() as db:
            db.buy("TEACO", "2024-01-02", 5, 400.0, broker="zerodha", currency="INR")
            db.position("TEACO", 5, 420.0, broker="zerodha", currency="INR")
            self.assertIn("already used", adder(db, "TEACO")["error"])
            self.assertTrue(adder(db, "ABC")["ok"])
            self.assertFalse(adder(db, "ABC.NS", market="in")["ok"])

    def test_a_holding_is_not_watched_and_survives_remove(self):
        with TempDB() as db:
            db.position("AAA", 1, 10.0)
            N.save(db.conn, "us", "AAA", {"growth": 0.1})
            self.assertFalse(adder(db, "AAA")["ok"])
            self.assertEqual(W.tickers(db.conn, "us"), [])
            self.assertEqual(W.remove(db.conn, "us", "AAA"), 0)
            self.assertIn("AAA", N.stored(db.conn, "us"))


class Fill(unittest.TestCase):
    def test_only_gaps_are_filled(self):
        with TempDB() as db:
            db.position("AAA", 1, 10.0)
            fact(db, "AAA", "pe", 15.0, ago(90), source=None)
            eps(db, "AAA", 1, 2, 3)
            self.assertEqual(F.missing(db.conn, "us"), {"AAA": ["debt_to_equity"]})
            got = reply("AAA", rows=[{"metric": "pe", "value": 99.0}, {"metric": "debt_to_equity", "value": 0.4}])
            r = F.fill(db.conn, "us", fetcher=lambda *a, **k: got)
            self.assertEqual((r["rows"], r["still"]), (1, {}))
            self.assertEqual(F.on_file(db.conn, "AAA", "pe")["value"], 15.0)
            self.assertEqual(F.on_file(db.conn, "AAA", "debt_to_equity")["source"], "yahoo")

    def test_a_whole_new_series_is_kept(self):
        with TempDB() as db:
            rows = [{"metric": "eps_diluted", "value": v, "asof": f"202{i}-12-31"} for i, v in enumerate((1, 2, 3))]
            self.assertEqual(F.store(db.conn, reply("AAA", rows=rows)), 3)

    def test_watched_refreshes_yahoo_but_not_a_filing(self):
        with TempDB() as db:
            fact(db, "AAA", "pe", 15.0, ago(90), source="yahoo")
            fact(db, "AAA", "roe", 0.1, ago(90), source="sec")
            got = reply("AAA", rows=[{"metric": "pe", "value": 9.0}, {"metric": "roe", "value": 0.9}])
            self.assertEqual(F.store(db.conn, got, refresh={"AAA"}), 1)
            self.assertEqual(F.on_file(db.conn, "AAA", "roe")["value"], 0.1)

    def test_worked_out_eps_keeps_its_label_and_gives_way_to_a_reported_one(self):
        with TempDB() as db:
            got = reply("AAA", rows=[{"metric": "eps_diluted", "value": 2.0, "asof": "2025-12-31", "source": F.DERIVED}])
            F.store(db.conn, got)
            self.assertEqual(F.on_file(db.conn, "AAA", "eps_diluted")["source"], F.DERIVED)
            eps(db, "BBB", 5)
            self.assertEqual(F.store(db.conn, {"rows": [{**got["rows"][0], "ticker": "BBB"}]}), 0)
            real = reply("AAA", rows=[{"metric": "eps_diluted", "value": 1.9, "asof": "2025-12-31"}])
            F.store(db.conn, real, refresh={"AAA"})
            self.assertEqual(F.on_file(db.conn, "AAA", "eps_diluted")["source"], "yahoo")

    def test_negative_equity_is_an_answer(self):
        with TempDB() as db:
            db.position("AAA", 1, 10.0)
            fact(db, "AAA", "equity_negative", 1.0); fact(db, "AAA", "pe", 9.0); eps(db, "AAA", 1, 2, 3)
            self.assertEqual(F.missing(db.conn, "us"), {})


class Refresh(unittest.TestCase):
    def go(self, db, rows, seen=None):
        def f(c, m, ts, **k):
            if seen is not None:
                seen.update(k, tickers=ts)
            return reply("AAA", rows=rows)
        return F.refresh(db.conn, "us", fetcher=f)

    def test_new_ratio_sits_beside_the_old_one(self):
        with TempDB() as db:
            db.position("AAA", 1, 10.0); fact(db, "AAA", "pe", 15.0, ago(90), source=None)
            self.go(db, [{"metric": "pe", "value": 9.0}])
            self.assertEqual(F.on_file(db.conn, "AAA", "pe")["value"], 9.0)
            self.assertEqual(db.conn.execute("SELECT COUNT(*) FROM fundamentals WHERE metric='pe'").fetchone()[0], 2)
            self.assertEqual(self.go(db, [{"metric": "pe", "value": 9.5}])["rows"], 1)      # same day again

    def test_filings_and_statements_are_left_alone(self):
        with TempDB() as db:
            db.position("AAA", 1, 10.0); eps(db, "AAA", 1, 2, 3)
            fact(db, "AAA", "roe", 0.1, ago(90), source="sec")
            r = self.go(db, [{"metric": "roe", "value": 0.9}, {"metric": "eps_diluted", "value": 9.0, "asof": "2026-12-31"}])
            self.assertEqual(r["rows"], 0)

    def test_debt_is_replaced_like_for_like(self):
        with TempDB() as db:
            db.position("AAA", 1, 10.0); seen = {}
            fact(db, "AAA", "debt_to_equity", 0.2, ago(90), source=None)
            self.go(db, [], seen); self.assertEqual(seen["long_debt"], {"AAA"})
            self.go(db, [{"metric": "debt_to_equity", "value": 0.3, "source": F.LONG_DEBT}])
            self.assertEqual(F.on_file(db.conn, "AAA", "debt_to_equity")["source"], F.LONG_DEBT)
            fact(db, "BBB", "debt_to_equity", 0.2, source="yahoo"); fact(db, "CCC", "debt_to_equity", 0.2, source=None)
            self.assertEqual(F._long_debt(db.conn, "us", ["BBB"]), set())
            self.assertEqual(F._long_debt(db.conn, "in", ["CCC"]), set())

    def test_another_routes_figure_from_today_stands(self):
        with TempDB() as db:
            db.position("AAA", 1, 10.0); fact(db, "AAA", "pe", 15.0, ago(0), source=None)
            self.assertEqual(self.go(db, [{"metric": "pe", "value": 9.0}])["rows"], 0)

    def test_next_results(self):
        with TempDB() as db:
            self.assertIsNone(F.next_results(db.conn, "AAA"))
            fact(db, "AAA", F.NEXT, None, ago(40), text=ago(5)); self.assertIsNone(F.next_results(db.conn, "AAA"))
            db.position("AAA", 1, 10.0)
            self.go(db, [{"metric": F.NEXT, "text_value": ago(-7)}, {"metric": F.NEXT_EST, "value": 0.0}])
            self.assertEqual(F.next_results(db.conn, "AAA"), {"date": ago(-7), "estimated": False, "days": 7})


if __name__ == "__main__":
    unittest.main()
