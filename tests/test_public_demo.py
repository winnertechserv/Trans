# SPDX-License-Identifier: Apache-2.0
"""The public demo serves the sample to strangers: never real data, never a saved edit."""
import contextlib, hashlib, http.client, io, json, os, re, socket, sqlite3, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from tests.fixtures import ROOT, TempDB

import config as CFG, db as D, demo as DM, public as PUB, server as SV

SRC = open(os.path.join(ROOT, "app", "server.py")).read()
GETS = set(re.findall(r'p == "(/api/[^"]+)"', SRC)) | {
    p + "PHONECO" for p in re.findall(r'p\.startswith\("(/api/[^"]+/)"\)', SRC)}
POSTS = set(re.findall(r'u\.path == "(/api/[^"]+)"', SRC))


class PublicDemo(unittest.TestCase):
    def setUp(self):
        self.db = TempDB().__enter__()
        self.addCleanup(self.db.__exit__)
        CFG._cache = {"broker": {"account_number": "SECRETACCT"}, "ticker_sectors": {"SECRETCO": "bank"}}
        self.db.buy("SECRETCO", "2024-01-02", 10, 100.0)
        tmp = tempfile.TemporaryDirectory(prefix="trans-public-")
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for p in (mock.patch.object(DM, "DIR", os.path.join(tmp.name, "demo")),
                  mock.patch.dict(os.environ, {PUB.ENV: "1", "TRANS_VERSION": "abc123"})):
            p.start()
            self.addCleanup(p.stop)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), SV.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_address[1]

    def ask(self, path, body=None, headers=None):
        h = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        if body is not None and not isinstance(body, str):
            body = json.dumps(body)
        h.request("GET" if body is None else "POST", path, body, headers or {})
        r = h.getresponse()
        text = r.read().decode()
        h.close()
        return r.status, r, text

    def digest(self):
        """Every row of the sample being served."""
        with contextlib.closing(sqlite3.connect(DM.prepare())) as c:
            return hashlib.sha256("\n".join(c.iterdump()).encode()).hexdigest()

    def test_no_request_reaches_real_data_whatever_it_claims(self):
        self.assertGreater(len(GETS), 20)
        for p in sorted(GETS):
            for h in ({}, {DM.HEADER: "0"}, {DM.HEADER: "1"}):
                with self.subTest(path=p, headers=h):
                    code, r, text = self.ask(p, headers=h)
                    self.assertEqual((code, r.getheader(DM.HEADER)), (200, "1"))
                    for own in ("SECRETCO", "SECRETACCT", ROOT, os.path.expanduser("~")):
                        self.assertNotIn(own, text)

    def test_only_calculations_run(self):
        for p in POSTS - PUB.COMPUTES | {"/api/not-written-yet"}:
            with self.subTest(path=p):
                self.assertEqual(json.loads(self.ask(p, {})[2]), {"ok": False, "error": PUB.OFF})

    def test_calculations_answer_and_store_nothing(self):
        self.assertLessEqual(PUB.COMPUTES, POSTS)
        before = self.digest()
        for p, b in (("/api/plan/contribute", {"market": "us", "amount": "1000"}),
                     ("/api/neff/propose", {"market": "us", "keys": [""], "symbols": {"": "BIGFUND"}}),
                     ("/api/analysis/estimate", {"ticker": "PHONECO"}),
                     ("/api/costs/estimate", {})):
            with self.subTest(path=p):
                code, _, text = self.ask(p, b)
                self.assertEqual(code, 200, text)
                self.assertNotIn(PUB.OFF, text)
        self.assertEqual(self.digest(), before)

    def test_the_database_refuses_a_write_that_gets_past_the_list(self):
        with mock.patch.object(PUB, "COMPUTES", POSTS), contextlib.redirect_stderr(io.StringIO()):
            before = self.digest()
            code, _, text = self.ask("/api/plan/targets", {"market": "us", "targets": {"BIGFUND": 41}})
        self.assertEqual((code, json.loads(text)), (500, {"error": "Something went wrong."}))
        self.assertEqual(self.digest(), before)

    def test_errors_do_not_describe_the_server(self):
        with mock.patch.object(SV.A, "results", side_effect=OSError(ROOT + "/secret")), \
                contextlib.redirect_stderr(io.StringIO()):
            code, r, text = self.ask("/api/overview")
        self.assertEqual((code, json.loads(text)), (500, {"error": "Something went wrong."}))
        self.assertNotIn("Python", r.getheader("Server"))

    def test_a_missing_sample_is_an_error_and_never_real_data(self):
        with mock.patch.object(DM, "prepare", side_effect=OSError(ROOT)), \
                contextlib.redirect_stderr(io.StringIO()):
            code, _, text = self.ask("/api/overview")
        self.assertEqual((code, json.loads(text)), (500, {"error": "Something went wrong."}))

    def test_the_page_is_marked_and_locked_down(self):
        code, r, text = self.ask("/holdings")
        self.assertEqual(code, 200)
        self.assertIn("<html data-public ", text)
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")

    def test_it_reports_the_version_it_was_deployed_as(self):
        self.assertEqual(json.loads(self.ask("/api/version")[2]), {"version": "abc123", "public": True})

    def test_bad_bodies_are_answered_not_waited_for(self):
        self.assertEqual(self.ask("/api/plan/contribute", "{oops")[0], 400)
        self.assertEqual(self.ask("/api/plan/contribute", "[1]")[0], 400)
        for length, want in (("-1", b" 400 "), ("x", b" 400 "), (str(PUB.MAX_BODY + 1), b" 413 ")):
            with self.subTest(length=length), socket.create_connection(("127.0.0.1", self.port), 5) as s:
                s.sendall(f"POST /api/plan/contribute HTTP/1.0\r\nContent-Length: {length}\r\n\r\n".encode())
                self.assertIn(want, s.recv(200).split(b"\r\n")[0])

    def test_it_will_not_start_beside_real_data(self):
        with mock.patch.object(SV, "ThreadingHTTPServer") as srv:
            with self.assertRaises(SystemExit) as e:        # TempDB made a database
                SV.main(0)
            self.assertIn("test.db", str(e.exception))
            srv.assert_not_called()

    def test_it_listens_outside_only_when_public(self):
        gone = os.path.join(self.dir, "none")
        for value, host in (("1", "0.0.0.0"), ("true", "0.0.0.0"), ("", "127.0.0.1"), ("0", "127.0.0.1")):
            with self.subTest(value=value), mock.patch.dict(os.environ, {PUB.ENV: value}), \
                    mock.patch.object(PUB, "real_data", return_value=[]), \
                    mock.patch.object(D, "init") as init, mock.patch.object(SV, "_backup_at_start") as bk, \
                    mock.patch.object(D, "DB_PATH", gone), mock.patch.object(SV, "ThreadingHTTPServer") as srv, \
                    contextlib.redirect_stdout(io.StringIO()):
                SV.main(1234)
                self.assertEqual(srv.call_args[0][0], (host, 1234))
                self.assertEqual((init.called, bk.called), (host == "127.0.0.1",) * 2)


class Ordinary(unittest.TestCase):
    def test_nothing_changes_without_the_setting(self):
        with TempDB() as db, mock.patch.dict(os.environ, {PUB.ENV: ""}):
            self.assertFalse(PUB.on())
            db.D.connect().execute("DELETE FROM transactions")      # still writable
            self.assertIs(DM.writes(), DM.WRITES)


if __name__ == "__main__":
    unittest.main()
