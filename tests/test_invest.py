# SPDX-License-Identifier: Apache-2.0
"""Regular investing: the saved plan, the projection, the replay and the cheapest days.

No network, and every ticker and price is invented.
"""
import datetime as dt, random, unittest
from tests.fixtures import TempDB

import invest as I


def daily(years=8, seed=1, drift=0.0004, noise=0.01, dip=()):
    """Weekday closes ending on a fixed date. `dip` days of the month are 3% cheaper."""
    rnd, px, out = random.Random(seed), 100.0, []
    end = dt.date(2025, 12, 31)
    for n in range(years * 365, -1, -1):
        d = end - dt.timedelta(days=n)
        if d.weekday() > 4:
            continue
        px *= 1 + drift + rnd.gauss(0, noise)
        out.append([d.isoformat(), px * (0.97 if d.day in dip else 1)])
    return out


def store(c, ticker, series):
    c.executemany("INSERT INTO price_history VALUES(?,?,?)", [(ticker, d, p) for d, p in series])
    c.commit()


class Saving(unittest.TestCase):
    def test_a_row_is_kept_and_one_field_can_change(self):
        with TempDB() as db:
            self.assertIsNone(I.save_row(db.conn, "us", "fundx", {"amount": "100", "times": 2, "day": 17}))
            self.assertEqual(I.saved(db.conn, "us")[0], {"FUNDX": {"amount": 100.0, "times": 2, "day": 3}})
            self.assertIsNone(I.save_row(db.conn, "us", "FUNDX", {"times": 1}))
            self.assertEqual(I.saved(db.conn, "us")[0]["FUNDX"]["amount"], 100.0)
            self.assertEqual(I.saved(db.conn, "in")[0], {})

    def test_bad_input_is_refused_and_nothing_is_written(self):
        with TempDB() as db:
            for f in ({"amount": 0}, {"amount": "nan"}, {"amount": "inf"}, {"amount": "x"}, {},
                      {"amount": 5, "times": 5}, {"amount": 5, "day": 29}, {"amount": 5, "day": 1.5}):
                with self.subTest(f=f):
                    self.assertTrue(I.save_row(db.conn, "us", "FUNDX", f))
            self.assertTrue(I.save_row(db.conn, "us", "", {"amount": 5}))
            self.assertTrue(I.save_dials(db.conn, "us", {"growth": 90}))
            self.assertTrue(I.save_dials(db.conn, "us", {"growth": 5, "years": 0}))
            self.assertEqual(db.count("screen_inputs"), 0)

    def test_a_symbol_from_the_other_market_is_refused(self):
        with TempDB() as db:
            db.position("TEACO", 1, 1.0, broker="zerodha", currency="INR")
            self.assertIn("already used", I.save_row(db.conn, "us", "TEACO", {"amount": 5}))

    def test_remove_leaves_the_dials(self):
        with TempDB() as db:
            I.save_row(db.conn, "us", "FUNDX", {"amount": 5})
            I.save_dials(db.conn, "us", {"growth": 5})
            self.assertTrue(I.remove(db.conn, "us", "FUNDX"))
            self.assertFalse(I.remove(db.conn, "us", ""))
            self.assertEqual(I.saved(db.conn, "us"), ({}, {"years": 10, "growth": 5.0}))


class Slots(unittest.TestCase):
    def test_days_are_evenly_spread_and_always_exist(self):
        self.assertEqual(I.slots(1, 28), [28])
        self.assertEqual(I.slots(2, 17), [3, 17])
        self.assertEqual(I.slots(4, 1), [1, 8, 15, 22])


class Projection(unittest.TestCase):
    def test_no_growth_is_what_went_in(self):
        self.assertAlmostEqual(I.grow(1000, 100, 0, 2)[-1], 3400)

    def test_growth_compounds_to_the_yearly_rate(self):
        self.assertAlmostEqual(I.grow(1000, 0, 8, 1)[-1], 1080)

    def test_frequency_never_changes_the_monthly_total(self):
        with TempDB() as db:
            for n in I.TIMES:
                I.save_row(db.conn, "us", "FUNDX", {"amount": 120, "times": n})
                v = I.view(db.conn, "us")
                self.assertEqual(v["monthly"], 120)
                self.assertAlmostEqual(v["rows"][0]["each"] * n, 120)

    def test_parts_add_up_to_the_portfolio(self):
        with TempDB() as db:
            db.buy("FUNDX", "2024-01-02", 10, 100.0); db.position("FUNDX", 10, 100.0)
            db.buy("SHOPX", "2024-01-02", 10, 300.0); db.position("SHOPX", 10, 300.0)
            I.save_row(db.conn, "us", "FUNDX", {"amount": 100})
            I.save_row(db.conn, "us", "NEWCO", {"amount": 50})
            v = I.view(db.conn, "us")
            self.assertEqual((v["total"], v["rest"]["value"]), (4000, 3000))
            self.assertAlmostEqual(sum(r["then"] for r in v["rows"]) + v["rest"]["then"], v["path"][-1], 1)
            self.assertAlmostEqual(sum(r["then_weight"] for r in v["rows"]) + v["rest"]["then_weight"], 1)
            self.assertLess(v["slow"], v["path"][-1])
            self.assertLess(v["path"][-1], v["fast"])

    def test_an_empty_database_still_answers(self):
        with TempDB() as db:
            v = I.view(db.conn, "us")
            self.assertEqual((v["rows"], v["total"], v["path"][-1]), ([], 0, 0))


