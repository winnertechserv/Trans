# SPDX-License-Identifier: Apache-2.0
"""Intrinsic value, four ways.

The thing worth guarding here is not the arithmetic — it is the restraint. Every one of
these formulas will happily return a confident number from inputs that cannot support
one: a negative owner-earnings stream, a growth rate above the discount rate, a single
peak-cycle EPS. A valuation screen that quietly prints those is worse than no screen,
because a figure on a dashboard reads as a fact. So most of what follows checks that a
figure is *withheld*, and that the reason travels with the gap.
"""
import unittest
from tests.fixtures import TempDB  # noqa: F401
import valuation as V


def facts(db, ticker, year, **metrics):
    """Write one fiscal year of valuation inputs."""
    for m, v in metrics.items():
        db.conn.execute(
            "INSERT OR REPLACE INTO fundamentals(ticker,asof,metric,value,text_value)"
            " VALUES(?,?,?,?,NULL)", (ticker, year, m, v))
    db.conn.commit()


# A clean three-year series whose owner earnings compound at exactly 5%: operating cash
# flow less capex gives 1000 -> 1050 -> 1102.5, and pre-tax income plus D&A less capex
# lands on the same 1102.5, so each formula's input is a round number to check against.
CLEAN = [
    ("2023-12-31", dict(operating_cash_flow=1100.0, capex=100.0, pretax_income=900.0,
                        depreciation_amortisation=200.0, eps_diluted=8.0,
                        shares_diluted=100.0)),
    ("2024-12-31", dict(operating_cash_flow=1155.0, capex=105.0, pretax_income=945.0,
                        depreciation_amortisation=210.0, eps_diluted=9.0,
                        shares_diluted=100.0)),
    ("2025-12-31", dict(operating_cash_flow=1212.75, capex=110.25, pretax_income=992.25,
                        depreciation_amortisation=220.5, eps_diluted=10.0,
                        shares_diluted=100.0)),
]


def seed(db, ticker="XYZ", series=CLEAN):
    for year, m in series:
        facts(db, ticker, year, **m)


class Assumptions(unittest.TestCase):
    def test_the_defaults_stand_when_config_says_nothing(self):
        a = V.assumptions({})
        self.assertEqual(a["discount_rate"], 0.10)
        self.assertEqual(a["terminal_growth"], 0.025)
        self.assertEqual(a["years"], 10)
        self.assertEqual(a["growth"], {})

    def test_config_overrides_a_dial(self):
        a = V.assumptions({"discount_rate": 0.08, "years": 5})
        self.assertEqual(a["discount_rate"], 0.08)
        self.assertEqual(a["years"], 5)
        self.assertEqual(a["terminal_growth"], 0.025)   # untouched dials keep defaults

    def test_a_malformed_dial_falls_back_rather_than_crashing(self):
        # A typo in config.json must not take the whole dashboard down with it.
        a = V.assumptions({"discount_rate": "ten percent"})
        self.assertEqual(a["discount_rate"], 0.10)

    def test_an_absurd_projection_window_is_clamped(self):
        self.assertEqual(V.assumptions({"years": 9000})["years"], 50)
        self.assertEqual(V.assumptions({"years": 0})["years"], 1)

    def test_per_ticker_growth_overrides_are_upper_cased(self):
        self.assertEqual(V.assumptions({"growth": {"acme": 0.06}})["growth"],
                         {"ACME": 0.06})


class Cagr(unittest.TestCase):
    def test_a_flat_series_compounds_at_zero(self):
        self.assertAlmostEqual(V.cagr([100.0, 100.0, 100.0]), 0.0)

    def test_doubling_over_two_periods(self):
        self.assertAlmostEqual(V.cagr([100.0, 0.0 + 141.4213562, 200.0]), 2 ** 0.5 - 1)

    def test_one_point_has_no_rate(self):
        self.assertIsNone(V.cagr([100.0]))

    def test_a_series_that_crosses_zero_has_no_compound_rate(self):
        # Not a rate of -300%; there is simply no compound rate through a sign change,
        # and inventing one would feed a confident number into every formula downstream.
        self.assertIsNone(V.cagr([-50.0, 100.0]))
        self.assertIsNone(V.cagr([100.0, -50.0]))

    def test_gaps_are_skipped_not_treated_as_zero(self):
        self.assertAlmostEqual(V.cagr([100.0, None, 121.0]), 0.1)


