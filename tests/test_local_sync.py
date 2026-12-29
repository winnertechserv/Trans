# SPDX-License-Identifier: Apache-2.0
"""The local sync: what a small model is and is not allowed to do, and what Python
builds from the raw replies. No model, network or Claude Code involved."""
import json
import unittest
from unittest import mock

from tests.fixtures import TempDB
import local_sync as L


class FakeReader:
    server = "broker"

    def __init__(self, replies):
        self.replies, self.asked = replies, []

    def call(self, name, args, label=None):
        self.asked.append((name, args))
        r = self.replies[name]
        r = r(args) if callable(r) else r
        if isinstance(r, Exception):
            raise r
        return r


def quote(sym, px):
    return {"symbol": sym, "quote": {
        "symbol": sym, "last_trade_price": str(px), "adjusted_previous_close": "90",
        "venue_last_trade_time": "2026-01-02T18:00:00Z",
        "last_non_reg_trade_price": None, "venue_last_non_reg_trade_time": None}}


def us_replies(**over):
    r = {"get_equity_orders": {"data": {"orders": []}},
         "get_equity_positions": {"data": {"positions": [{"symbol": "AAA", "quantity": "2.5"}]}},
         "get_crypto_orders": {"data": {"results": []}},
         "get_crypto_positions": {"data": {"results": [
             {"currency": {"code": "COINA"}, "quantity": "0.5"}]}},
         "get_equity_quotes": lambda a: {"data": {"results": [quote(s, 100) for s in a["symbols"]]}},
         "get_crypto_quotes": {"data": {"results": [
             {"symbol": "COINAUSD", "mark_price": "5", "open_price": "4"}]}}}
    r.update(over)
    return r


class Guard(unittest.TestCase):
    def test_the_hook_blocks_a_wrong_call_and_passes_the_right_one(self):
        self.assertTrue(L.guard_blocks())

    def test_a_run_stops_if_the_hook_does_not_block(self):
        with mock.patch.object(L, "guard_blocks", return_value=False), \
             mock.patch.object(L, "pick_model", return_value="m"), \
             mock.patch.object(L, "claude_bin", return_value="/bin/true"), \
             mock.patch.object(L, "mcp_server", return_value={"url": "x"}):
            with self.assertRaises(L.SyncError):
                L.Reader("broker")

    def _reader(self, events):
        r = L.Reader.__new__(L.Reader)
        r.server, r.progress = "broker", lambda m: None
        r.calls = r.tokens_in = r.tokens_out = 0
        r._tools = {"mcp__broker__orders", "mcp__broker__place_order"}
        r.denied = []

        def fake(tool, args, prompt, deny):
            r.denied.append(deny)
            return iter(events)
        r._events = fake
        return r

    def _init(self, tools, status="connected"):
        return {"subtype": "init", "tools": tools,
                "mcp_servers": [{"name": "broker", "status": status}]}

    def test_every_other_tool_is_denied_and_a_visible_one_stops_the_run(self):
        r = self._reader([self._init(["mcp__broker__orders", "mcp__broker__place_order"])])
        with self.assertRaises(L.SyncError):
            r.call("orders", {"mode": "all_trades"})
        self.assertEqual(r.denied, [["mcp__broker__place_order"]])

    def test_a_signed_out_server_says_so(self):
        r = self._reader([self._init([], "needs-auth")])
        with self.assertRaisesRegex(L.SyncError, "not signed in"):
            r.call("orders", {})

    def test_a_blocked_call_is_retried_then_reported(self):
        r = self._reader([self._init(["mcp__broker__orders"]),
                          {"type": "user", "message": {"content": [
                              {"type": "tool_result", "is_error": True, "content": "blocked"}]}}])
        with self.assertRaisesRegex(L.SyncError, "blocked"):
            r.call("orders", {})
        self.assertEqual(r.calls, L.ATTEMPTS)

    def test_a_truncated_reply_is_a_failure_not_a_short_list(self):
        self.assertEqual(L.Reader._result({"content": '{"data": [1, 2'})[0], False)

    def test_an_api_key_never_reaches_the_child(self):
        r = L.Reader.__new__(L.Reader)
        r.url = "http://localhost:11434"
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-secret"}):
            env = r._env("t", {})
        self.assertNotIn("sk-secret", json.dumps(env))
        self.assertEqual(env["ANTHROPIC_BASE_URL"], r.url)


