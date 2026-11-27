# SPDX-License-Identifier: Apache-2.0
"""John Neff's low-P/E screen.

Two things are worth guarding here and the arithmetic is only one of them.

The first is the worked example. Neff's six steps are simple enough that a transposed
divisor or a rate used as a percentage where a fraction was meant produces a number
that still looks plausible on screen, so the first class below runs a complete case end
to end and checks every intermediate figure against it.

The second is what the screen refuses. It has three answers per rule, not two — pass,
fail, and "this could not be judged" — and collapsing the third into a fail would mark
every company with no dividend data as a Neff reject on a rule nobody ran. The same
restraint applies to growth: this screen will happily derive a 930% rate from a
cyclical trough, and that rate flows straight into the ratio Neff's whole method turns
on, so a derived rate is capped and labelled while a rate you typed is left alone.
"""
import unittest

from tests.fixtures import TempDB
import neff as N
import config as CFG


# The worked example, with every figure taken from a published illustration of the
# method rather than invented here: a stock at 422.20 on trailing EPS of 17.05 and a
# dividend of 11.00, against a market on a P/E of 20.65 yielding 1.35% and growing
# 11.12%, with next year's EPS put at 17.6 and the year after at 19.0.
STOCK = dict(price=422.2, eps=17.05, dividend=11.0)
BENCH = {"pe": 20.65, "yield": 0.0135, "growth": 0.1112, "ready": True,
         "label": "an index", "total_return_ratio": (0.1112 + 0.0135) * 100 / 20.65}


def bench(**kw):
    b = dict(BENCH)
    b.update(kw)
    return b


def facts(db, ticker, asof="2025-03-31", **metrics):
    for m, v in metrics.items():
        db.conn.execute("INSERT OR REPLACE INTO fundamentals(ticker,asof,metric,value,"
                        "text_value,source) VALUES(?,?,?,?,NULL,'yahoo')",
                        (ticker, asof, m, v))
    db.conn.commit()


class WorkedExample(unittest.TestCase):
    """Every step of one case, against figures computed outside this code."""

    def setUp(self):
        self.g = N.growth_from_estimates(17.6, 19.0)
        self.m = N.steps(growth=self.g, bm=BENCH, **STOCK)

    def test_step_1_pe_is_price_over_trailing_eps(self):
        self.assertAlmostEqual(self.m["pe"], 24.76, places=2)

    def test_step_2_relative_pe_is_against_the_market_multiple(self):
        self.assertAlmostEqual(self.m["relative_pe"], 1.199, places=3)

    def test_step_3_yield_is_dividend_over_price(self):
        self.assertAlmostEqual(self.m["dividend_yield"], 0.02605, places=5)

    def test_step_4_growth_comes_from_the_two_estimates(self):
        self.assertAlmostEqual(self.g, 0.0795, places=4)

    def test_step_5_total_return_divides_points_by_the_multiple(self):
        # The one place fractions become percentage points: (7.95 + 2.61) / 24.76.
        self.assertAlmostEqual(self.m["total_return_ratio"], 0.4265, places=3)

    def test_step_6_is_that_ratio_against_the_markets_own(self):
        self.assertAlmostEqual(self.m["market_total_return_ratio"], 0.6039, places=3)
        self.assertAlmostEqual(self.m["trr_vs_market"], 0.706, places=3)

    def test_the_verdict_matches_the_published_one(self):
        # Four of six pass, and both of the two that fail are the core tests.
        r = N.judge(self.m, N.thresholds(), BENCH, roe=0.26)
        v = N.verdict(r)
        self.assertEqual((v["passed"], v["judged"]), (4, 6))
        self.assertEqual(sorted(v["failed"]), ["rel_pe", "trr"])
        self.assertEqual(sorted(v["core_failed"]), ["rel_pe", "trr"])
        self.assertFalse(v["clean"])