class History(unittest.TestCase):
    def test_owner_earnings_are_cash_flow_less_capex(self):
        with TempDB() as db:
            seed(db)
            h = V.history(db.conn, "XYZ")
            self.assertEqual([r["asof"] for r in h],
                             ["2023-12-31", "2024-12-31", "2025-12-31"])
            self.assertAlmostEqual(h[0]["owner_earnings"], 1000.0)
            self.assertAlmostEqual(h[-1]["owner_earnings"], 1102.5)

    def test_pretax_owner_earnings_add_back_depreciation(self):
        with TempDB() as db:
            seed(db)
            h = V.history(db.conn, "XYZ")
            self.assertAlmostEqual(h[-1]["pretax_owner_earnings"], 1102.5)

    def test_a_missing_input_leaves_the_derived_figure_empty(self):
        with TempDB() as db:
            facts(db, "XYZ", "2025-12-31", operating_cash_flow=1000.0)
            h = V.history(db.conn, "XYZ")
            self.assertIsNone(h[0]["owner_earnings"])          # no capex to subtract
            self.assertIsNone(h[0]["pretax_owner_earnings"])

    def test_a_ticker_with_nothing_on_file_has_no_history(self):
        with TempDB() as db:
            self.assertEqual(V.history(db.conn, "XYZ"), [])


class Growth(unittest.TestCase):
    def test_owner_earnings_lead(self):
        with TempDB() as db:
            seed(db)
            g, src, clamped = V.growth(db.conn, "XYZ", a=V.assumptions({}))
            self.assertAlmostEqual(g, 0.05)
            self.assertEqual(src, "owner-earnings CAGR")
            self.assertFalse(clamped)

    def test_a_config_override_beats_the_filings(self):
        with TempDB() as db:
            seed(db)
            g, src, _ = V.growth(db.conn, "XYZ",
                                 a=V.assumptions({"growth": {"XYZ": 0.03}}))
            self.assertAlmostEqual(g, 0.03)
            self.assertEqual(src, "config override")

    def test_eps_stands_in_when_owner_earnings_cannot_compound(self):
        with TempDB() as db:
            # capex swamps cash flow in the first year, so owner earnings start negative
            # and have no compound rate. EPS still does, and the source says which.
            facts(db, "XYZ", "2024-12-31", operating_cash_flow=100.0, capex=500.0,
                  eps_diluted=4.0, shares_diluted=100.0)
            facts(db, "XYZ", "2025-12-31", operating_cash_flow=900.0, capex=100.0,
                  eps_diluted=4.4, shares_diluted=100.0)
            g, src, _ = V.growth(db.conn, "XYZ", a=V.assumptions({}))
            self.assertAlmostEqual(g, 0.10)
            self.assertEqual(src, "diluted-EPS CAGR")

    def test_reported_revenue_growth_is_the_last_resort(self):
        with TempDB() as db:
            facts(db, "XYZ", "2025-12-31", operating_cash_flow=900.0, capex=100.0,
                  shares_diluted=100.0)
            facts(db, "XYZ", "2025-12-31", revenue_growth=0.07)
            g, src, _ = V.growth(db.conn, "XYZ", a=V.assumptions({}))
            self.assertAlmostEqual(g, 0.07)
            self.assertEqual(src, "reported revenue growth")

    def test_a_cyclical_recovery_is_clamped_not_extrapolated(self):
        with TempDB() as db:
            # A real memory maker's shape: EPS 0.70 -> 7.59 -> 74.33. Compounding a trough-to-peak
            # recovery into a perpetuity is how a valuation ends up off by 10x.
            for y, (cfo, cap, eps) in zip(("2024", "2025", "2026"),
                                          ((100.0, 90.0, 0.70), (200.0, 90.0, 7.59),
                                           (900.0, 90.0, 74.33))):
                facts(db, "CYC", f"{y}-12-31", operating_cash_flow=cfo, capex=cap,
                      eps_diluted=eps, shares_diluted=100.0)
            g, _src, clamped = V.growth(db.conn, "CYC", a=V.assumptions({}))
            self.assertTrue(clamped)
            self.assertAlmostEqual(g, 0.15)

    def test_a_collapse_is_clamped_on_the_other_side_too(self):
        with TempDB() as db:
            for y, cfo in (("2024", 1000.0), ("2025", 200.0)):
                facts(db, "XYZ", f"{y}-12-31", operating_cash_flow=cfo, capex=100.0,
                      shares_diluted=100.0)
            g, _src, clamped = V.growth(db.conn, "XYZ", a=V.assumptions({}))
            self.assertTrue(clamped)
            self.assertAlmostEqual(g, -0.15)

    def test_nothing_on_file_yields_no_rate_at_all(self):
        with TempDB() as db:
            self.assertEqual(V.growth(db.conn, "XYZ", a=V.assumptions({})),
                             (None, None, False))


