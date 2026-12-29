# SPDX-License-Identifier: Apache-2.0
"""The stock page's data: which symbol is asked for, and how trades meet the chart.

Nothing here touches the network; history is written to the cache directly.
"""
import unittest
from tests.fixtures import TempDB


def _history(db, ticker, rows):
    db.conn.executemany("INSERT INTO price_history(ticker,date,close) VALUES(?,?,?)",
                        [(ticker, d, p) for d, p in rows])
    db.conn.commit()


class Symbols(unittest.TestCase):
    def test_india_uses_the_exchange_the_broker_reports(self):
        with TempDB() as db:
            import history as H
            db.position("LAMPCO", 1, 100.0, broker="zerodha", currency="INR", exchange="BSE")
            self.assertEqual(H.candidates(db.conn, "LAMPCO", "in"), ["LAMPCO.BO", "LAMPCO.NS"])

    def test_series_suffix_is_dropped(self):
        with TempDB() as db:
            import history as H
            db.position("SOMECO-BE", 1, 100.0, broker="zerodha", currency="INR",
                        exchange="NSE")
            self.assertEqual(H.candidates(db.conn, "SOMECO-BE", "in")[0], "SOMECO.NS")

    def test_crypto_and_class_shares_in_the_us(self):
        with TempDB() as db:
            import history as H
            db.position("COINA", 1, 100.0, asset="crypto")
            db.position("BRK.B", 1, 100.0)
            self.assertEqual(H.candidates(db.conn, "COINA", "us"), ["COINA-USD"])
            self.assertEqual(H.candidates(db.conn, "BRK.B", "us"), ["BRK-B"])

    def test_gold_bonds_are_not_asked_for(self):
        with TempDB() as db:
            import history as H
            db.position("SGBX", 1, 100.0, broker="zerodha", currency="INR", asset="sgb")
            self.assertEqual(H.candidates(db.conn, "SGBX", "in"), [])


class StockPage(unittest.TestCase):
    def test_trades_before_a_confirmed_split_land_on_the_adjusted_line(self):
        with TempDB() as db:
            import analytics as A, config as CFG
            CFG._cache = {"splits": {"A": [{"date": "2022-09-15", "ratio": 3}]}}
            db.buy("A", "2022-01-10", 10, 300.0, broker="zerodha", currency="INR")
            db.buy("A", "2023-01-10", 5, 110.0, broker="zerodha", currency="INR")
            db.position("A", 35, 120.0, broker="zerodha", currency="INR", avg_cost=95.0,
                        asof="2023-02-01")
            _history(db, "A", [("2022-01-10", 100.0), ("2023-01-10", 110.0),
                               ("2023-02-01", 120.0)])
            d = A.stock(db.conn, "A", "in", fetch=False)
            pre, post = d["trades"]
            self.assertAlmostEqual(pre["price"], 100.0)     # 300 / 3
            self.assertAlmostEqual(pre["quantity"], 30.0)   # 10 x 3
            self.assertAlmostEqual(pre["amount"], 3000.0)   # the money is unchanged
            self.assertAlmostEqual(post["price"], 110.0)
            self.assertIsNone(post["split_factor"])

    def test_a_newer_broker_price_extends_the_line(self):
        with TempDB() as db:
            import analytics as A
            db.position("A", 1, 105.0, asof="2026-01-02")
            _history(db, "A", [("2025-12-31", 100.0)])
            ser = A.stock(db.conn, "A", "us", fetch=False)["series"]
            self.assertEqual(ser[-1], ["2026-01-02", 105.0])

    def test_a_weekend_repeat_of_the_last_close_is_not_a_new_day(self):
        with TempDB() as db:
            import analytics as A
            db.position("A", 1, 100.0, asof="2026-01-03")
            _history(db, "A", [("2026-01-02", 100.0)])
            ser = A.stock(db.conn, "A", "us", fetch=False)["series"]
            self.assertEqual(len(ser), 1)

    def test_position_figures_ride_along(self):
        with TempDB() as db:
            import analytics as A
            db.buy("A", "2025-01-02", 10, 100.0)
            db.position("A", 10, 150.0, avg_cost=100.0)
            p = A.stock(db.conn, "A", "us", fetch=False)["position"]
            self.assertAlmostEqual(p["held_cost"], 1000.0)
            self.assertAlmostEqual(p["held_pl"], 500.0)


if __name__ == "__main__":
    unittest.main()
