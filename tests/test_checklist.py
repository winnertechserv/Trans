# SPDX-License-Identifier: Apache-2.0
"""The Research checklist: states, limits nobody set, trend and tax lots. No network."""
import datetime as dt, unittest
from tests.fixtures import TempDB, ago
from tests.test_lynch import adder, eps, fact

import checklist as K, config as CFG, plan as P


def closes(db, t, n, price, start=0):
    db.conn.executemany("INSERT INTO price_history VALUES(?,?,?)",
                        [(t, ago(start + i), price(i) if callable(price) else price) for i in range(n)])
    db.conn.commit()


def holding(db, t="AAA", qty=10, price=100.0, bought=None):
    db.buy(t, bought or ago(500), qty, 50.0); db.position(t, qty, price)


def row(db, t="AAA"):
    r = next(x for x in K.results(db.conn, "us")["rows"] if x["ticker"] == t)
    return r, {k["key"]: k for k in r["buy"]}, {k["key"]: k for k in r["sell"]}


class Limits(unittest.TestCase):
    def test_no_limit_is_unset_not_a_default(self):
        with TempDB() as db:
            holding(db)
            _, buy, sell = row(db)
            for k in (buy["size"], buy["target"], sell["size"], sell["target"], sell["fall"]):
                self.assertEqual(k["state"], "unset")

    def test_size_limit_both_sides(self):
        with TempDB() as db:
            holding(db); holding(db, "BBB", 30)
            self.assertIsNone(K.save_limits(db.conn, "us", {"max_weight": 0.5}))
            self.assertEqual(row(db, "BBB")[2]["size"]["state"], "flag")
            self.assertEqual(row(db, "BBB")[1]["size"]["state"], "fail")
            self.assertEqual(row(db)[2]["size"]["state"], "clear")
            self.assertEqual(row(db)[1]["size"]["state"], "pass")

    def test_bad_limits_change_nothing(self):
        with TempDB() as db:
            K.save_limits(db.conn, "us", {"max_weight": 0.2})
            for bad in ("x", 0, 2, -1, "nan"):
                self.assertTrue(K.save_limits(db.conn, "us", {"max_weight": bad, "max_fall": 0.3}), bad)
            self.assertEqual(K.limits(db.conn, "us"), {"max_weight": 0.2, "max_fall": None})
            K.save_limits(db.conn, "us", {"max_weight": None})
            self.assertIsNone(K.limits(db.conn, "us")["max_weight"])

    def test_plan_target_is_used(self):
        with TempDB() as db:
            holding(db); P.save_targets(db.conn, "us", {"AAA": 40})
            self.assertEqual(row(db)[2]["target"]["state"], "flag")


class Trend(unittest.TestCase):
    def test_averages_and_fall(self):
        with TempDB() as db:
            closes(db, "AAA", 400, lambda i: 100.0 if i < 50 else 200.0)
            t = K.trend(db.conn, "AAA", 100.0)
            self.assertAlmostEqual(t["ma50"], 100); self.assertAlmostEqual(t["ma200"], 175)
            self.assertAlmostEqual(t["fall"], 0.5)
            holding(db); K.save_limits(db.conn, "us", {"max_fall": 0.3})
            _, buy, sell = row(db)
            self.assertEqual((buy["trend"]["state"], sell["trend"]["state"], sell["fall"]["state"]),
                             ("fail", "flag", "flag"))

    def test_short_old_or_mismatched_history_is_not_judged(self):
        with TempDB() as db:
            closes(db, "NEW", 60, 100.0); closes(db, "OLD", 300, 100.0, start=60); closes(db, "SPL", 300, 100.0)
            self.assertIsNone(K.trend(db.conn, "NEW", 100.0)["ma200"])
            self.assertIsNone(K.trend(db.conn, "NEW", 100.0)["fall"])
            self.assertIsNone(K.trend(db.conn, "OLD", 100.0)["ma200"])
            self.assertIn("split", K.trend(db.conn, "SPL", 20.0)["why"])


