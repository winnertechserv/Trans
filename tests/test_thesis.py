# SPDX-License-Identifier: Apache-2.0
"""Thesis, price levels and the decision log. No network."""
import datetime as dt, unittest
from tests.fixtures import TempDB, ago
from tests.test_checklist import closes, holding, row
from tests.test_lynch import adder

import checklist as K, config as CFG, db as D, thesis as T, watch as W

TODAY = dt.date.today().isoformat()


class Levels(unittest.TestCase):
    def test_states_follow_the_price(self):
        with TempDB() as db:
            holding(db)                                   # price 100
            for k in ("sell_above", "sell_below", "review"):
                self.assertEqual(row(db)[2][k]["state"], "unset")
            self.assertEqual(row(db)[1]["buy_below"]["state"], "unset")
            self.assertIsNone(T.save(db.conn, "us", "AAA", {"buy_below": 110, "sell_above": 150, "sell_below": 90, "review": ago(-5)}))
            _, buy, sell = row(db)
            self.assertEqual((buy["buy_below"]["state"], sell["sell_above"]["state"], sell["sell_below"]["state"], sell["review"]["state"]),
                             ("pass", "clear", "clear", "clear"))
            T.save(db.conn, "us", "AAA", {"buy_below": 70, "sell_above": 95, "sell_below": 80, "review": TODAY})
            r, buy, sell = row(db)
            self.assertEqual((buy["buy_below"]["state"], sell["sell_above"]["state"], sell["review"]["state"], r["review_due"]),
                             ("fail", "flag", "flag", True))

    def test_bad_input_changes_nothing(self):
        with TempDB() as db:
            T.save(db.conn, "us", "AAA", {"why": "x", "sell_above": 100})
            for bad in ({"buy_below": "x"}, {"buy_below": 0}, {"buy_below": "nan"}, {"buy_below": 100},
                        {"sell_below": 120}, {"review": "2026-02-30"}, {"why": "y" * 5000}):
                self.assertTrue(T.save(db.conn, "us", "AAA", {"wrong": "z", **bad}), bad)
            self.assertEqual({k: v for k, v in T.load(db.conn, "us")["AAA"].items() if k != "set"},
                             {"why": "x", "sell_above": 100})
            T.save(db.conn, "us", "AAA", {"why": " ", "sell_above": None})
            self.assertEqual(T.load(db.conn, "us"), {})

    def test_a_split_after_the_price_was_set_is_not_judged(self):
        with TempDB() as db:
            holding(db); T.save(db.conn, "us", "AAA", {"sell_above": 300})
            db.conn.execute("UPDATE screen_inputs SET updated_at=?", (ago(30) + "T00:00:00",)); db.conn.commit()
            CFG._cache = {"splits": {"AAA": {"date": ago(10), "ratio": 4}}}
            self.assertEqual(row(db)[2]["sell_above"]["state"], "unjudged")
            T.save(db.conn, "us", "AAA", {"sell_above": 300})        # confirmed again
            self.assertNotEqual(row(db)[2]["sell_above"]["state"], "unjudged")

    def test_markets_are_separate_and_thesis_outlives_following(self):
        with TempDB() as db:
            adder(db, "ZZZ"); T.save(db.conn, "us", "ZZZ", {"why": "x"})
            W.remove(db.conn, "us", "ZZZ")
            self.assertIn("ZZZ", T.load(db.conn, "us")); self.assertEqual(T.load(db.conn, "in"), {})


class Log(unittest.TestCase):
    def test_today_keeps_price_and_checks(self):
        with TempDB() as db:
            holding(db); T.save(db.conn, "us", "AAA", {"sell_above": 90})
            r = row(db)[0]
            self.assertIsNone(T.log(db.conn, "us", "aaa", "held", "still cheap", row=r))
            d = T.decisions(db.conn, "us")[0]
            self.assertEqual((d["price"], d["label"], d["change"]), (100.0, "Held", None))
            self.assertIn("Above your upper price", d["checks"]["raised"])

    def test_past_date_uses_that_close_and_has_no_snapshot(self):
        with TempDB() as db:
            holding(db, price=120.0); closes(db, "AAA", 60, lambda i: 120.0 if i < 5 else 100.0)
            T.log(db.conn, "us", "AAA", "added", "dip", date=ago(20), row=row(db)[0])
            d = T.decisions(db.conn, "us", "AAA")[0]
            self.assertEqual((d["price"], d["checks"]), (100.0, None)); self.assertAlmostEqual(d["change"], 0.2)

    def test_change_survives_a_split(self):
        with TempDB() as db:
            holding(db, price=30.0); closes(db, "AAA", 60, 25.0)       # adjusted for 4-for-1
            T.log(db.conn, "us", "AAA", "added", "x", date=ago(20))
            db.conn.execute("UPDATE decisions SET price=100.0"); db.conn.commit()
            self.assertAlmostEqual(T.decisions(db.conn, "us")[0]["change"], 0.2)

    def test_refusals(self):
        with TempDB() as db:
            for a in (("held", ""), ("nope", "x"), ("held", "x", ago(-1)), ("held", "x", "junk")):
                self.assertTrue(T.log(db.conn, "us", "AAA", *a), a)
            self.assertEqual(db.count("decisions"), 0)

    def test_delete_is_scoped_to_its_market(self):
        with TempDB() as db:
            T.log(db.conn, "us", "AAA", "passed", "x"); i = T.decisions(db.conn, "us")[0]["id"]
            self.assertEqual(T.delete(db.conn, "in", i), 0); self.assertEqual(T.delete(db.conn, "us", i), 1)

    def test_a_logged_symbol_is_refused_in_the_other_market(self):
        with TempDB() as db:
            T.log(db.conn, "in", "ABC", "sold", "x")
            self.assertFalse(adder(db, "ABC")["ok"])

    def test_sold_stock_still_opens_with_its_log(self):
        with TempDB() as db:
            T.log(db.conn, "us", "AAA", "sold", "x")
            d = K.detail(db.conn, "us", "AAA", refresh=lambda *a: ("cached", None))
            self.assertIsNone(d["row"]); self.assertEqual(len(d["decisions"]), 1)

    def test_table_reaches_an_older_database(self):
        with TempDB() as db:
            db.conn.execute("DROP TABLE decisions"); db.conn.commit()
            self.assertIn("decisions", D.migrate(db.conn))


if __name__ == "__main__":
    unittest.main()
