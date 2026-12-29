# SPDX-License-Identifier: Apache-2.0
"""Demo mode never opens the owner's portfolio or config, through any endpoint."""
import http.client, json, os, re, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from tests.fixtures import ROOT, TempDB

import config as CFG, demo as DM, server as SV

SRC = open(os.path.join(ROOT, "app", "server.py")).read()


class DemoMode(unittest.TestCase):
    def setUp(self):
        self.db = TempDB().__enter__()
        self.addCleanup(self.db.__exit__)
        CFG._cache = {"broker": {"account_number": "SECRETACCT"}, "ticker_sectors": {"SECRETCO": "bank"}}
        self.db.buy("SECRETCO", "2024-01-02", 10, 100.0)
        tmp = tempfile.TemporaryDirectory(prefix="trans-demo-")
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch.object(DM, "DIR", tmp.name),
                  mock.patch.object(SV.B, "maybe_auto_backup")):
            p.start()
            self.addCleanup(p.stop)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), SV.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_address[1]

    def ask(self, path, demo=True, body=None):
        h = http.client.HTTPConnection("127.0.0.1", self.port)
        h.request("GET" if body is None else "POST", path,
                  None if body is None else json.dumps(body), {DM.HEADER: "1"} if demo else {})
        r = h.getresponse()
        text = r.read().decode()
        h.close()
        return r.status, r.getheader(DM.HEADER), text

    def test_no_get_endpoint_names_anything_of_the_owners(self):
        paths = set(re.findall(r'p == "(/api/[^"]+)"', SRC))
        paths |= {p + "PHONECO" for p in re.findall(r'p\.startswith\("(/api/[^"]+/)"\)', SRC)}
        self.assertGreater(len(paths), 20)
        for p in sorted(paths):
            for m in ("us", "in"):
                with self.subTest(path=p, market=m):
                    code, mark, text = self.ask(f"{p}?market={m}")
                    self.assertEqual((code, mark), (200, "1"))
                    for own in ("SECRETCO", "SECRETACCT", ROOT, os.path.expanduser("~")):
                        self.assertNotIn(own, text)

    def test_the_sector_list_names_only_the_samples_companies(self):
        text = self.ask("/api/sectors")[2]
        self.assertIn("PHONECO", text)
        self.assertNotIn("CARCO", text)         # in the template, not in the sample

    def test_only_listed_writes_run(self):
        for p in set(re.findall(r'u\.path == "(/api/[^"]+)"', SRC)) - DM.WRITES | {"/api/not-written-yet"}:
            with self.subTest(path=p):
                self.assertEqual(json.loads(self.ask(p, body={})[2]), {"ok": False, "error": DM.OFF})

    def test_a_write_reaches_the_demo_and_not_the_portfolio(self):
        self.assertTrue(json.loads(self.ask("/api/plan/targets", body={
            "market": "us", "targets": {"BIGFUND": 41}})[2])["ok"])
        self.assertEqual(self.db._c.execute("SELECT COUNT(*) FROM screen_inputs").fetchone()[0], 0)

    def test_real_requests_are_untouched_afterwards(self):
        self.ask("/api/overview")
        _, mark, text = self.ask("/api/overview", demo=False)
        self.assertIsNone(mark)
        self.assertIn("SECRETCO", text)
        self.assertNotIn("PHONECO", text)

    def test_a_missing_sample_is_an_error_and_never_real_data(self):
        with mock.patch.object(DM, "prepare", side_effect=OSError("gone")):
            code, _, text = self.ask("/api/overview")
        self.assertEqual(code, 500)
        self.assertNotIn("SECRETCO", text)


if __name__ == "__main__":
    unittest.main()