class Arithmetic(unittest.TestCase):
    def test_a_loss_making_company_has_no_pe_and_nothing_after_it(self):
        m = N.steps(100.0, -4.0, 2.0, 0.10, BENCH)
        self.assertIsNone(m["pe"])
        self.assertIsNone(m["relative_pe"])
        self.assertIsNone(m["total_return_ratio"])
        self.assertIsNotNone(m["dividend_yield"])      # a yield still means something

    def test_a_missing_dividend_withholds_the_ratio_rather_than_assuming_zero(self):
        m = N.steps(100.0, 5.0, None, 0.10, BENCH)
        self.assertIsNone(m["dividend_yield"])
        self.assertIsNone(m["total_return_ratio"])

    def test_a_zero_dividend_is_a_figure_and_the_ratio_still_computes(self):
        m = N.steps(100.0, 5.0, 0.0, 0.10, BENCH)
        self.assertEqual(m["dividend_yield"], 0.0)
        self.assertAlmostEqual(m["total_return_ratio"], 10.0 / 20.0)

    def test_without_a_benchmark_only_the_absolute_steps_are_taken(self):
        m = N.steps(100.0, 5.0, 2.0, 0.10, None)
        self.assertAlmostEqual(m["pe"], 20.0)
        self.assertAlmostEqual(m["dividend_yield"], 0.02)
        self.assertIsNotNone(m["total_return_ratio"])  # absolute; needs no market
        self.assertIsNone(m["relative_pe"])
        self.assertIsNone(m["trr_vs_market"])

    def test_an_unready_benchmark_is_treated_as_no_benchmark(self):
        m = N.steps(100.0, 5.0, 2.0, 0.10, bench(ready=False))
        self.assertIsNone(m["relative_pe"])

    def test_growth_from_a_loss_year_is_refused(self):
        # -2 to +1 is a turnaround, not a growth rate, and the percentage has no meaning.
        self.assertIsNone(N.growth_from_estimates(-2.0, 1.0))
        self.assertIsNone(N.growth_from_estimates(0.0, 1.0))
        self.assertIsNone(N.growth_from_estimates(10.0, None))


class Rules(unittest.TestCase):
    def judge(self, m, roe=None, th=None, bm=BENCH):
        return {r["key"]: r for r in N.judge(m, th or N.thresholds(), bm, roe)}

    def test_a_rule_with_no_figure_is_unjudged_not_failed(self):
        r = self.judge(N.steps(100.0, 5.0, None, 0.10, BENCH))
        self.assertIsNone(r["yield"]["pass"])
        self.assertEqual(r["yield"]["unjudged"], "no figure on file")

    def test_the_three_relative_rules_need_a_benchmark_and_say_so(self):
        r = self.judge(N.steps(100.0, 5.0, 2.0, 0.10, None), bm=None)
        for k in ("rel_pe", "yield", "trr"):
            self.assertIsNone(r[k]["pass"], k)
            self.assertEqual(r[k]["unjudged"], N.NO_BENCHMARK)
        self.assertTrue(r["pe_floor"]["pass"])         # absolute rules still run

    def test_the_relative_pe_band_is_inclusive_at_both_ends(self):
        for mult, want in ((0.40, True), (0.60, True), (0.39, False), (0.61, False)):
            m = dict(N.steps(100.0, 5.0, 2.0, 0.10, BENCH))
            m["relative_pe"] = mult
            self.assertIs(self.judge(m)["rel_pe"]["pass"], want, mult)

    def test_the_yield_rule_compares_with_the_market_not_a_constant(self):
        m = N.steps(100.0, 5.0, 2.0, 0.10, BENCH)          # 2% yield
        self.assertTrue(self.judge(m)["yield"]["pass"])
        self.assertFalse(self.judge(m, bm=bench(**{"yield": 0.05}))["yield"]["pass"])

    def test_the_total_return_rule_wants_a_multiple_of_the_market(self):
        m = dict(N.steps(100.0, 5.0, 2.0, 0.10, BENCH))
        m["trr_vs_market"] = 2.0
        self.assertTrue(self.judge(m)["trr"]["pass"])
        m["trr_vs_market"] = 1.99
        self.assertFalse(self.judge(m)["trr"]["pass"])

    def test_roe_drops_out_entirely_when_switched_off(self):
        th = N.thresholds({"min_roe": None})
        self.assertIsNone(th["min_roe"])
        r = self.judge(N.steps(100.0, 5.0, 2.0, 0.10, BENCH), roe=0.5, th=th)
        self.assertNotIn("roe", r)

    def test_only_two_rules_are_marked_core(self):
        r = self.judge(N.steps(100.0, 5.0, 2.0, 0.10, BENCH), roe=0.2)
        self.assertEqual(sorted(k for k, v in r.items() if v["core"]),
                         ["rel_pe", "trr"])

    def test_the_need_text_names_the_actual_band_once_there_is_a_benchmark(self):
        r = self.judge(N.steps(100.0, 5.0, 2.0, 0.10, BENCH))
        self.assertIn("8.3", r["rel_pe"]["need"])       # 40% of 20.65
        self.assertIn("12.4", r["rel_pe"]["need"])      # 60% of 20.65


