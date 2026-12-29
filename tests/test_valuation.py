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


def facts(db, ticker, year, source=None, **metrics):
    """Write one fiscal year of valuation inputs. `source` defaults to unrecorded."""
    for m, v in metrics.items():
        db.conn.execute(
            "INSERT OR REPLACE INTO fundamentals(ticker,asof,metric,value,text_value,"
            "source) VALUES(?,?,?,?,NULL,?)", (ticker, year, m, v, source))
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


def seed(db, ticker="XYZ", series=CLEAN, source="sec"):
    for year, m in series:
        facts(db, ticker, year, source=source, **m)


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
        # A large lender: operating cash outflow over sixty times its capex. "Capex exceeds operating cash flow" is true as arithmetic and false as
        # an explanation, and the real one is more useful — owner earnings are not a
        # measure that transfers to a balance-sheet business.
        why = V.negative_oe_reason(-600_000_000_000.0)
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
        # The formula's worst neighbourhood. Growth just under
        # the hurdle makes Gordon many times what the DCF makes of the same owner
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
        # Mid-buildout: capex far above operating cash flow. The two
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


class YahooFeed(unittest.TestCase):
    """app/yahoo_valuations.py — the Yahoo pull, for India always and the US in gaps.

    The network half is not tested here; what matters is that the module stays
    importable and honest on a machine with no TradingAgents venv, picks the right
    holdings, and maps Yahoo's row labels onto the metric names valuation.py reads.
    """

    def test_it_asks_only_for_the_six_lines_the_engine_consumes(self):
        import yahoo_valuations as IV
        self.assertEqual(sorted(m for m, _w, _f in IV.ROW_MAP.values()),
                         sorted(V.INPUT_METRICS))

    def test_capex_is_the_only_line_taken_as_a_magnitude(self):
        # Yahoo reports capital expenditure as a negative cash outflow; valuation.py
        # subtracts it, so a sign slip here would add capex to owner earnings instead.
        import yahoo_valuations as IV
        flipped = [m for m, _w, f in IV.ROW_MAP.values() if f]
        self.assertEqual(flipped, ["capex"])

    def test_every_row_comes_from_a_statement_the_worker_actually_fetches(self):
        import yahoo_valuations as IV
        self.assertEqual({w for _m, w, _f in IV.ROW_MAP.values()},
                         {"cashflow", "income_stmt"})

    def test_only_indian_equity_holdings_are_fetched_by_default(self):
        # Funds, bonds and SGBs have no cash flow statement of their own, and US
        # holdings come from SEC facts instead. Either would be a wasted round trip and
        # a row of nonsense in the table.
        import yahoo_valuations as IV
        with TempDB() as db:
            db.position("SOMECO", 10, 100.0, broker="zerodha", currency="INR",
                        exchange="NSE")
            db.position("INF123", 5, 50.0, broker="zerodha", currency="INR", asset="mf")
            db.position("SGBX", 5, 50.0, broker="zerodha", currency="INR", asset="sgb")
            db.position("CLOUDCO", 1, 400.0)
            self.assertEqual(IV.holdings(db.conn), [("SOMECO", "SOMECO.NS")])

    def test_a_bse_holding_gets_the_bse_suffix(self):
        import yahoo_valuations as IV
        with TempDB() as db:
            db.position("ABC", 1, 10.0, broker="zerodha", currency="INR", exchange="BSE")
            self.assertEqual(IV.holdings(db.conn), [("ABC", "ABC.BO")])

    def test_a_fund_is_skipped_even_though_yahoo_would_answer(self):
        # Yahoo will happily return cash-flow rows for an ETF. They describe the fund,
        # not a business, and storing them would put a figure under a column the
        # Intrinsic value tab deliberately leaves empty.
        import yahoo_valuations as IV
        import config as CFG
        with TempDB() as db:
            db.position("BIGFUND", 1, 500.0)
            db.position("ACME", 1, 100.0)
            # TempDB restores the real cache on exit.
            CFG._cache = {"ticker_sectors": {"BIGFUND": "broad_etf", "ACME": "software"}}
            self.assertEqual(IV.holdings(db.conn, "us"), [("ACME", "ACME")])

    def test_a_us_holding_takes_no_exchange_suffix(self):
        import yahoo_valuations as IV
        with TempDB() as db:
            db.position("ACME", 1, 100.0)
            self.assertEqual(IV.holdings(db.conn, "us"), [("ACME", "ACME")])

    def test_gaps_is_only_the_holdings_with_nothing_on_file(self):
        # The guarantee that makes --gaps safe to run against the US market: a holding
        # whose figures were read off a filing is never overwritten with a vendor's.
        import yahoo_valuations as IV
        with TempDB() as db:
            seed(db, "ACME", source="sec")
            pairs = [("ACME", "ACME"), ("ZZC", "ZZC")]
            self.assertEqual(IV.gaps(db.conn, pairs), [("ZZC", "ZZC")])

    def test_a_holding_with_only_an_unrelated_metric_still_counts_as_a_gap(self):
        # A stored company name is not a cash flow statement.
        import yahoo_valuations as IV
        with TempDB() as db:
            db.conn.execute("INSERT INTO fundamentals(ticker,asof,metric,text_value)"
                            " VALUES('ZZC','2025-03-31','name','Zed')")
            db.conn.commit()
            self.assertEqual(IV.gaps(db.conn, [("ZZC", "ZZC")]), [("ZZC", "ZZC")])

    def test_the_worker_is_told_which_currency_the_holding_is_priced_in(self):
        # One company reports in TWD and its ADR trades in USD at five ordinary shares each,
        # which lands the DCF at twenty times the share price and reads as a finding.
        # The worker can only refuse that if it is told what the price is denominated
        # in, so the argument has to survive refactoring.
        import yahoo_valuations as IV
        self.assertIn("WANT = sys.argv[2]", IV._WORKER)
        self.assertIn("financialCurrency", IV._WORKER)

    def test_every_row_written_is_stamped_yahoo(self):
        import yahoo_valuations as IV
        self.assertEqual(IV.SOURCE, "yahoo")
        self.assertIn(IV.SOURCE, V.SOURCE_LABEL)

    def test_no_virtualenv_is_reported_rather_than_crashing(self):
        # A clone without TradingAgents is a normal state, not a broken one. TempDB
        # empties the config cache, which is also what a machine with no venv looks
        # like — and it keeps this test off the network, which a unit suite has no
        # business touching.
        import yahoo_valuations as IV
        saved, IV.LOCAL_VENV = IV.LOCAL_VENV, None     # a tools/.venv on this machine
        self.addCleanup(setattr, IV, "LOCAL_VENV", saved)
        with TempDB():
            self.assertIsNone(IV.venv_python())
            rows, problems = IV.fetch([("SOMECO", "SOMECO.NS")])
            self.assertEqual(rows, [])
            self.assertIn("virtualenv", " ".join(problems.values()))