class Dcf(unittest.TestCase):
    A = dict(discount_rate=0.10, terminal_growth=0.025, years=2)

    def test_two_flat_years_plus_a_perpetuity(self):
        # 1000/1.1 + 1000/1.1^2 + (1000 x 1.025 / 0.075)/1.1^2 = 13,030.303, over 100
        # shares. Worked by hand so a refactor that changes the discounting is caught.
        v, note, _c = V._dcf(1000.0, 100.0, 0.0, self.A)
        self.assertIsNone(note)
        self.assertAlmostEqual(v, 130.30303, places=4)

    def test_negative_owner_earnings_are_refused_with_the_reason(self):
        v, note, _c = V._dcf(-500.0, 100.0, 0.05, self.A)
        self.assertIsNone(v)
        self.assertIn("capex exceeds operating cash flow", note)

    def test_a_terminal_rate_at_or_above_the_hurdle_is_refused(self):
        # Otherwise the perpetuity denominator is zero or negative and the "value" is
        # infinite or, worse, a large negative number that still renders.
        a = dict(discount_rate=0.05, terminal_growth=0.05, years=5)
        v, note, _c = V._dcf(1000.0, 100.0, 0.0, a)
        self.assertIsNone(v)
        self.assertIn("must exceed terminal growth", note)

    def test_a_lender_is_not_told_its_capex_is_too_high(self):
        # Bajaj Finance: about -66,000 crore of operating cash flow against 961 crore of
        # capex. "Capex exceeds operating cash flow" is true as arithmetic and false as
        # an explanation, and the real one is more useful — owner earnings are not a
        # measure that transfers to a balance-sheet business.
        why = V.negative_oe_reason(-657_510_000_000.0)
        v, note, _c = V._dcf(-667_120_000_000.0, 1e9, 0.05, self.A, why)
        self.assertIsNone(v)
        self.assertIn("lender", note)
        self.assertNotIn("capex exceeds", note)

    def test_a_company_outspending_its_cash_flow_still_gets_the_capex_reason(self):
        why = V.negative_oe_reason(12_000_000_000.0)
        self.assertEqual(why, V.CAPEX_HEAVY)
        self.assertIn("capex exceeds", V._dcf(-1.0, 100.0, 0.05, self.A, why)[1])

    def test_no_share_count_means_no_per_share_figure(self):
        self.assertIsNone(V._dcf(1000.0, None, 0.05, self.A)[0])
        self.assertIsNone(V._dcf(1000.0, 0, 0.05, self.A)[0])

    def test_a_shrinking_business_still_values_but_says_so(self):
        v, note, caveat = V._dcf(1000.0, 100.0, -0.05, self.A)
        self.assertIsNotNone(v)
        self.assertIsNone(note)
        self.assertIn("shrinking", caveat)


class Gordon(unittest.TestCase):
    A = dict(discount_rate=0.10, terminal_growth=0.025, years=10)

    def test_the_textbook_case(self):
        v, note, caveat = V._gordon(1000.0, 100.0, 0.05, self.A)
        self.assertIsNone(note)
        self.assertIsNone(caveat)
        self.assertAlmostEqual(v, 210.0)            # 1000 x 1.05 / 0.05 / 100

    def test_growth_above_the_hurdle_falls_back_to_the_sustainable_rate(self):
        # The honest alternative to a divergent perpetuity is the only growth a business
        # can actually sustain forever — and saying that is what the caveat is for.
        v, note, caveat = V._gordon(1000.0, 100.0, 0.15, self.A)
        self.assertIsNone(note)
        self.assertAlmostEqual(v, 136.66667, places=4)   # 1000 x 1.025 / 0.075 / 100
        self.assertIn("sustainable", caveat)

    def test_growth_just_under_the_hurdle_prints_but_is_called_unusable(self):
        # The formula's worst neighbourhood. A real holding landed 0.19 points under a
        # 10% hurdle and Gordon valued it at 25x what the DCF made of the same owner
        # earnings. The figure is arithmetically correct, so it is not withheld — but it
        # does not get to sit in a table unqualified either.
        v, note, caveat = V._gordon(1000.0, 100.0, 0.098, self.A)
        self.assertIsNone(note)
        self.assertGreater(v, 5000.0)
        self.assertIn("unusable this close", caveat)

    def test_a_comfortable_gap_needs_no_caveat(self):
        self.assertIsNone(V._gordon(1000.0, 100.0, 0.06, self.A)[2])

    def test_it_gives_up_when_even_the_terminal_rate_clears_the_hurdle(self):
        a = dict(discount_rate=0.02, terminal_growth=0.025, years=10)
        v, note, _c = V._gordon(1000.0, 100.0, 0.15, a)
        self.assertIsNone(v)
        self.assertIn("neither", note)

    def test_negative_owner_earnings_are_refused(self):
        self.assertIsNone(V._gordon(-1.0, 100.0, 0.05, self.A)[0])


