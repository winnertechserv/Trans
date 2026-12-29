# SPDX-License-Identifier: Apache-2.0
"""The shipped demo: complete, fresh whenever it is installed, and never mixed with
real prices."""
import datetime as dt, json, os, shutil, sqlite3, tempfile, unittest
from tests.fixtures import ROOT

import checklist as K, config as CFG, history as H, lynch as L, neff as N, samples as S, valuation as V

LATER = dt.date.today() + dt.timedelta(days=200)


class Demo(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="trans-demo-")
        self.path = os.path.join(self.dir, "p.db")
        shutil.copy2(S.DEMO, self.path)
        with open(os.path.join(ROOT, "config.example.json")) as fh:
            saved, CFG._cache = CFG._cache, json.load(fh)
        self.addCleanup(setattr, CFG, "_cache", saved)
        self.addCleanup(shutil.rmtree, self.dir, True)

    def open(self):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c

    def test_dates_move_together_and_nothing_is_lost(self):
        before = sqlite3.connect(self.path)
        built = before.execute("SELECT value FROM meta WHERE key='demo_built'").fetchone()[0]
        tables = ("transactions", "price_history", "fundamentals", "decisions", "screen_inputs")
        n = {t: before.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
        first = before.execute("SELECT MIN(date) FROM transactions").fetchone()[0]
        before.close()
        days = S.freshen(self.path, LATER)
        self.assertEqual(days, (LATER - dt.date.fromisoformat(built)).days)
        c = self.open()
        self.assertEqual(n, {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables})
        moved = c.execute("SELECT MIN(date) FROM transactions").fetchone()[0]
        self.assertEqual((dt.date.fromisoformat(moved) - dt.date.fromisoformat(first)).days, days)
        self.assertEqual(c.execute("SELECT MAX(date) FROM price_history").fetchone()[0], LATER.isoformat())
        self.assertGreater(c.execute("SELECT MIN(text_value) FROM fundamentals WHERE"
                                     " metric='next_earnings'").fetchone()[0], LATER.isoformat())
        self.assertEqual(S.freshen(self.path, LATER), 0)

    def test_someone_elses_database_is_never_moved(self):
        c = sqlite3.connect(self.path)
        c.execute("DELETE FROM meta WHERE key='demo'"); c.commit(); c.close()
        self.assertEqual(S.freshen(self.path, LATER), 0)

    def test_every_screen_has_something_to_show(self):
        c = self.open()
        for m in ("us", "in"):
            rows = K.results(c, m)
            self.assertTrue(any(r["trend"]["ma200"] for r in rows["rows"]))
            self.assertTrue(any(r["results"] for r in rows["rows"]) and rows["decisions"])
            self.assertTrue(any(r["verdict"]["passed"] for r in L.results(c, m)["rows"]))
            self.assertTrue(any(r["verdict"]["judged"] for r in N.results(c, m)["rows"]))
            self.assertTrue(any(r["median"] for r in V.results(c, m)["rows"]))

    def test_history_never_goes_to_the_network(self):
        self.assertEqual(H.refresh(self.open(), "PHONECO", "us", force=True), ("cached", None))


if __name__ == "__main__":
    unittest.main()
