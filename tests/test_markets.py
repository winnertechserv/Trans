# SPDX-License-Identifier: Apache-2.0
"""Symbol handling — where the India data went wrong most often."""
import unittest
from tests.fixtures import ROOT  # noqa: F401  (sets sys.path)
import markets as MK


class BaseSymbol(unittest.TestCase):
    def test_strips_nse_series_codes(self):
        # Holdings carry the series code, the tradebook does not. Until this was applied
        # to both sides, SOMECO's trades and SOMECO-BE's position never met.
        self.assertEqual(MK.base_symbol("SOMECO-BE"), "SOMECO")
        self.assertEqual(MK.base_symbol("PHONEX-BZ"), "PHONEX")
        self.assertEqual(MK.base_symbol("XYZ-SM"), "XYZ")

    def test_leaves_hyphenated_names_alone(self):
        # DEMO-AUTO is a name, not a series code. Stripping it would invent a ticker.
        self.assertEqual(MK.base_symbol("DEMO-AUTO"), "DEMO-AUTO")
        self.assertEqual(MK.base_symbol("A&B"), "A&B")

    def test_is_idempotent(self):
        once = MK.base_symbol("SOMECO-BE")
        self.assertEqual(MK.base_symbol(once), once)

    def test_strips_the_debt_and_gold_bond_series(self):
        # -NC (debt) and -GB (sovereign gold bonds) were missing from the list, so a
        # later sync brought a bond and two SGBs back as new tickers, separate from the
        # holdings already on file.
        self.assertEqual(MK.base_symbol("900DEMO29-NC"), "900DEMO29")
        self.assertEqual(MK.base_symbol("SGBDEMO29I-GB"), "SGBDEMO29I")
        self.assertEqual(MK.base_symbol("SGBDEMO28II-GB"), "SGBDEMO28II")

    def test_handles_empty(self):
        self.assertEqual(MK.base_symbol(""), "")
        self.assertEqual(MK.base_symbol(None), "")


class CanonicalSymbol(unittest.TestCase):
    def test_config_alias_overrides(self):
        self.assertEqual(MK.canonical_symbol("FOO", {"FOO": "BAR"}), "BAR")

    def test_series_code_stripped_before_rename_lookup(self):
        self.assertEqual(MK.canonical_symbol("OLD&D-BE", {"OLD&D": "NEW&D"}), "NEW&D")

    def test_unknown_symbol_passes_through_uppercased(self):
        self.assertEqual(MK.canonical_symbol("teaco"), "TEACO")

    def test_no_rename_ships_with_the_code(self):
        # A list of renames that mattered to someone is a list of what they own.
        self.assertFalse(hasattr(MK, "RENAMES"))
        self.assertFalse(hasattr(MK, "DEMERGERS"))


class Demergers(unittest.TestCase):
    def test_ordinary_holding_is_not_a_demerger(self):
        self.assertIsNone(MK.demerged_from("TEACO"))

    def test_config_can_add_one(self):
        self.assertEqual(MK.demerged_from("KID", {"KID": "PARENT"}), "PARENT")


class MarketsAndBrokers(unittest.TestCase):
    def test_india_spans_two_brokers(self):
        self.assertEqual(sorted(MK.brokers_of("in")), ["paytm", "zerodha"])

    def test_us_has_one(self):
        self.assertEqual(MK.brokers_of("us"), ["robinhood"])

    def test_primary_broker_is_for_sync_prompts(self):
        self.assertEqual(MK.broker_of("in"), "zerodha")
        self.assertIn(MK.broker_of("in"), MK.brokers_of("in"))

    def test_every_broker_maps_back_to_exactly_one_market(self):
        for m in MK.all_markets():
            for b in MK.brokers_of(m["key"]):
                self.assertEqual(MK.BROKER_TO_MARKET[b], m["key"])

    def test_unknown_market_falls_back_rather_than_raising(self):
        self.assertEqual(MK.get("nope")["key"], MK.DEFAULT)


class YahooSymbols(unittest.TestCase):
    def test_nse_and_bse_suffixes(self):
        self.assertEqual(MK.yahoo_symbol("SOMECO", "in", "NSE"), "SOMECO.NS")
        self.assertEqual(MK.yahoo_symbol("SOMECO", "in", "BSE"), "SOMECO.BO")

    def test_series_code_removed_for_yahoo(self):
        # SOMECO-BE.NS is not found; SOMECO.NS is.
        self.assertEqual(MK.yahoo_symbol("SOMECO-BE", "in", "NSE"), "SOMECO.NS")

    def test_us_symbols_are_unsuffixed(self):
        self.assertEqual(MK.yahoo_symbol("CLOUDCO", "us"), "CLOUDCO")


if __name__ == "__main__":
    unittest.main()