class BestDays(unittest.TestCase):
    def test_a_real_dip_is_found_and_called_clear(self):
        b = I.best_days(I.Closes(daily(dip=(20, 21, 22))))["best"]
        self.assertIn(b[1]["days"][0], (20, 21, 22))
        self.assertTrue(b[1]["clear"])
        self.assertLess(b[1]["diff"], -0.015)

    def test_random_prices_are_rarely_called_clear(self):
        clear = sum(I.best_days(I.Closes(daily(seed=s)))["best"][1]["clear"] for s in range(40))
        self.assertLessEqual(clear, 5)

    def test_a_steady_rise_does_not_make_early_days_look_cheap(self):
        s = I.best_days(I.Closes(daily(drift=0.002, noise=0)))
        self.assertLess(max(abs(d["diff"]) for d in s["days"]), 0.002)

    def test_short_or_missing_history_gives_no_answer(self):
        self.assertIsNone(I.best_days(I.Closes([])))
        self.assertIsNone(I.best_days(I.Closes(daily(years=1))))


def job(ticker, amount=100, times=1, own=(1,), cheap=()):
    """One holding whose `cheap` days were 1% below the rest."""
    return {"ticker": ticker, "amount": amount, "times": times, "own": list(own),
            "diffs": [-0.01 if d in cheap else 0.0 for d in range(1, 29)] if cheap else None}


class Fit(unittest.TestCase):
    def test_never_more_days_than_asked_and_never_a_holding_left_out(self):
        rnd = random.Random(3)
        rows = [{**job(f"T{i}", 50 + i, 1 + i % 4), "diffs": [rnd.gauss(0, .002) for _ in range(28)]}
                for i in range(12)]
        for n in range(1, 9):
            got = I.fit(rows, n)
            with self.subTest(n=n):
                self.assertLessEqual(len({d for ds in got.values() for d in ds}), n)
                for r in rows:
                    self.assertEqual(len(got[r["ticker"]]), min(r["times"], n))

    def test_a_day_both_find_cheap_beats_each_ones_own_best(self):
        a, b = job("A", cheap=(5, 12)), job("B", cheap=(12, 20))
        self.assertEqual(I.fit([a, b], 1), {"A": [12], "B": [12]})

    def test_the_bigger_amount_decides_when_they_disagree(self):
        a, b = job("A", 900, cheap=(5,)), job("B", 100, cheap=(20,))
        self.assertEqual(I.fit([a, b], 1)["B"], [5])
        self.assertEqual(I.fit([a, b], 2), {"A": [5], "B": [20]})

    def test_twice_a_month_is_never_two_days_running(self):
        d = I.fit([job("A", times=2, cheap=(20, 21))], 2)["A"]
        self.assertGreaterEqual(I._apart(tuple(d)), 7)

    def test_no_history_takes_the_nearest_shared_day(self):
        got = I.fit([job("A", 900, cheap=(5,)), job("B", 900, cheap=(20,)), job("C", 1, own=(18,))], 2)
        self.assertEqual(got["C"], [20])

    def test_moving_a_day_at_a_time_finds_what_trying_them_all_does(self):
        import itertools
        rnd = random.Random(7)
        rows = [{**job(f"T{i}", 100), "diffs": [rnd.gauss(0, .002) for _ in range(28)]} for i in range(6)]
        cost = lambda ds: sum(min(r["diffs"][d - 1] for d in ds) for r in rows)
        best = min(cost(s) for s in itertools.combinations(range(1, 29), 4) if I._apart(s) >= 3)
        got = {d for ds in I.fit(rows, 4).values() for d in ds}
        self.assertLess(abs(cost(got) - best), abs(best) * 0.1)