class Verdict(unittest.TestCase):
    def test_the_denominator_counts_only_what_was_judged(self):
        rules = [{"key": "a", "pass": True, "core": False},
                 {"key": "b", "pass": False, "core": True},
                 {"key": "c", "pass": None, "core": False}]
        v = N.verdict(rules)
        self.assertEqual((v["passed"], v["judged"], v["rules"]), (1, 2, 3))
        self.assertEqual(v["unjudged"], ["c"])
        self.assertEqual(v["core_failed"], ["b"])
        self.assertFalse(v["clean"])

    def test_a_stock_with_nothing_judged_is_not_clean(self):
        self.assertFalse(N.verdict([{"key": "a", "pass": None, "core": False}])["clean"])

    def test_passing_the_side_rules_with_the_core_unjudged_is_not_a_pass(self):
        # Without a benchmark the whole relative half of the screen goes unjudged, and
        # a stock that cleared two hygiene checks would otherwise be reported as having
        # passed Neff's screen. It has not been put to it.
        v = N.verdict([{"key": "pe_floor", "pass": True, "core": False},
                       {"key": "growth", "pass": True, "core": False},
                       {"key": "rel_pe", "pass": None, "core": True},
                       {"key": "trr", "pass": None, "core": True}])
        self.assertEqual((v["passed"], v["judged"]), (2, 2))
        self.assertFalse(v["clean"])
        self.assertEqual(v["core_unjudged"], ["rel_pe", "trr"])

    def test_a_clean_sweep_needs_both_core_tests_to_have_run_and_passed(self):
        v = N.verdict([{"key": "pe_floor", "pass": True, "core": False},
                       {"key": "rel_pe", "pass": True, "core": True},
                       {"key": "trr", "pass": True, "core": True}])
        self.assertTrue(v["clean"])


class Thresholds(unittest.TestCase):
    def test_the_defaults_are_neffs_own_numbers(self):
        th = N.thresholds({})
        self.assertEqual(th["rel_pe_low"], 0.40)
        self.assertEqual(th["rel_pe_high"], 0.60)
        self.assertEqual(th["min_growth"], 0.07)
        self.assertEqual(th["trr_multiple"], 2.0)

    def test_config_overrides_one_dial_and_leaves_the_rest(self):
        th = N.thresholds({"min_growth": 0.10})
        self.assertEqual(th["min_growth"], 0.10)
        self.assertEqual(th["trr_multiple"], 2.0)

    def test_a_malformed_dial_falls_back_rather_than_crashing(self):
        self.assertEqual(N.thresholds({"min_growth": "soon"})["min_growth"], 0.07)

    def test_null_min_roe_is_off_and_not_the_default(self):
        self.assertIsNone(N.thresholds({"min_roe": None})["min_roe"])
        self.assertEqual(N.thresholds({})["min_roe"], 0.15)


