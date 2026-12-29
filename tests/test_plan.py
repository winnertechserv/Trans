# SPDX-License-Identifier: Apache-2.0
"""The Plan tab: targets, drift, the contribution split and fund look-through.

Nothing here touches the network; fund profiles come from a stub worker.
"""
import unittest
from tests.fixtures import TempDB

PROFILES = {
    "FUNDX": {"legal_type": "Exchange Traded Fund", "category": "Large Blend",
            "family": "Demo Funds", "expense_ratio": 0.0003,
            "holdings": [["CLOUDCO", "Demo Cloud", 0.06], ["PHONECO", "Demo Phone", 0.08]],
            "problem": None},
    "CLOUDCO": {"legal_type": None, "category": None, "family": None, "expense_ratio": None,
             "holdings": [], "problem": "not a fund"},
}


def _stub(symbols):
    return {s: PROFILES.get(s, {"legal_type": None, "holdings": []}) for s in symbols}, None


def _portfolio(db):
    db.buy("FUNDX", "2024-01-02", 10, 500.0)
    db.buy("CLOUDCO", "2024-01-02", 10, 300.0)
    db.position("FUNDX", 10, 600.0)      # 6,000
    db.position("CLOUDCO", 10, 400.0)     # 4,000
    import plan as P
    P.refresh(db.conn, "us", worker=_stub)
    return P


class Targets(unittest.TestCase):
    def test_out_of_range_and_junk_are_rejected_not_clamped(self):
        with TempDB() as db:
            import plan as P
            wrote, bad = P.save_targets(db.conn, "us", {"FUNDX": "150", "x y": 5, "CLOUDCO": "abc"})
            self.assertEqual(wrote, [])
            self.assertEqual(set(bad), {"FUNDX", "X Y", "CLOUDCO"})

    def test_blank_removes_a_target(self):
        with TempDB() as db:
            import plan as P
            P.save_targets(db.conn, "us", {"FUNDX": 80})
            P.save_targets(db.conn, "us", {"FUNDX": ""})
            self.assertEqual(P.targets(db.conn, "us"), {})


class Drift(unittest.TestCase):
    def test_untargeted_holdings_share_what_is_left(self):
        with TempDB() as db:
            P = _portfolio(db)
            P.save_targets(db.conn, "us", {"FUNDX": 90})
            d = P.drift(db.conn, "us")
            self.assertEqual(d["total"], 10000)
            voo = d["rows"][0]
            self.assertAlmostEqual(voo["gap"], -0.30)
            self.assertAlmostEqual(voo["gap_value"], -3000)
            self.assertEqual(d["rest"]["tickers"], ["CLOUDCO"])
            self.assertAlmostEqual(d["rest"]["target"], 0.10)

    def test_kind_comes_from_the_fund_profile(self):
        with TempDB() as db:
            P = _portfolio(db)
            kinds = {h["ticker"]: h["kind"] for h in P.holdings(db.conn, "us")}
            self.assertEqual(kinds, {"FUNDX": "fund", "CLOUDCO": "stock"})

    def test_targets_over_100_are_flagged(self):
        with TempDB() as db:
            P = _portfolio(db)
            P.save_targets(db.conn, "us", {"FUNDX": 70, "CLOUDCO": 40})
            d = P.drift(db.conn, "us")
            self.assertTrue(d["problems"])
            self.assertIn("error", P.contribute(d, 1000))


class Contribute(unittest.TestCase):
    def test_money_goes_to_what_is_under_target_and_nothing_is_sold(self):
        with TempDB() as db:
            P = _portfolio(db)
            P.save_targets(db.conn, "us", {"FUNDX": 80, "CLOUDCO": 20})
            r = P.contribute(P.drift(db.conn, "us"), 1000)
            buys = {b["ticker"]: b["amount"] for b in r["buys"]}
            # After: total 11,000, FUNDX wants 8,800 (short 2,800), CLOUDCO wants 2,200 (over).
            self.assertAlmostEqual(buys["FUNDX"], 1000)
            self.assertAlmostEqual(buys["CLOUDCO"], 0)
            self.assertFalse(r["covers_shortfall"])
            self.assertAlmostEqual(r["buys"][0]["shares"], 1000 / 600)

    def test_money_beyond_the_shortfall_follows_the_targets(self):
        with TempDB() as db:
            P = _portfolio(db)
            P.save_targets(db.conn, "us", {"FUNDX": 50, "CLOUDCO": 50})
            r = P.contribute(P.drift(db.conn, "us"), 4000)
            buys = {b["ticker"]: b["amount"] for b in r["buys"]}
            # After: 14,000; each wants 7,000. FUNDX short 1,000, CLOUDCO short 3,000 = exactly 4,000.
            self.assertAlmostEqual(buys["FUNDX"], 1000)
            self.assertAlmostEqual(buys["CLOUDCO"], 3000)
            r = P.contribute(P.drift(db.conn, "us"), 6000)
            buys = {b["ticker"]: b["amount"] for b in r["buys"]}
            self.assertAlmostEqual(sum(buys.values()), 6000)
            self.assertAlmostEqual(buys["FUNDX"] - buys["CLOUDCO"], -2000)

    def test_no_targets_is_an_error_not_a_guess(self):
        with TempDB() as db:
            P = _portfolio(db)
            self.assertIn("error", P.contribute(P.drift(db.conn, "us"), 500))


class LookThrough(unittest.TestCase):
    def test_fund_holdings_add_to_direct_ones(self):
        with TempDB() as db:
            P = _portfolio(db)
            lt = P.lookthrough(db.conn, "us")
            rows = {r["ticker"]: r for r in lt["rows"]}
            self.assertAlmostEqual(rows["CLOUDCO"]["direct"], 4000)
            self.assertAlmostEqual(rows["CLOUDCO"]["via_funds"], 360)
            self.assertAlmostEqual(rows["CLOUDCO"]["weight"], 0.436)
            self.assertAlmostEqual(rows["PHONECO"]["via_funds"], 480)
            self.assertEqual(lt["funds"][0]["listed"], 2)
            self.assertAlmostEqual(lt["annual_fees"], 1.8)

    def test_profiles_are_not_refetched_within_a_week(self):
        with TempDB() as db:
            P = _portfolio(db)
            self.assertEqual(P.stale(db.conn, "us"), [])
            calls = []
            P.refresh(db.conn, "us", worker=lambda s: (calls.append(s), ({}, None))[1])
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