class TradingDays(unittest.TestCase):
    def plan(self, db):
        for i, t in enumerate(("FUNDX", "SHOPX", "BANKX")):
            I.save_row(db.conn, "us", t, {"amount": 120, "times": 2, "day": 1 + 4 * i})
        return I.view(db.conn, "us")

    def test_a_limit_only_proposes_until_it_is_applied(self):
        with TempDB() as db:
            self.assertEqual(self.plan(db)["trade"], {"limit": 0, "days": [1, 5, 9, 15, 19, 23], "fit": None})
            I.save_dials(db.conn, "us", {"trade_days": 2})
            t = I.view(db.conn, "us")["trade"]
            self.assertEqual((len(t["days"]), len(t["fit"]["days"])), (6, 2))
            self.assertIsNone(I.apply_fit(db.conn, "us"))
            v = I.view(db.conn, "us")
            self.assertEqual((v["trade"]["days"], v["trade"]["fit"], v["monthly"]), (t["fit"]["days"], None, 360))

    def test_no_limit_brings_back_their_own_days(self):
        with TempDB() as db:
            before = self.plan(db)["trade"]["days"]
            I.save_dials(db.conn, "us", {"trade_days": 1}); I.apply_fit(db.conn, "us")
            r = I.view(db.conn, "us")["rows"][0]
            self.assertEqual((r["times"], r["each"]), (1, 120))
            I.save_dials(db.conn, "us", {"trade_days": 3})        # more days: twice again
            self.assertFalse(any(r["fewer"] for r in I.view(db.conn, "us")["trade"]["fit"]["rows"]))
            I.save_dials(db.conn, "us", {"trade_days": 0})
            self.assertEqual(I.view(db.conn, "us")["trade"]["days"], before)

    def test_new_prices_do_not_reopen_it_but_a_new_holding_does(self):
        with TempDB() as db:
            self.plan(db); I.save_dials(db.conn, "us", {"trade_days": 2}); I.apply_fit(db.conn, "us")
            for t, dip in (("FUNDX", (20, 21)), ("SHOPX", (11, 12))):
                store(db.conn, t, daily(dip=dip))
            self.assertIsNone(I.view(db.conn, "us")["trade"]["fit"])
            I.save_row(db.conn, "us", "NEWCO", {"amount": 5, "day": 28})
            self.assertEqual(len(I.view(db.conn, "us")["trade"]["fit"]["days"]), 2)

    def test_changing_an_amount_keeps_the_shared_days_and_a_day_does_not(self):
        with TempDB() as db:
            self.plan(db); I.save_dials(db.conn, "us", {"trade_days": 1}); I.apply_fit(db.conn, "us")
            I.save_row(db.conn, "us", "FUNDX", {"amount": 60})
            self.assertTrue(I.saved(db.conn, "us")[0]["FUNDX"]["mask"])
            I.save_row(db.conn, "us", "FUNDX", {"day": 9})
            self.assertEqual(I.saved(db.conn, "us")[0]["FUNDX"], {"amount": 60.0, "times": 1, "day": 9})

    def test_a_bad_limit_is_refused(self):
        with TempDB() as db:
            for v in (-1, 9, 2.5, "x"):
                self.assertTrue(I.save_dials(db.conn, "us", {"trade_days": v}))
            self.assertTrue(I.apply_fit(db.conn, "us"))


class Replay(unittest.TestCase):
    def test_flat_prices_return_what_went_in(self):
        r = I.replay(I.Closes(daily(drift=0, noise=0)), 100, [1, 15])
        self.assertEqual((r["months"], r["put_in"], r["worth"]), (60, 6000, 6000))
        self.assertAlmostEqual(r["yearly"], 0, 4)

    def test_under_a_year_has_no_yearly_rate(self):
        r = I.replay(I.Closes(daily(years=8)[-120:]), 100, [1])
        self.assertLess(r["months"], 12)
        self.assertIsNone(r["yearly"])

    def test_a_closed_market_means_the_next_close(self):
        cl = I.Closes([["2025-03-03", 10.0], ["2025-03-20", 11.0]])
        self.assertEqual(cl.on(2025, 3, 1), 0)
        self.assertIsNone(cl.on(2025, 3, 5))          # over a week of nothing


class Prices(unittest.TestCase):
    def test_only_missing_or_old_prices_are_fetched(self):
        with TempDB() as db:
            I.save_row(db.conn, "us", "FUNDX", {"amount": 5})
            self.assertEqual(I.stale(db.conn, "us"), ["FUNDX"])
            self.assertEqual(I.refresh(db.conn, "us", fetch=lambda *a: ("failed", "gone")), {"FUNDX": "gone"})
            I.H._meta(db.conn, "ph_fetched:FUNDX", dt.date.today().isoformat())
            self.assertEqual(I.stale(db.conn, "us"), [])

    def test_view_carries_the_study(self):
        with TempDB() as db:
            store(db.conn, "FUNDX", daily(dip=(20, 21, 22)))
            I.save_row(db.conn, "us", "FUNDX", {"amount": 100, "times": 2})
            r = I.view(db.conn, "us")["rows"][0]
            self.assertEqual(set(r["study"]["best"]), {1, 2, 3, 4})
            self.assertEqual(r["replay"]["months"], 60)
            self.assertGreater(r["study"]["best"][2]["replay"]["worth"], 0)


if __name__ == "__main__":
    unittest.main()