class Business(unittest.TestCase):
    def test_earnings_and_debt_flags_and_age(self):
        with TempDB() as db:
            holding(db); eps(db, "AAA", 5, 6, 4); fact(db, "AAA", "debt_to_equity", 1.5, ago(200))
            _, _, sell = row(db)
            self.assertEqual((sell["earnings"]["state"], sell["debt"]["state"]), ("flag", "flag"))
            self.assertTrue(sell["debt"]["old"])

    def test_uneven_years_are_not_compared(self):
        with TempDB() as db:
            holding(db)
            fact(db, "AAA", "eps_diluted", 5, "2022-12-31"); fact(db, "AAA", "eps_diluted", 4, "2025-03-31")
            self.assertEqual(row(db)[2]["earnings"]["state"], "unjudged")

    def test_nothing_on_file_is_never_a_flag(self):
        with TempDB() as db:
            holding(db)
            r, buy, _ = row(db)
            self.assertEqual((r["tally"]["flags"], r["tally"]["buy_judged"]), (0, 0))
            self.assertEqual(buy["value"]["state"], "unjudged")

    def test_a_fund_is_not_judged_as_a_company(self):
        with TempDB() as db:
            CFG._cache = {"ticker_sectors": {"FND": "broad_etf"}}
            holding(db, "FND")
            r, buy, sell = row(db, "FND")
            self.assertFalse(r["company"])
            self.assertEqual({buy[k]["state"] for k in ("value", "lynch", "neff")}, {"na"})
            self.assertEqual({sell[k]["state"] for k in ("value", "earnings", "debt")}, {"na"})

    def test_every_placeholder_has_a_value(self):
        import re
        with TempDB() as db:
            holding(db); eps(db, "AAA", 5, 6, 7.2); fact(db, "AAA", "debt_to_equity", 0.2)
            for t in ("operating_cash_flow", "shares_diluted", "pretax_income"):
                for y in (2023, 2024, 2025):
                    fact(db, "AAA", t, 100.0 if t != "shares_diluted" else 10.0, f"{y}-12-31")
            closes(db, "AAA", 400, 100.0)
            K.save_limits(db.conn, "us", {"max_weight": 0.5, "max_fall": 0.2}); P.save_targets(db.conn, "us", {"AAA": 40})
            r, _, _ = row(db)
            for k in r["buy"] + r["sell"]:
                self.assertEqual(set(re.findall(r"\{(\w+)\}", k["text"])) - set(k["values"]), set(), k)


class Lots(unittest.TestCase):
    def test_split_at_one_year_and_next_date(self):
        with TempDB() as db:
            db.buy("AAA", ago(366), 4, 50.0); db.buy("AAA", ago(365), 6, 60.0); db.position("AAA", 10, 100.0)
            l = row(db)[0]["lots"]
            self.assertEqual((l["long"]["quantity"], l["short"]["quantity"]), (4, 6))
            self.assertAlmostEqual(l["long"]["gain"], 200); self.assertAlmostEqual(l["short"]["gain"], 240)
            self.assertEqual((l["next"]["days"], l["next"]["quantity"]), (1, 6))
            self.assertEqual(l["next"]["date"], (dt.date.today() + dt.timedelta(days=1)).isoformat())

    def test_untraceable_shares_say_so(self):
        with TempDB() as db:
            db.buy("AAA", ago(400), 4, 50.0); db.position("AAA", 10, 100.0, avg_cost=50.0)
            self.assertFalse(row(db)[0]["lots"]["known"])


class Watched(unittest.TestCase):
    def test_watched_stock_has_buying_checks_only(self):
        with TempDB() as db:
            adder(db, "ZZZ"); closes(db, "ZZZ", 300, 100.0)
            r, buy, sell = row(db, "ZZZ")
            self.assertEqual((sell, r["lots"], r["price"]), ({}, None, 100.0))
            self.assertEqual(buy["trend"]["state"], "pass")

    def test_unknown_symbol_gives_no_row(self):
        with TempDB() as db:
            self.assertIsNone(K.detail(db.conn, "us", "NOPE", refresh=lambda *a: self.fail("fetched"))["row"])


if __name__ == "__main__":
    unittest.main()
