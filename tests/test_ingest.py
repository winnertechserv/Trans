# SPDX-License-Identifier: Apache-2.0
"""Ingest is idempotent, or it is nothing.

Re-running a sync, re-uploading a tradebook, or handing over overlapping exports must add
only what is new. The dedupe key is the subject of most of these tests because getting it
wrong silently double-counts a portfolio.
"""
import unittest, os, csv, tempfile, shutil
from tests.fixtures import TempDB

HEADER = ("symbol,isin,trade_date,exchange,segment,series,trade_type,auction,"
          "quantity,price,trade_id,order_id,order_execution_time")


def tradebook(path, rows, segment="EQ"):
    with open(path, "w", newline="") as fh:
        fh.write(HEADER + "\n")
        for r in rows:
            sym, isin, date, side, qty, px, tid = r
            fh.write(f"{sym},{isin},{date},NSE,{segment},EQ,{side},false,"
                     f"{qty},{px},{tid},{tid},{date}T00:00:00\n")
    return path


class EquityTradebook(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _file(self, name, rows, segment="EQ"):
        return tradebook(os.path.join(self.dir, name), rows, segment)

    def test_reupload_of_the_same_file_adds_nothing(self):
        with TempDB() as db:
            import ingest as I
            f = self._file("tb.csv", [("CODECO", "INE000D01011", "2024-01-02", "buy", 1, 1500, "1")])
            n1, _ = I.ingest_zerodha_tradebook(db.conn, [f])
            n2, _ = I.ingest_zerodha_tradebook(db.conn, [f])
            self.assertEqual((n1, n2), (1, 0))
            self.assertEqual(db.count(), 1)

    def test_overlapping_exports_add_only_what_is_new(self):
        with TempDB() as db:
            import ingest as I
            a = self._file("a.csv", [("CODECO", "X", "2024-01-02", "buy", 1, 1500, "1"),
                                     ("CODECO", "X", "2024-02-02", "buy", 1, 1600, "2")])
            b = self._file("b.csv", [("CODECO", "X", "2024-02-02", "buy", 1, 1600, "2"),
                                     ("CODECO", "X", "2024-03-02", "buy", 1, 1700, "3")])
            I.ingest_zerodha_tradebook(db.conn, [a])
            n, _ = I.ingest_zerodha_tradebook(db.conn, [b])
            self.assertEqual(n, 1)
            self.assertEqual(db.count(), 3)

    def test_trade_id_alone_is_not_unique_enough(self):
        # One trade id can turn up in two years, on two tickers.
        with TempDB() as db:
            import ingest as I
            f = self._file("tb.csv", [("BIKECO", "X", "2022-04-07", "buy", 1, 100, "12345678"),
                                      ("YARNCO", "Y", "2021-04-07", "buy", 1, 50, "12345678")])
            n, _ = I.ingest_zerodha_tradebook(db.conn, [f])
            self.assertEqual(n, 2)

    def test_dedupe_survives_a_rename_added_afterwards(self):
        # The key uses the RAW symbol precisely so that adding an alias later cannot
        # re-import the same trades under the new name.
        with TempDB() as db:
            import ingest as I, config as CFG
            f = self._file("tb.csv", [("OLDSYM", "X", "2024-01-02", "buy", 5, 100, "7")])
            I.ingest_zerodha_tradebook(db.conn, [f])
            CFG._cache = {"ticker_aliases": {"OLDSYM": "NEWSYM"}}
            try:
                n, _ = I.ingest_zerodha_tradebook(db.conn, [f])
            finally:
                CFG._cache = {}
            self.assertEqual(n, 0)
            self.assertEqual(db.count(), 1)

    def test_series_codes_are_normalised_on_ingest(self):
        with TempDB() as db:
            import ingest as I
            f = self._file("tb.csv", [("SOMECO-BE", "X", "2024-01-02", "buy", 5, 100, "9")])
            I.ingest_zerodha_tradebook(db.conn, [f])
            self.assertEqual(
                db.conn.execute("SELECT ticker FROM transactions").fetchone()[0], "SOMECO")

    def test_rows_without_a_usable_quantity_are_skipped(self):
        with TempDB() as db:
            import ingest as I
            f = self._file("tb.csv", [("CODECO", "X", "2024-01-02", "buy", 0, 1500, "1")])
            n, _ = I.ingest_zerodha_tradebook(db.conn, [f])
            self.assertEqual(n, 0)


class MutualFundTradebook(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_mf_rows_key_on_isin_not_the_fund_name(self):
        # The same ISIN is spelled differently across Zerodha's own sources, so keying on
        # the name would split one fund's history in two.
        with TempDB() as db:
            import ingest as I
            p = os.path.join(self.dir, "mf.csv")
            tradebook(p, [("EXAMPLE ACTIVE FUND - DIRECT PLAN", "INF000A01AA1",
                           "2024-01-02", "buy", 10.5, 400, "11")], segment="MF")
            I.ingest_zerodha_tradebook(db.conn, [p])
            row = db.conn.execute("SELECT ticker,asset FROM transactions").fetchone()
            self.assertEqual(row["ticker"], "INF000A01AA1")
            self.assertEqual(row["asset"], "mf")

    def test_the_same_fund_under_a_different_name_still_dedupes(self):
        with TempDB() as db:
            import ingest as I
            a = os.path.join(self.dir, "a.csv"); b = os.path.join(self.dir, "b.csv")
            tradebook(a, [("EXAMPLE ACTIVE FUND", "INF000A01AA1", "2024-01-02", "buy",
                           10.5, 400, "11")], segment="MF")
            tradebook(b, [("EXAMPLE MULTI CAP FUND", "INF000A01AA1", "2024-01-02", "buy",
                           10.5, 400, "11")], segment="MF")
            I.ingest_zerodha_tradebook(db.conn, [a])
            n, _ = I.ingest_zerodha_tradebook(db.conn, [b])
            self.assertEqual(n, 0)


class Remap(unittest.TestCase):
    def test_remap_reaches_rows_a_reupload_cannot(self):
        with TempDB() as db:
            import ingest as I, config as CFG
            db.buy("OLDSYM", "2024-01-02", 5, 100.0, broker="zerodha", currency="INR")
            CFG._cache = {"ticker_aliases": {"OLDSYM": "NEWSYM"}}
            try:
                moved = I.remap_symbols(db.conn)
            finally:
                CFG._cache = {}
            self.assertEqual(len(moved), 1)
            self.assertEqual(
                db.conn.execute("SELECT ticker FROM transactions").fetchone()[0], "NEWSYM")

    def test_remap_is_safe_to_run_twice(self):
        with TempDB() as db:
            import ingest as I, config as CFG
            db.buy("OLDSYM", "2024-01-02", 5, 100.0, broker="zerodha", currency="INR")
            CFG._cache = {"ticker_aliases": {"OLDSYM": "NEWSYM"}}
            try:
                I.remap_symbols(db.conn)
                self.assertEqual(I.remap_symbols(db.conn), [])
            finally:
                CFG._cache = {}


class Folders(unittest.TestCase):
    def test_ingest_creates_its_own_inbox_and_archive(self):
        # git does not track empty directories, so these cannot be assumed present.
        import ingest as I
        self.assertTrue(os.path.isdir(I.INBOX))
        self.assertTrue(os.path.isdir(I.ARCHIVE))


if __name__ == "__main__":
    unittest.main()


class PositionSnapshots(unittest.TestCase):
    """A snapshot replaces one broker's positions and must leave the others alone.

    upsert_positions used to `DELETE FROM positions` outright — correct when Robinhood was
    the only source, and silent data loss once a second market existed. A US sync deleted
    every Zerodha and Paytm holding, and nothing caught it because the US figures it was
    checked against stayed perfectly correct.
    """

    def test_a_us_snapshot_leaves_india_untouched(self):
        with TempDB() as db:
            import ingest as I
            db.position("TEACO", 10, 100.0, broker="zerodha", currency="INR")
            db.position("PM1-FUND", 5, 50.0, broker="paytm", currency="INR", asset="mf")
            I.upsert_positions(db.conn, [{"ticker": "PHONECO", "quantity": 1, "price": 200.0}], broker="robinhood")
            db.conn.commit()
            got = {r["broker"]: r["n"] for r in db.conn.execute(
                "SELECT broker, COUNT(*) n FROM positions GROUP BY broker")}
            self.assertEqual(got, {"robinhood": 1, "zerodha": 1, "paytm": 1})

    def test_it_does_replace_its_own_brokers_rows(self):
        with TempDB() as db:
            import ingest as I
            db.position("OLD", 99, 1.0, broker="robinhood")
            I.upsert_positions(db.conn, [{"ticker": "NEW", "quantity": 1, "price": 200.0}], broker="robinhood")
            db.conn.commit()
            rows = [r["ticker"] for r in db.conn.execute(
                "SELECT ticker FROM positions WHERE broker='robinhood'")]
            self.assertEqual(rows, ["NEW"])

    def test_a_coin_with_no_asset_field_stays_crypto(self):
        # A fresh machine has no config.json sector map, and the sync prompt used not to
        # ask for `asset`. A coin was stored as an equity and then left out of the next
        # sync's crypto quote request. The broker's own crypto history settles it.
        with TempDB() as db:
            import ingest as I
            db.tx("COINA", "2026-11-30", "buy", 0.001, 60000.0, asset="crypto")
            I.upsert_positions(db.conn, [{"ticker": "COINA", "quantity": 0.1, "price": 43000.0},
                                         {"ticker": "PHONECO", "quantity": 1, "price": 200.0}],
                               broker="robinhood")
            got = dict(db.conn.execute("SELECT ticker, asset FROM positions"))
            self.assertEqual(got, {"COINA": "crypto", "PHONECO": "equity"})

    def test_the_outgoing_snapshot_also_counts(self):
        # Crypto transferred in has no buy order, only a position.
        with TempDB() as db:
            import ingest as I
            db.position("COINB", 1, 1300.0, broker="robinhood", asset="crypto")
            I.upsert_positions(db.conn, [{"ticker": "COINB", "quantity": 2, "price": 1300.0}],
                               broker="robinhood")
            self.assertEqual(db.conn.execute("SELECT asset FROM positions").fetchone()[0], "crypto")

    def test_an_explicit_asset_wins(self):
        with TempDB() as db:
            import ingest as I
            db.tx("COINA", "2026-11-30", "buy", 0.001, 60000.0, asset="crypto")
            I.upsert_positions(db.conn, [{"ticker": "COINA", "quantity": 1, "price": 50.0,
                                          "asset": "equity"}], broker="robinhood")
            self.assertEqual(db.conn.execute("SELECT asset FROM positions").fetchone()[0], "equity")

    def test_another_brokers_crypto_is_not_evidence(self):
        with TempDB() as db:
            import ingest as I
            db.tx("ABC", "2026-11-30", "buy", 1, 1.0, broker="otherbroker", asset="crypto")
            I.upsert_positions(db.conn, [{"ticker": "ABC", "quantity": 1, "price": 1.0}],
                               broker="robinhood")
            self.assertEqual(db.conn.execute("SELECT asset FROM positions").fetchone()[0], "equity")

    def test_both_sync_prompts_ask_for_the_asset(self):
        with TempDB() as db:
            import config as CFG, sync as SY
            CFG._cache = {"broker": {"account_number": "TEST0001"}}
            for prompt in (SY.daily_prompt(db.conn, "us"), SY.bootstrap_prompt(db.conn, "us")):
                self.assertIn('"ticker","quantity","price","asset"', prompt)
                self.assertRegex(prompt, r'"crypto"\s+(?:on every row|for rows)\s+from\s+'
                                         r'get_crypto_positions')

    def test_broker_and_currency_are_stamped(self):
        with TempDB() as db:
            import ingest as I
            I.upsert_positions(db.conn, [{"ticker": "PHONECO", "quantity": 1, "price": 200.0}], broker="robinhood")
            db.conn.commit()
            r = db.conn.execute("SELECT broker,currency FROM positions").fetchone()
            self.assertEqual((r["broker"], r["currency"]), ("robinhood", "USD"))