class Benchmark(unittest.TestCase):
    def test_a_market_with_nothing_set_is_not_ready_and_does_not_raise(self):
        with TempDB() as db:
            b = N.benchmark(db.conn, "us")
            self.assertFalse(b["ready"])
            self.assertIsNone(b["source"])
            self.assertIsNone(b["total_return_ratio"])

    def test_config_supplies_one_per_market(self):
        with TempDB() as db:
            CFG._cache = {"neff": {"benchmarks": {
                "in": {"label": "an index", "pe": 20.0, "yield": 0.01, "growth": 0.10}}}}
            self.assertTrue(N.benchmark(db.conn, "in")["ready"])
            self.assertFalse(N.benchmark(db.conn, "us")["ready"])

    def test_the_market_total_return_ratio_is_derived_not_stored(self):
        with TempDB() as db:
            N.save(db.conn, "us", "", {"pe": 20.0, "yield": 0.01, "growth": 0.10})
            self.assertAlmostEqual(N.benchmark(db.conn, "us")["total_return_ratio"],
                                   11.0 / 20.0)

    def test_what_was_saved_on_the_screen_beats_config(self):
        # An index multiple moves weekly; a figure you can only change by editing a file
        # and restarting is a figure that goes stale without anyone noticing.
        with TempDB() as db:
            CFG._cache = {"neff": {"benchmarks": {
                "us": {"pe": 20.0, "yield": 0.01, "growth": 0.10}}}}
            N.save(db.conn, "us", "", {"pe": 25.0})
            b = N.benchmark(db.conn, "us")
            self.assertEqual(b["pe"], 25.0)
            self.assertEqual(b["yield"], 0.01)         # untouched field still from config
            self.assertEqual(b["source"], "saved on this screen")

    def test_a_benchmark_carries_what_it_is_and_when_it_was_measured(self):
        with TempDB() as db:
            N.save(db.conn, "us", "", {"label": "an index", "asof": "2026-11-23"})
            b = N.benchmark(db.conn, "us")
            self.assertEqual(b["label"], "an index")
            self.assertEqual(b["asof"], "2026-11-23")


class StoredInputs(unittest.TestCase):
    def test_a_field_the_screen_does_not_know_is_refused(self):
        with TempDB() as db:
            N.save(db.conn, "us", "AAA", {"price": 10.0, "nonsense": 1.0})
            self.assertEqual(N.stored(db.conn, "us")["AAA"], {"price": 10.0})

    def test_clearing_a_box_removes_the_override_rather_than_storing_a_blank(self):
        with TempDB() as db:
            N.save(db.conn, "us", "AAA", {"price": 10.0})
            N.save(db.conn, "us", "AAA", {"price": ""})
            self.assertEqual(N.stored(db.conn, "us").get("AAA", {}), {})

    def test_markets_do_not_see_each_others_inputs(self):
        with TempDB() as db:
            N.save(db.conn, "us", "AAA", {"price": 10.0})
            self.assertNotIn("AAA", N.stored(db.conn, "in"))

    def test_remove_forgets_everything_about_one_ticker(self):
        with TempDB() as db:
            N.save(db.conn, "us", "AAA", {"price": 10.0, "eps": 2.0})
            N.save(db.conn, "us", "BBB", {"price": 5.0})
            N.remove(db.conn, "us", "aaa")
            self.assertNotIn("AAA", N.stored(db.conn, "us"))
            self.assertIn("BBB", N.stored(db.conn, "us"))

    def test_a_ticker_may_not_carry_the_benchmarks_fields(self):
        with TempDB() as db:
            N.save(db.conn, "us", "AAA", {"yield": 0.05})
            self.assertEqual(N.stored(db.conn, "us").get("AAA", {}), {})

    def test_text_only_belongs_to_the_market_row(self):
        with TempDB() as db:
            N.save(db.conn, "us", "AAA", {"label": "nope"})
            self.assertEqual(N.stored(db.conn, "us").get("AAA", {}), {})