class Daily(unittest.TestCase):
    def run_us(self, db, **over):
        with mock.patch.object(L.SY, "ACCOUNT", return_value="0"):
            read = FakeReader(us_replies(**over))
            return L.robinhood_daily(db._c, read), read

    def test_positions_name_their_broker_and_asset(self):
        with TempDB() as db:
            (envs, _), _r = self.run_us(db)
            self.assertEqual(envs["positions"]["broker"], "robinhood")
            self.assertEqual([(r["ticker"], r["quantity"], r["price"], r["asset"])
                              for r in envs["positions"]["data"]],
                             [("AAA", 2.5, 100.0, "equity"), ("COINA", 0.5, 5.0, "crypto")])

    def test_orders_are_paged_and_asked_for_before_the_cursor(self):
        with TempDB() as db:
            db.tx("AAA", "2026-01-20", "buy", 1, 10)
            db._c.commit()
            pages = lambda a: {"data": {"orders": [{"id": a.get("cursor", "p1")}],
                                        "next": None if a.get("cursor") else "p2"}}
            (envs, _), read = self.run_us(db, get_equity_orders=pages)
            self.assertEqual([o["id"] for o in envs["orders_equity"]["data"]], ["p1", "p2"])
            self.assertEqual(read.asked[0][1]["created_at_gte"], "2026-01-13")

    def test_a_missing_price_changes_nothing(self):
        with TempDB() as db:
            with self.assertRaisesRegex(L.SyncError, "AAA"):
                self.run_us(db, get_equity_quotes={"data": {"results": []}})

    def test_no_positions_does_not_wipe_a_database_that_has_some(self):
        with TempDB() as db:
            db._c.execute("INSERT INTO positions(ticker,quantity,price,asset,asof,broker)"
                          " VALUES('AAA',1,1,'equity','2026-01-01','robinhood')")
            with self.assertRaises(L.SyncError):
                self.run_us(db, get_equity_positions={"data": {"positions": []}})

    def test_no_crypto_account_is_a_note_for_someone_who_never_had_one(self):
        with TempDB() as db:
            (envs, notes), _r = self.run_us(db, get_crypto_orders=L.SyncError("no account"))
            self.assertEqual(len(notes), 1)
            self.assertEqual(len(envs["positions"]["data"]), 1)

    def test_an_expired_session_is_caught_before_any_holdings_call(self):
        with TempDB() as db:
            read = FakeReader({"session": {"authenticated": True, "kite_session_expired": True}})
            with self.assertRaisesRegex(L.SyncError, "expired"):
                L.zerodha_daily(db._c, read)
            self.assertEqual(len(read.asked), 1)

    def test_the_later_trade_wins(self):
        q = quote("A", 10)["quote"]
        self.assertEqual(L.latest_price(q), 10)
        q.update(last_non_reg_trade_price="11", venue_last_non_reg_trade_time="2026-01-02T21:00:00Z")
        self.assertEqual(L.latest_price(q), 11)


def fact(concept, value, end="2025-12-31", start="2025-01-01", axises=(), unit="iso4217:USD"):
    return {"concept": concept, "value": str(value), "end_date": end, "start_date": start,
            "axises": list(axises), "unit": unit}


class Filings(unittest.TestCase):
    def test_segments_quarters_and_other_currencies_are_dropped(self):
        a = L.annual([fact("Revenues", 100), fact("Revenues", 60, axises=["Segment: X"]),
                      fact("Revenues", 25, start="2025-10-01"),
                      fact("Assets", 9, unit="iso4217:TWD")])
        self.assertEqual(a, {"Revenues": {"2025-12-31": 100.0}})

    def test_an_untagged_line_is_left_out_never_zero(self):
        rows = L.valuation_rows("AAA", L.annual([fact(L.CFO, 50), fact(L.CAPEX[1], -20),
                                                 fact("Depreciation", 5)]))
        self.assertEqual({r["metric"]: r["value"] for r in rows},
                         {"operating_cash_flow": 50.0, "capex": 20.0})

    def test_depreciation_falls_back_to_the_two_parts_together(self):
        a = L.annual([fact(L.EPS, 1, unit="iso4217:USD/xbrli:shares"), fact("Depreciation", 5),
                      fact("AmortizationOfIntangibleAssets", 2)])
        got = {r["metric"]: r["value"] for r in L.valuation_rows("AAA", a)}
        self.assertEqual(got["depreciation_amortisation"], 7.0)

    def test_ratios_use_one_period(self):
        a = L.annual([fact("Revenues", 200), fact("OperatingIncomeLoss", 50),
                      fact("NetIncomeLoss", 9, end="2024-12-31", start="2024-01-01"),
                      fact("StockholdersEquity", 80)])
        r = L.filing_ratios(a, shares=8)
        self.assertEqual((r["operating_margin"], r["book_value_per_share"]), (0.25, 10.0))
        self.assertNotIn("roe", r)            # income is for another year

    def test_trailing_year_needs_four_consecutive_quarters(self):
        ends = ["2025-12-31", "2025-09-30", "2025-06-30", "2025-03-31",
                "2024-12-31", "2024-09-30", "2024-06-30", "2024-03-31"]
        q = [{"period_end_date": e, "revenue": "30" if i < 4 else "20", "net_income": "3",
              "gross_profit": None} for i, e in enumerate(ends)]
        t = L.trailing(q)
        self.assertEqual((t["revenue"], t["revenue_growth"], t["net_margin"]), (120, 0.5, 0.1))
        self.assertNotIn("gross_margin", t)
        self.assertEqual(L.trailing(q[:2] + q[4:6]), {})


class Running(unittest.TestCase):
    def test_a_market_without_an_integration_for_a_job_needs_no_model(self):
        self.assertEqual(L.recipe("valuations", "in"), (L.yahoo_valuations, None))
        self.assertEqual(L.recipe("daily", "in")[1], "kite")

    def test_a_failed_fetch_writes_nothing(self):
        with TempDB() as db, mock.patch.object(L.I, "run_inbox") as inbox, \
             mock.patch.object(L, "recipe", return_value=(
                 mock.Mock(side_effect=L.SyncError("no")), None)):
            with self.assertRaises(L.SyncError):
                L.execute("daily", "us")
            inbox.assert_not_called()
            row = db._c.execute("SELECT source,cost_usd,note FROM token_ledger").fetchone()
            self.assertEqual((row[0], row[1]), ("local", 0))
            self.assertIn("failed", row[2])

    def test_the_configured_model_must_exist(self):
        with mock.patch.object(L, "_http", return_value={"models": [{"name": "a:latest"}]}):
            self.assertEqual(L.pick_model("u", "a"), "a")
            with self.assertRaisesRegex(L.SyncError, "ollama pull b"):
                L.pick_model("u", "b")


if __name__ == "__main__":
    unittest.main()
