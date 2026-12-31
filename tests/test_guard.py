# SPDX-License-Identifier: Apache-2.0
"""Another website open in the same browser can neither read the portfolio nor change it."""
import http.client, json, os, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from tests.fixtures import TempDB

import backup as B, config as CFG, public as PUB, server as SV

SAVE = "/api/plan/targets"


class Guard(unittest.TestCase):
    def setUp(self):
        self.db = TempDB().__enter__()
        self.addCleanup(self.db.__exit__)
        self.db.buy("SOMECO", "2024-01-02", 10, 100.0)
        p = mock.patch.object(SV.B, "maybe_auto_backup")
        p.start()
        self.addCleanup(p.stop)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), SV.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_address[1]

    def ask(self, path="/api/overview", post=False, **headers):
        """-> (status, headers, text). Underscores in names stand for dashes; {p} is the port."""
        h = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h.request("POST" if post else "GET", path,
                  json.dumps({"market": "us", "targets": {"SOMECO": 40}}) if post else None,
                  {k.replace("_", "-"): v.format(p=self.port) for k, v in headers.items()})
        r = h.getresponse()
        text = r.read().decode()
        h.close()
        return r.status, r, text

    def saved(self):
        return self.db._c.execute("SELECT COUNT(*) FROM screen_inputs").fetchone()[0]

    def test_other_websites_cannot_change_anything(self):
        for h in ({"Origin": "https://evil.example"}, {"Origin": "null"},
                  {"Origin": "http://127.0.0.1:1"},                       # another app on this computer
                  {"Origin": "https://127.0.0.1.evil.example:{p}"},
                  {"Sec_Fetch_Site": "cross-site"}, {"Sec_Fetch_Site": "same-site"},
                  {"Origin": "http://127.0.0.1:{p}", "Sec_Fetch_Site": "cross-site"}):
            with self.subTest(headers=h):
                self.assertEqual(self.ask(SAVE, post=True, **h)[0], 403)
        self.assertEqual(self.saved(), 0)

    def test_other_websites_cannot_read(self):
        code, _, text = self.ask(Sec_Fetch_Site="cross-site")
        self.assertEqual(code, 403)
        self.assertNotIn("SOMECO", text)

    def test_a_name_that_is_not_this_computers_gets_nothing(self):
        for host in ("evil.example", "evil.example:{p}", "127.0.0.1.evil.example", "localhost.evil.example",
                     "evil.example@127.0.0.1.evil.example", "", "[bad", "0.0.0.0:{p}"):
            for path in ("/api/overview", "/"):
                with self.subTest(host=host, path=path):
                    code, _, text = self.ask(path, Host=host, Sec_Fetch_Site="same-origin")
                    self.assertEqual(code, 403)
                    self.assertNotIn("SOMECO", text)

    def test_its_own_page_and_this_computers_tools_still_work(self):
        self.assertEqual(self.ask()[0], 200)                                # curl, a supervisor
        for name in ("127.0.0.1:{p}", "localhost:{p}", "LOCALHOST:{p}", "[::1]:{p}"):
            with self.subTest(host=name):
                own = {"Host": name, "Origin": "http://" + name, "Sec_Fetch_Site": "same-origin"}
                self.assertEqual(self.ask(**own)[0], 200)
                self.assertEqual(self.ask(SAVE, post=True, **own)[0], 200)
        self.assertEqual(self.ask(Sec_Fetch_Site="none")[0], 200)           # typed in the address bar

    def test_a_link_from_elsewhere_opens_the_page_but_no_site_can_frame_it(self):
        code, r, _ = self.ask("/holdings", Sec_Fetch_Site="cross-site")
        self.assertEqual((code, r.getheader("X-Frame-Options")), (200, "DENY"))

    def test_demo_mode_is_not_a_way_round(self):
        self.assertEqual(self.ask(X_Trans_Demo="1", Sec_Fetch_Site="cross-site")[0], 403)

    def test_a_listed_name_is_answered(self):
        CFG._cache = {"allowed_hosts": ["Trans.Example "]}
        own = {"Host": "trans.example", "Origin": "https://trans.example"}
        self.assertEqual(self.ask(**own)[0], 200)
        self.assertEqual(self.ask(SAVE, post=True, **own)[0], 200)
        self.assertEqual(self.ask(Host="other.example")[0], 403)

    def test_the_public_demo_answers_to_the_name_it_was_given(self):
        with mock.patch.dict(os.environ, {PUB.ENV: "1"}):
            self.assertEqual(self.ask(Host="demo.example")[0], 200)


class RestoreName(unittest.TestCase):
    def test_only_a_backup_in_the_folder_can_be_restored(self):
        with TempDB(), tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "in"))
            for f in ("portfolio-outside.db", os.path.join("in", "notes.db")):
                open(os.path.join(d, f), "w").close()
            for name in ("../portfolio-outside.db", os.path.join(d, "portfolio-outside.db"), "notes.db",
                         "..", "", "portfolio-*.db", None):
                with self.subTest(name=name), self.assertRaises(FileNotFoundError):
                    B.restore(name, os.path.join(d, "in"), force=True)


if __name__ == "__main__":
    unittest.main()
