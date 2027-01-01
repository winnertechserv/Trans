# SPDX-License-Identifier: Apache-2.0
"""The public demo saved as files: nothing missing, nothing of this computer's."""
import json, os, re, sys, tempfile, threading, unittest, urllib.error, urllib.request
from tests.fixtures import ROOT

sys.path.insert(0, os.path.join(ROOT, "tools", "site"))
import build as SB

with open(os.path.join(ROOT, "app", "static", "index.html"), encoding="utf-8") as fh:
    PAGE = fh.read()


class SavedDemo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = os.path.join(tmp.name, "site")
        cls.n = SB.build(cls.dir)
        cls.files = set(os.listdir(os.path.join(cls.dir, SB.SAVED)))

    def saved(self, url):
        with open(os.path.join(self.dir, SB.SAVED, SB.name(url)), encoding="utf-8") as fh:
            return json.load(fh)

    def test_everything_the_page_reads_is_saved(self):
        """A new get() in the page with no file behind it is a broken tab online."""
        asked = {re.split(r"[?$'`]", u)[0].rstrip("/") for u in re.findall(r"\bget\([`'](/api/[^`']*)", PAGE)}
        kept = {u.split("?")[0].split("/{t}")[0] for u in
                SB.ALWAYS + SB.PER_MARKET + SB.PER_TICKER + SB.PER_TICKER_ONLY}
        self.assertGreater(len(asked), 15)
        self.assertEqual(asked - kept, set())

    def test_every_choice_the_page_offers_is_saved(self):
        days = re.search(r'id="dsel".*?\$\{\[([\d,]+)\]', PAGE).group(1)
        self.assertEqual(tuple(map(int, days.split(","))), SB.DAYS)
        jobs = re.search(r"const META=\{(.*?)\};", PAGE, re.S).group(1)
        self.assertEqual(tuple(re.findall(r"(\w+):\['", jobs)), SB.JOBS)
        self.assertEqual(tuple(m["key"] for m in self.saved("/api/markets")["markets"]), SB.MARKETS)

    def test_every_stock_has_its_pages(self):
        found = SB.tickers([self.saved(u.format(m=m)) for u in SB.PER_MARKET for m in SB.MARKETS])
        self.assertIn("BIGFUND", found)
        for t in found:
            for u in SB.PER_TICKER + SB.PER_TICKER_ONLY:
                for m in SB.MARKETS:
                    self.assertIn(SB.name(u.format(t=t, m=m)), self.files)

    def test_only_the_page_and_the_answers_are_there(self):
        self.assertEqual(sorted(os.listdir(self.dir)), ["index.html", SB.SAVED])
        self.assertEqual(len(self.files), self.n)
        self.assertTrue(all(f.endswith(".json") for f in self.files))

    def test_nothing_names_this_computer(self):
        for f in self.files:
            with open(os.path.join(self.dir, SB.SAVED, f), encoding="utf-8") as fh:
                text = fh.read()
            for private in (ROOT, os.path.expanduser("~"), tempfile.gettempdir(), "trans-site-"):
                self.assertNotIn(private, text, f)

    def test_the_page_says_which_day_it_is_from(self):
        with open(os.path.join(self.dir, "index.html"), encoding="utf-8") as fh:
            self.assertRegex(fh.read(300), r'<html data-public data-saved="\d{4}-\d\d-\d\d"')

    def test_it_replaces_its_own_folder_and_no_other(self):
        with tempfile.TemporaryDirectory() as d:
            kept = os.path.join(d, "letter.txt")
            with open(kept, "w") as fh:
                fh.write("mine")
            with self.assertRaises(SystemExit):
                SB.build(d)
            self.assertEqual(os.listdir(d), ["letter.txt"])
        old = os.path.join(self.dir, "old.txt")
        with open(old, "w") as fh:
            fh.write("left over")
        self.assertEqual(SB.build(self.dir), self.n)
        self.assertFalse(os.path.exists(old))

    def test_the_local_host_serves_pages_and_files_only(self):
        srv = SB.host(self.dir, 0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def code(path):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}{path}", timeout=10) as r:
                    return r.status, r.headers["Content-Type"]
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, None
        self.assertEqual(code("/us/holdings")[1], "text/html")
        self.assertEqual(code("/saved/version.json"), (200, "application/json"))
        self.assertEqual(code("/saved/nothing.json")[0], 404)
        self.assertEqual(code("/../build.py")[0], 404)


if __name__ == "__main__":
    unittest.main()