class Graham(unittest.TestCase):
    def test_the_formula_as_graham_wrote_it(self):
        v, note, caveat = V._graham(10.0, 0.05)
        self.assertIsNone(note)
        self.assertIsNone(caveat)
        self.assertAlmostEqual(v, 185.0)            # 10 x (8.5 + 2 x 5)

    def test_a_loss_making_year_has_no_graham_value(self):
        v, note, _c = V._graham(-2.0, 0.05)
        self.assertIsNone(v)
        self.assertIn("negative", note)

    def test_a_decline_steep_enough_to_invert_the_multiplier_is_refused(self):
        # 8.5 + 2(-10) = -11.5. The formula does not stop at zero; this does.
        v, note, _c = V._graham(10.0, -0.10)
        self.assertIsNone(v)
        self.assertIn("8.5 + 2g", note)

    def test_an_extreme_multiple_still_prints_but_is_flagged(self):
        v, note, caveat = V._graham(10.0, 0.12)
        self.assertIsNone(note)
        self.assertAlmostEqual(v, 325.0)            # 10 x 32.5
        self.assertIn("peak-cycle", caveat)


class TenCap(unittest.TestCase):
    def test_ten_times_pretax_owner_earnings(self):
        v, note, _c = V._ten_cap(500.0, 100.0)
        self.assertIsNone(note)
        self.assertAlmostEqual(v, 50.0)

    def test_a_missing_depreciation_figure_withholds_rather_than_assuming_zero(self):
        # history() leaves pre-tax owner earnings empty when D&A is untagged. Treating
        # that as zero would understate the figure and nothing on screen would say so.
        v, note, _c = V._ten_cap(None, 100.0)
        self.assertIsNone(v)
        self.assertIn("depreciation", note)

    def test_a_pretax_loss_is_refused(self):
        self.assertIsNone(V._ten_cap(-10.0, 100.0)[0])


