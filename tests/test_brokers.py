# SPDX-License-Identifier: Apache-2.0
"""The broker registry — the thing that keeps this repo from being one person's app.

Broker quirks used to live in UI copy, which meant a clone belonging to someone with
entirely different brokers was shown a banner naming the author's. The fix is that a
broker's facts are data: a record the UI reads, extensible from config, with a usable
answer for a broker nobody has registered at all. What follows guards that shape, and
in particular that an unknown broker is a normal case rather than an error.
"""
import unittest

from tests.fixtures import TempDB
import brokers as B
import config as CFG


class Registry(unittest.TestCase):
    def test_the_shipped_brokers_are_all_described(self):
        for key, rec in B.all().items():
            self.assertTrue(rec["label"], key)
            self.assertIn(rec["history"], (B.LIVE, B.FILE, B.NONE), key)
            self.assertEqual(rec["key"], key)

    def test_an_unregistered_broker_gets_an_answer_not_an_exception(self):
        # The name arrives straight from imported data, so refusing to describe it
        # would turn "you imported a CSV under a new name" into a crash.
        rec = B.get("some_broker_nobody_shipped")
        self.assertEqual(rec["label"], "Some Broker Nobody Shipped")
        self.assertEqual(rec["history"], B.FILE)
        self.assertIsNone(rec["market"])

    def test_an_empty_name_does_not_explode(self):
        for bad in ("", None, "   "):
            self.assertTrue(B.get(bad)["label"])

    def test_config_can_add_a_broker_the_code_has_never_heard_of(self):
        with TempDB():
            CFG._cache = {"brokers": {"fidelity": {"label": "Fidelity",
                                                   "market": "us"}}}
            self.assertIn("fidelity", B.all())
            self.assertEqual(B.label("fidelity"), "Fidelity")
            self.assertIn("fidelity", B.of_market("us"))

    def test_config_overrides_one_field_without_dropping_the_others(self):
        # A merge, not a replace: overriding `history` must not erase the label and
        # capabilities that came with the built-in record.
        with TempDB():
            CFG._cache = {"brokers": {"zerodha": {"history": "live"}}}
            rec = B.get("zerodha")
            self.assertEqual(rec["history"], B.LIVE)
            self.assertEqual(rec["label"], "Zerodha")
            self.assertTrue(rec["capabilities"])

    def test_a_nonsense_history_value_falls_back_rather_than_propagating(self):
        with TempDB():
            CFG._cache = {"brokers": {"x": {"history": "sometimes"}}}
            self.assertEqual(B.get("x")["history"], B.FILE)

    def test_a_malformed_brokers_block_is_ignored_not_fatal(self):
        with TempDB():
            CFG._cache = {"brokers": ["not", "a", "dict"]}
            self.assertIn("robinhood", B.all())

    def test_a_market_gains_a_configured_broker(self):
        # The registry, not markets.py, decides who is in a market — otherwise adding
        # a broker means editing code.
        import markets as M
        with TempDB():
            CFG._cache = {"brokers": {"fidelity": {"market": "us"}}}
            self.assertIn("fidelity", M.brokers_of("us"))
            self.assertIn("robinhood", M.brokers_of("us"))

    def test_the_shipped_brokers_survive_an_empty_registry_override(self):
        with TempDB():
            CFG._cache = {"brokers": {}}
            import markets as M
            self.assertEqual(M.brokers_of("in"), ["zerodha", "paytm"])


class WhatTheUserActuallyHas(unittest.TestCase):
    """`known()` answers a different question from `all()`, deliberately."""

    def test_it_reports_brokers_in_the_data_registered_or_not(self):
        with TempDB() as db:
            db.buy("A", "2024-01-02", 1, 10.0, broker="fidelity")
            db.position("B", 1, 10.0, broker="robinhood")
            self.assertEqual(B.known(db.conn), ["fidelity", "robinhood"])

    def test_an_empty_database_has_no_brokers_rather_than_the_shipped_ones(self):
        with TempDB() as db:
            self.assertEqual(B.known(db.conn), [])


class Currency(unittest.TestCase):
    def test_a_brokers_market_decides_its_currency(self):
        import ingest as I
        with TempDB():
            self.assertEqual(I.currency_of("zerodha"), "INR")
            self.assertEqual(I.currency_of("robinhood"), "USD")

    def test_an_unknown_broker_does_not_inherit_someone_elses_currency(self):
        # This used to read `"USD" if broker == "robinhood" else "INR"`, which quietly
        # denominated every unrecognised broker in rupees.
        import ingest as I
        with TempDB():
            self.assertEqual(I.currency_of("fidelity"), "USD")

    def test_an_explicit_currency_always_wins(self):
        import ingest as I
        with TempDB():
            self.assertEqual(I.currency_of("zerodha", "GBP"), "GBP")

    def test_a_configured_broker_takes_its_markets_currency(self):
        import ingest as I
        with TempDB():
            CFG._cache = {"brokers": {"groww": {"market": "in"}}}
            self.assertEqual(I.currency_of("groww"), "INR")