class Provenance(unittest.TestCase):
    """Which source a figure came from, and whether the screen can tell.

    Two routes feed the same six metrics: SEC filing facts, read as the company tagged
    them, and Yahoo's normalised rendering of the same statements. They are not
    interchangeable, and once both are in one table the difference is invisible unless
    every row carries it. The failure mode worth guarding is not a wrong label — it is
    a *confident* label on a row that never had one.
    """

    def test_a_figure_remembers_where_it_came_from(self):
        with TempDB() as db:
            seed(db, "XYZ", source="sec")
            self.assertEqual(V.sources(db.conn, "XYZ"), {"sec"})
            self.assertEqual(V.value(db.conn, "XYZ")["sources"], ["sec"])

    def test_an_unlabelled_row_is_unknown_not_assumed_to_be_a_filing(self):
        # The quiet disaster: a legacy row defaulting to "sec" and reading on screen as
        # something that was checked against a document.
        with TempDB() as db:
            seed(db, "XYZ", source=None)
            self.assertEqual(V.sources(db.conn, "XYZ"), {V.UNKNOWN_SOURCE})
            self.assertNotIn("sec", V.value(db.conn, "XYZ")["sources"])

    def test_a_mixture_is_spelled_out_rather_than_reduced_to_one(self):
        with TempDB() as db:
            for year, m in CLEAN[:2]:
                facts(db, "XYZ", year, source="sec", **m)
            facts(db, "XYZ", CLEAN[2][0], source="yahoo", **CLEAN[2][1])
            v = V.value(db.conn, "XYZ")
            self.assertEqual(v["sources"], ["sec", "yahoo"])
            self.assertIn("mixed", v["source_note"])

    def test_the_year_a_vendor_filled_is_identifiable(self):
        # "Mixed sources" is only useful if the detail says which years. A growth rate
        # spanning both routes is the thing a reader needs to be able to find.
        with TempDB() as db:
            for year, m in CLEAN[:2]:
                facts(db, "XYZ", year, source="sec", **m)
            facts(db, "XYZ", CLEAN[2][0], source="yahoo", **CLEAN[2][1])
            by_year = {h["asof"]: h["sources"]
                       for h in V.value(db.conn, "XYZ")["inputs"]["history"]}
            self.assertEqual(by_year["2023-12-31"], ["sec"])
            self.assertEqual(by_year["2025-12-31"], ["yahoo"])

    def test_a_holding_with_no_figures_claims_no_source(self):
        with TempDB() as db:
            v = V.value(db.conn, "NONE")
            self.assertEqual(v["sources"], [])
            self.assertIsNone(v["source_note"])

    def test_every_source_has_a_label_and_a_description(self):
        for k in ("sec", "yahoo", V.UNKNOWN_SOURCE):
            self.assertIn(k, V.SOURCE_LABEL)
            self.assertIn(k, V.SOURCE_DETAIL)

    def test_the_yahoo_description_says_it_is_not_the_filing(self):
        # The whole point of the badge. If this sentence ever softens into "market
        # data", the distinction it exists to draw has been lost.
        self.assertIn("normalised", V.SOURCE_DETAIL["yahoo"])