class Value(unittest.TestCase):
    def test_all_four_land_on_the_clean_series(self):
        with TempDB() as db:
            seed(db)
            r = V.value(db.conn, "XYZ", price=200.0, a=V.assumptions({}))
            m = r["methods"]
            for k in V.METHODS:
                self.assertIsNotNone(m[k]["per_share"], k)
                self.assertIsNone(m[k]["note"], k)
            # the three closed forms, by hand against owner earnings of 1102.5 and g=5%
            self.assertAlmostEqual(m["gordon"]["per_share"], 231.525)
            self.assertAlmostEqual(m["graham"]["per_share"], 185.0)
            self.assertAlmostEqual(m["ten_cap"]["per_share"], 110.25)

    def test_the_median_margin_and_spread_are_consistent_with_the_four(self):
        with TempDB() as db:
            seed(db)
            r = V.value(db.conn, "XYZ", price=200.0, a=V.assumptions({}))
            vals = sorted(m["per_share"] for m in r["methods"].values())
            self.assertAlmostEqual(r["median"], (vals[1] + vals[2]) / 2)
            self.assertAlmostEqual(r["buy_below"], r["median"] * 0.75)
            self.assertAlmostEqual(r["spread"], vals[-1] / vals[0])
            self.assertAlmostEqual(r["upside"], r["median"] / 200.0 - 1)

    def test_the_inputs_that_produced_the_figures_come_back_with_them(self):
        # A valuation nobody can check is a rumour. Every dial and every input travels
        # with the answer so the screen can show its working.
        with TempDB() as db:
            seed(db)
            i = V.value(db.conn, "XYZ", price=200.0, a=V.assumptions({}))["inputs"]
            self.assertEqual(i["asof"], "2025-12-31")
            self.assertEqual(i["years_of_history"], 3)
            self.assertAlmostEqual(i["owner_earnings"], 1102.5)
            self.assertAlmostEqual(i["owner_earnings_per_share"], 11.025)
            self.assertAlmostEqual(i["growth"], 0.05)
            self.assertEqual(i["growth_source"], "owner-earnings CAGR")
            self.assertEqual(i["discount_rate"], 0.10)

    def test_nothing_on_file_withholds_every_figure_and_says_why(self):
        with TempDB() as db:
            r = V.value(db.conn, "XYZ", price=10.0, a=V.assumptions({}))
            self.assertIsNone(r["median"])
            self.assertIn("no cash-flow figures", r["note"])
            for k in V.METHODS:
                self.assertIsNone(r["methods"][k]["per_share"])
                self.assertEqual(r["methods"][k]["note"], "no inputs")

    def test_a_business_burning_cash_is_valued_only_where_it_can_be(self):
        # Oracle's shape in FY2026: capex far above operating cash flow. The two
        # owner-earnings formulas refuse; Graham still has positive EPS to work with.
        with TempDB() as db:
            for y, (cfo, cap, eps) in zip(("2024", "2025", "2026"),
                                          ((1000.0, 300.0, 3.0), (1100.0, 900.0, 4.0),
                                           (1200.0, 2500.0, 5.0))):
                facts(db, "ORX", f"{y}-05-31", operating_cash_flow=cfo, capex=cap,
                      eps_diluted=eps, shares_diluted=100.0)
            r = V.value(db.conn, "ORX", price=50.0, a=V.assumptions({}))
            self.assertIsNone(r["methods"]["owner_earnings_dcf"]["per_share"])
            self.assertIn("negative", r["methods"]["owner_earnings_dcf"]["note"])
            self.assertIsNone(r["methods"]["gordon"]["per_share"])
            self.assertIsNotNone(r["methods"]["graham"]["per_share"])
            self.assertIsNotNone(r["median"])      # a partial answer is still an answer

    def test_a_history_with_no_derivable_growth_withholds_everything(self):
        with TempDB() as db:
            facts(db, "XYZ", "2025-12-31", operating_cash_flow=900.0, capex=100.0,
                  shares_diluted=100.0, eps_diluted=5.0)
            r = V.value(db.conn, "XYZ", price=50.0, a=V.assumptions({}))
            self.assertIn("no growth rate", r["note"])
            self.assertIsNone(r["median"])


class Results(unittest.TestCase):
    def test_a_fund_or_coin_is_listed_as_not_applicable_rather_than_valued(self):
        # Dropping it would read as a bug; valuing it would be worse. An index fund has
        # no owner earnings and saying so is the honest answer.
        with TempDB() as db:
            db.buy("ZZC", "2024-01-02", 1.0, 40000.0, asset="crypto")
            db.position("ZZC", 1.0, 50000.0, asset="crypto")
            res = V.results(db.conn, market="us")
            row = next(r for r in res["rows"] if r["ticker"] == "ZZC")
            self.assertTrue(row["skipped"])
            self.assertIsNone(row["median"])
            self.assertIn("no owner earnings", row["note"])
            self.assertEqual(row["methods"]["gordon"]["note"], "not applicable")

    def test_an_ordinary_holding_is_valued_and_priced_from_its_position(self):
        with TempDB() as db:
            seed(db, "XYZ")
            db.buy("XYZ", "2024-01-02", 10.0, 100.0)
            db.position("XYZ", 10.0, 200.0)
            res = V.results(db.conn, market="us")
            row = next(r for r in res["rows"] if r["ticker"] == "XYZ")
            self.assertFalse(row["skipped"])
            self.assertAlmostEqual(row["price"], 200.0)
            self.assertIsNotNone(row["median"])

    def test_the_assumptions_and_method_list_ship_with_the_rows(self):
        with TempDB() as db:
            db.position("XYZ", 1.0, 10.0)
            res = V.results(db.conn, market="us")
            self.assertEqual([m["key"] for m in res["methods"]], list(V.METHODS))
            self.assertIn("discount_rate", res["assumptions"])
            self.assertTrue(all(m["label"] and m["detail"] for m in res["methods"]))