class Growth(unittest.TestCase):
    def test_your_estimates_beat_everything_on_file(self):
        with TempDB() as db:
            facts(db, "AAA", "2023-03-31", eps_diluted=1.0)
            facts(db, "AAA", "2025-03-31", eps_diluted=4.0)
            ins, src = N.resolve(db.conn, "AAA", 100.0,
                                 {"eps_fy1": 10.0, "eps_fy2": 11.0})
            self.assertAlmostEqual(ins["growth"], 0.10)
            self.assertEqual(src["growth"], "your EPS estimates")
            self.assertTrue(ins["growth_is_forward"])

    def test_without_an_estimate_it_falls_back_and_says_it_is_looking_backwards(self):
        with TempDB() as db:
            facts(db, "AAA", "2023-03-31", eps_diluted=10.0)
            facts(db, "AAA", "2024-03-31", eps_diluted=11.0)
            facts(db, "AAA", "2025-03-31", eps_diluted=12.1)
            ins, src = N.resolve(db.conn, "AAA", 100.0, {})
            self.assertAlmostEqual(ins["growth"], 0.10)
            self.assertFalse(ins["growth_is_forward"])
            self.assertIn("CAGR", src["growth"])

    def test_revenue_growth_is_the_last_resort_and_admits_it_is_not_earnings(self):
        with TempDB() as db:
            facts(db, "AAA", revenue_growth=0.09)
            ins, src = N.resolve(db.conn, "AAA", 100.0, {})
            self.assertAlmostEqual(ins["growth"], 0.09)
            self.assertIn("not earnings", src["growth"])

    def test_a_derived_rate_off_a_trough_is_capped_and_the_raw_one_is_kept(self):
        with TempDB() as db:
            facts(db, "AAA", "2023-03-31", eps_diluted=0.70)
            facts(db, "AAA", "2025-03-31", eps_diluted=74.33)
            ins, src = N.resolve(db.conn, "AAA", 100.0, {})
            self.assertEqual(ins["growth"], N.DEFAULTS["growth_cap"])
            self.assertGreater(ins["growth_uncapped"], 8.0)
            self.assertIn("capped", src["growth"])

    def test_a_rate_you_typed_is_never_capped(self):
        with TempDB() as db:
            ins, src = N.resolve(db.conn, "AAA", 100.0, {"growth": 4.0})
            self.assertEqual(ins["growth"], 4.0)
            self.assertEqual(src["growth"], "yours")

    def test_a_capped_row_carries_the_reason_on_its_face(self):
        with TempDB() as db:
            facts(db, "AAA", "2023-03-31", eps_diluted=0.70)
            facts(db, "AAA", "2025-03-31", eps_diluted=74.33)
            r = N.screen_one(db.conn, "AAA", 100.0)
            self.assertTrue(any("cap" in c for c in r["caveats"]))


class ResolvingInputs(unittest.TestCase):
    def test_what_you_type_wins_over_the_data(self):
        with TempDB() as db:
            facts(db, "AAA", eps_diluted=5.0)
            ins, src = N.resolve(db.conn, "AAA", 100.0, {"price": 50.0, "eps": 2.0})
            self.assertEqual((ins["price"], ins["eps"]), (50.0, 2.0))
            self.assertEqual(src["price"], "yours")
            self.assertEqual(src["eps"], "yours")

    def test_eps_falls_back_to_what_the_stored_pe_implies(self):
        with TempDB() as db:
            facts(db, "AAA", pe=20.0)
            ins, src = N.resolve(db.conn, "AAA", 100.0, {})
            self.assertAlmostEqual(ins["eps"], 5.0)
            self.assertIn("implied", src["eps"])

    def test_the_dividend_comes_back_as_an_amount_per_share(self):
        with TempDB() as db:
            facts(db, "AAA", dividend_yield=0.04)
            ins, _ = N.resolve(db.conn, "AAA", 100.0, {})
            self.assertAlmostEqual(ins["dividend"], 4.0)

    def test_a_covered_company_with_no_yield_on_file_pays_nothing(self):
        # The source omits the field for a non-payer rather than writing a zero, so for
        # a company it covers in full, absence is the answer — otherwise every non-payer
        # sits unjudged on the one rule it plainly fails.
        with TempDB() as db:
            facts(db, "AAA", market_cap=1e9, pe=20.0)
            ins, src = N.resolve(db.conn, "AAA", 100.0, {})
            self.assertEqual(ins["dividend"], 0.0)
            self.assertEqual(src["dividend"], N.NO_DIVIDEND)

    def test_a_company_the_source_does_not_cover_keeps_an_unknown_dividend(self):
        with TempDB() as db:
            facts(db, "AAA", eps_diluted=5.0)
            ins, _ = N.resolve(db.conn, "AAA", 100.0, {})
            self.assertIsNone(ins["dividend"])

    def test_nothing_on_file_produces_blanks_rather_than_an_error(self):
        with TempDB() as db:
            r = N.screen_one(db.conn, "NOSUCH", None, {})
            self.assertIsNone(r["pe"])
            self.assertEqual(r["verdict"]["judged"], 0)