class Ingest(unittest.TestCase):
    """How provenance gets into the table in the first place."""

    def test_the_envelope_stamps_every_row_it_carries(self):
        import ingest as I
        with TempDB() as db:
            I.ingest_envelope(db.conn, {
                "kind": "fundamentals", "source": "yahoo",
                "data": [{"ticker": "ACME", "asof": "2025-03-31",
                          "metric": "operating_cash_flow", "value": 10.0}]})
            self.assertEqual(V.sources(db.conn, "ACME"), {"yahoo"})

    def test_a_row_may_override_the_envelope(self):
        import ingest as I
        with TempDB() as db:
            I.ingest_envelope(db.conn, {
                "kind": "fundamentals", "source": "yahoo",
                "data": [{"ticker": "ACME", "asof": "2025-03-31", "source": "sec",
                          "metric": "operating_cash_flow", "value": 10.0}]})
            self.assertEqual(V.sources(db.conn, "ACME"), {"sec"})

    def test_an_envelope_with_no_source_stores_none(self):
        import ingest as I
        with TempDB() as db:
            I.ingest_envelope(db.conn, {
                "kind": "fundamentals",
                "data": [{"ticker": "ACME", "asof": "2025-03-31",
                          "metric": "operating_cash_flow", "value": 10.0}]})
            self.assertEqual(V.sources(db.conn, "ACME"), {V.UNKNOWN_SOURCE})

    def test_an_overwrite_does_not_inherit_the_old_label(self):
        # Re-ingesting the same fiscal year from an unlabelled source must not leave
        # the previous "sec" stamp sitting on a figure that no longer came from there.
        import ingest as I
        with TempDB() as db:
            row = {"ticker": "ACME", "asof": "2025-03-31",
                   "metric": "operating_cash_flow", "value": 10.0}
            I.ingest_envelope(db.conn, {"kind": "fundamentals", "source": "sec",
                                        "data": [row]})
            I.ingest_envelope(db.conn, {"kind": "fundamentals", "data": [dict(row)]})
            self.assertEqual(V.sources(db.conn, "ACME"), {V.UNKNOWN_SOURCE})


class Migration(unittest.TestCase):
    """Adding a column to a database that already holds years of history."""

    def test_adding_a_column_twice_is_a_no_op(self):
        with TempDB() as db:
            self.assertEqual(db.D.migrate(db.conn), [])

    def test_an_older_database_gains_the_column_and_keeps_its_rows(self):
        with TempDB() as db:
            c = db.conn
            c.execute("DROP TABLE fundamentals")
            c.execute("CREATE TABLE fundamentals (ticker TEXT NOT NULL,"
                      " asof TEXT NOT NULL, metric TEXT NOT NULL, value REAL,"
                      " text_value TEXT, PRIMARY KEY (ticker, asof, metric))")
            c.execute("INSERT INTO fundamentals(ticker,asof,metric,value)"
                      " VALUES('ACME','2025-03-31','operating_cash_flow',10.0)")
            c.commit()
            self.assertEqual(db.D.migrate(c), ["fundamentals.source"])
            self.assertEqual(c.execute("SELECT value FROM fundamentals").fetchone()[0],
                             10.0)

    def test_the_backfill_reads_a_market_off_the_holding_not_a_guess(self):
        # Before the column existed there was exactly one route per market. Nothing
        # else is knowable in hindsight, so nothing else is claimed.
        with TempDB() as db:
            c = db.conn
            db.position("ACME", 1, 10.0)                                   # USD
            db.position("ZZC", 1, 10.0, broker="zerodha", currency="INR")
            c.execute("DROP TABLE fundamentals")
            c.execute("CREATE TABLE fundamentals (ticker TEXT NOT NULL,"
                      " asof TEXT NOT NULL, metric TEXT NOT NULL, value REAL,"
                      " text_value TEXT, PRIMARY KEY (ticker, asof, metric))")
            for t in ("ACME", "ZZC"):
                c.execute("INSERT INTO fundamentals(ticker,asof,metric,value)"
                          " VALUES(?,'2025-03-31','operating_cash_flow',10.0)", (t,))
            # A non-valuation metric has no single knowable origin and is left alone.
            c.execute("INSERT INTO fundamentals(ticker,asof,metric,text_value)"
                      " VALUES('ZZC','2025-03-31','name','A Fund')")
            c.commit()
            db.D.migrate(c)
            got = dict(c.execute("SELECT ticker||'/'||metric, source"
                                 " FROM fundamentals").fetchall())
            self.assertEqual(got["ACME/operating_cash_flow"], "sec")
            self.assertEqual(got["ZZC/operating_cash_flow"], "yahoo")
            self.assertIsNone(got["ZZC/name"])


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
        # A buildout, scaled down: cash flow rising while capex rises faster.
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