class IndiaFeed(unittest.TestCase):
    """app/in_valuations.py — the Yahoo pull that gives Indian holdings their inputs.

    The network half is not tested here; what matters is that the module stays
    importable and honest on a machine with no TradingAgents venv, picks the right
    holdings, and maps Yahoo's row labels onto the metric names valuation.py reads.
    """

    def test_it_asks_only_for_the_six_lines_the_engine_consumes(self):
        import in_valuations as IV
        self.assertEqual(sorted(m for m, _w, _f in IV.ROW_MAP.values()),
                         sorted(V.INPUT_METRICS))

    def test_capex_is_the_only_line_taken_as_a_magnitude(self):
        # Yahoo reports capital expenditure as a negative cash outflow; valuation.py
        # subtracts it, so a sign slip here would add capex to owner earnings instead.
        import in_valuations as IV
        flipped = [m for m, _w, f in IV.ROW_MAP.values() if f]
        self.assertEqual(flipped, ["capex"])

    def test_every_row_comes_from_a_statement_the_worker_actually_fetches(self):
        import in_valuations as IV
        self.assertEqual({w for _m, w, _f in IV.ROW_MAP.values()},
                         {"cashflow", "income_stmt"})

    def test_only_indian_equity_holdings_are_fetched(self):
        # Funds, bonds and SGBs have no cash flow statement of their own, and US
        # holdings come from SEC facts instead. Either would be a wasted round trip and
        # a row of nonsense in the table.
        import in_valuations as IV
        with TempDB() as db:
            db.position("DIXON", 10, 100.0, broker="zerodha", currency="INR",
                        exchange="NSE")
            db.position("INF123", 5, 50.0, broker="zerodha", currency="INR", asset="mf")
            db.position("SGBX", 5, 50.0, broker="zerodha", currency="INR", asset="sgb")
            db.position("MSFT", 1, 400.0)
            self.assertEqual(IV.holdings(db.conn), [("DIXON", "DIXON.NS")])

    def test_a_bse_holding_gets_the_bse_suffix(self):
        import in_valuations as IV
        with TempDB() as db:
            db.position("ABC", 1, 10.0, broker="zerodha", currency="INR", exchange="BSE")
            self.assertEqual(IV.holdings(db.conn), [("ABC", "ABC.BO")])

    def test_no_virtualenv_is_reported_rather_than_crashing(self):
        # A clone without TradingAgents is a normal state, not a broken one. TempDB
        # empties the config cache, which is also what a machine with no venv looks
        # like — and it keeps this test off the network, which a unit suite has no
        # business touching.
        import in_valuations as IV
        with TempDB():
            self.assertIsNone(IV.venv_python())
            rows, problems = IV.fetch([("DIXON", "DIXON.NS")])
            self.assertEqual(rows, [])
            self.assertIn("virtualenv", " ".join(problems.values()))