class TheWholeScreen(unittest.TestCase):
    def seed(self, db):
        db.position("AAA", 10, 100.0)
        facts(db, "AAA", eps_diluted=10.0, dividend_yield=0.03, roe=0.20)
        db.position("FUND", 5, 500.0, asset="mf")      # no earnings of its own
        N.save(db.conn, "us", "", {"pe": 20.0, "yield": 0.01, "growth": 0.10})

    def test_a_holding_is_screened_from_its_own_mark(self):
        with TempDB() as db:
            self.seed(db)
            r = {x["ticker"]: x for x in N.results(db.conn, "us")["rows"]}["AAA"]
            self.assertAlmostEqual(r["inputs"]["price"], 100.0)
            self.assertAlmostEqual(r["pe"], 10.0)
            self.assertAlmostEqual(r["relative_pe"], 0.5)
            self.assertTrue(r["held"])

    def test_a_fund_is_set_aside_with_a_reason_rather_than_screened(self):
        # A ratio built on earnings growth says nothing about a basket, and printing a
        # blank row where a holding used to be reads as a bug.
        with TempDB() as db:
            self.seed(db)
            res = N.results(db.conn, "us")
            self.assertIn("FUND", [r["ticker"] for r in res["not_applicable"]])
            self.assertNotIn("FUND", [r["ticker"] for r in res["rows"]])

    def test_the_sector_an_etf_is_classified_under_sets_it_aside_too(self):
        with TempDB() as db:
            self.seed(db)
            CFG._cache = {"ticker_sectors": {"ETF": "broad_etf"}}
            db.position("ETF", 2, 300.0)
            res = N.results(db.conn, "us")
            self.assertIn("ETF", [r["ticker"] for r in res["not_applicable"]])

    def test_a_stock_you_do_not_own_can_be_added_to_the_screen(self):
        with TempDB() as db:
            self.seed(db)
            N.save(db.conn, "us", "ZZZ", {"price": 50.0, "eps": 5.0, "dividend": 1.0})
            r = {x["ticker"]: x for x in N.results(db.conn, "us")["rows"]}["ZZZ"]
            self.assertFalse(r["held"])
            self.assertAlmostEqual(r["pe"], 10.0)
            self.assertAlmostEqual(r["dividend_yield"], 0.02)

    def test_a_typed_price_asks_what_if_without_touching_the_holding(self):
        with TempDB() as db:
            self.seed(db)
            N.save(db.conn, "us", "AAA", {"price": 60.0})
            r = {x["ticker"]: x for x in N.results(db.conn, "us")["rows"]}["AAA"]
            self.assertAlmostEqual(r["pe"], 6.0)
            self.assertEqual(r["sources"]["price"], "yours")
            self.assertEqual(db.conn.execute(
                "SELECT price FROM positions WHERE ticker='AAA'").fetchone()[0], 100.0)

    def test_clearing_the_override_puts_the_holding_back_as_it_was(self):
        with TempDB() as db:
            self.seed(db)
            N.save(db.conn, "us", "AAA", {"price": 60.0})
            N.remove(db.conn, "us", "AAA")
            r = {x["ticker"]: x for x in N.results(db.conn, "us")["rows"]}["AAA"]
            self.assertAlmostEqual(r["inputs"]["price"], 100.0)

    def test_the_rules_the_screen_reports_are_the_ones_it_ran(self):
        with TempDB() as db:
            self.seed(db)
            res = N.results(db.conn, "us")
            named = [r["key"] for r in res["rules"]]
            ran = [r["key"] for r in res["rows"][0]["rules"]]
            self.assertEqual(named, ran)

    def test_an_empty_market_is_an_empty_screen_not_an_error(self):
        with TempDB() as db:
            res = N.results(db.conn, "in")
            self.assertEqual(res["rows"], [])
            self.assertFalse(res["benchmark"]["ready"])


class Migration(unittest.TestCase):
    def test_the_table_appears_on_a_database_that_predates_it(self):
        with TempDB() as db:
            db.conn.execute("DROP TABLE screen_inputs")
            db.conn.commit()
            changed = db.D.migrate(db.conn)
            self.assertIn("screen_inputs", changed)
            self.assertEqual(N.stored(db.conn, "us"), {})

    def test_migrating_twice_does_nothing_the_second_time(self):
        with TempDB() as db:
            self.assertEqual(db.D.migrate(db.conn), [])