class MaintenanceCapex(unittest.TestCase):
    """The one assumption that moves answers by multiples.

    Buffett subtracts only the capex needed to hold position; no filing splits it out,
    so this is a judgement with three defensible settings. These tests pin the three
    and, more importantly, pin the refusal to guess when the chosen one cannot be
    computed — a silent fall back to total capex would move a figure several-fold with
    nothing on screen saying so.
    """

    def test_total_subtracts_every_dollar_of_capex(self):
        self.assertEqual(V.maintenance_capex(500.0, 200.0, "total"), 500.0)

    def test_depreciation_stands_in_for_it(self):
        self.assertEqual(V.maintenance_capex(500.0, 200.0, "depreciation"), 200.0)

    def test_lesser_takes_the_smaller_of_the_two(self):
        self.assertEqual(V.maintenance_capex(500.0, 200.0, "lesser"), 200.0)
        # Spending under depreciation is not even replacing what wore out, so the spend
        # is the honest figure — claiming more maintenance than was paid for would
        # invent an expense.
        self.assertEqual(V.maintenance_capex(150.0, 200.0, "lesser"), 150.0)

    def test_a_basis_needing_depreciation_gives_up_without_it(self):
        self.assertIsNone(V.maintenance_capex(500.0, None, "depreciation"))
        self.assertIsNone(V.maintenance_capex(500.0, None, "lesser"))
        self.assertEqual(V.maintenance_capex(500.0, None, "total"), 500.0)

    def test_an_unknown_basis_falls_back_to_the_conservative_one(self):
        self.assertEqual(V.assumptions({"maintenance_capex": "vibes"})["maintenance_capex"],
                         "total")
        self.assertEqual(V.assumptions({})["maintenance_capex"], "total")

    def test_the_basis_is_read_case_insensitively(self):
        self.assertEqual(V.assumptions({"maintenance_capex": " Depreciation "})
                         ["maintenance_capex"], "depreciation")

    def test_the_basis_changes_owner_earnings_and_the_growth_they_imply(self):
        # The Microsoft shape, scaled down: cash flow rising while capex rises faster.
        # On total capex owner earnings shrink; on depreciation they grow. Same filings.
        series = [
            ("2024-06-30", dict(operating_cash_flow=1000.0, capex=400.0,
                                depreciation_amortisation=200.0, pretax_income=900.0,
                                eps_diluted=5.0, shares_diluted=100.0)),
            ("2025-06-30", dict(operating_cash_flow=1200.0, capex=700.0,
                                depreciation_amortisation=240.0, pretax_income=1000.0,
                                eps_diluted=6.0, shares_diluted=100.0)),
            ("2026-06-30", dict(operating_cash_flow=1500.0, capex=1100.0,
                                depreciation_amortisation=300.0, pretax_income=1100.0,
                                eps_diluted=7.0, shares_diluted=100.0)),
        ]
        with TempDB() as db:
            seed(db, "CAPX", series)
            tot = V.value(db.conn, "CAPX", 50.0,
                          V.assumptions({"maintenance_capex": "total"}))
            dep = V.value(db.conn, "CAPX", 50.0,
                          V.assumptions({"maintenance_capex": "depreciation"}))
            self.assertAlmostEqual(tot["inputs"]["owner_earnings"], 400.0)
            self.assertAlmostEqual(dep["inputs"]["owner_earnings"], 1200.0)
            self.assertLess(tot["inputs"]["growth"], 0)
            self.assertGreater(dep["inputs"]["growth"], 0)
            self.assertGreater(dep["methods"]["owner_earnings_dcf"]["per_share"],
                               tot["methods"]["owner_earnings_dcf"]["per_share"] * 3)

    def test_on_the_depreciation_basis_pretax_owner_earnings_are_pretax_income(self):
        # Adding depreciation back and taking it off again leaves pre-tax income, which
        # is the right answer: if replacing what wore out costs exactly what was written
        # off, there is nothing left to adjust.
        with TempDB() as db:
            facts(db, "XYZ", "2025-12-31", operating_cash_flow=1000.0, capex=400.0,
                  depreciation_amortisation=200.0, pretax_income=900.0,
                  shares_diluted=100.0)
            h = V.history(db.conn, "XYZ", "depreciation")
            self.assertAlmostEqual(h[-1]["pretax_owner_earnings"], 900.0)

    def test_the_basis_travels_with_the_figures(self):
        with TempDB() as db:
            seed(db)
            i = V.value(db.conn, "XYZ", 10.0,
                        V.assumptions({"maintenance_capex": "lesser"}))["inputs"]
            self.assertEqual(i["maintenance_capex_basis"], "lesser")
            self.assertIn("lesser", i["maintenance_capex_label"])
            self.assertIsNotNone(i["maintenance_capex"])

    def test_a_missing_depreciation_line_names_the_dial_that_made_it_matter(self):
        # Without this the user sees "needs owner earnings" on a company whose cash flow
        # and capex are both present, and has no way to tell the dial caused it.
        with TempDB() as db:
            for y in ("2024", "2025"):
                facts(db, "XYZ", f"{y}-12-31", operating_cash_flow=1000.0, capex=400.0,
                      eps_diluted=5.0, shares_diluted=100.0)
            r = V.value(db.conn, "XYZ", 10.0,
                        V.assumptions({"maintenance_capex": "depreciation"}))
            note = r["methods"]["owner_earnings_dcf"]["note"]
            self.assertIn("depreciation", note)
            self.assertIn("maintenance_capex", note)
            self.assertIsNone(r["inputs"]["maintenance_capex"])

    def test_the_negative_reason_names_the_basis_in_force(self):
        self.assertIn("depreciation exceeds",
                      V.negative_oe_reason(100.0, "depreciation"))
        self.assertIn("lesser of capex", V.negative_oe_reason(100.0, "lesser"))
        self.assertEqual(V.negative_oe_reason(100.0, "total"), V.CAPEX_HEAVY)


if __name__ == "__main__":
    unittest.main()
