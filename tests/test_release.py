# SPDX-License-Identifier: Apache-2.0
"""A release either works or leaves visitors with what they had."""
import contextlib, io, json, os, signal, subprocess, sys, tempfile, unittest, urllib.error, urllib.request
from unittest import mock
from tests.fake_hosting import FakeHosting
from tests.fixtures import ROOT

sys.path.insert(0, os.path.join(ROOT, "tools", "deploy"))
import release as RL

NEW = "1234567890abcdef"
TAG = "c1234567890"


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.folder = os.path.join(self.dir, "site")
        os.makedirs(os.path.join(self.folder, "saved"))
        for name, text in {"index.html": "<html>new", "saved/version.json": json.dumps({"version": NEW}),
                           "saved/a.json": "{}", "saved/b.json": "{}"}.items():
            with open(os.path.join(self.folder, name), "w") as fh:
                fh.write(text)
        self.state = os.path.join(self.dir, "state.json")

    def go(self, passes=lambda where: True, live="old", fail=None):
        """-> the outcome. `passes` stands for the test command, told 'test' or 'live'."""
        self.fb = fb = FakeHosting(live)
        self.addCleanup(fb.close)
        fb.fail = fail or {}
        r = self.release = RL.Release(RL.Hosting("demo", "secret", fb.url, pause=0), self.folder, NEW, None, wait=0)

        def tested(url):
            r.answers(url)
            where = "live" if url == fb._url(fb.sites["live"]) else "test"
            if where == "test": self.assertEqual(fb.commit(), live)      # visitors still have the old one
            if not passes(where): raise RL.Stop("the tests failed")
        r.tested = tested
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.dict(os.environ, {"RELEASE_STATE": self.state}):
            outcome = r.run()
            self.again = None if outcome == "stuck" else r.recover()
        self.said = out.getvalue()
        if outcome != "stuck":      # the workflow's clean-up step must find nothing to do
            self.assertEqual(self.again, "nothing to undo")
            self.assertEqual(set(fb.channels), {"live"})
        return outcome

    def test_a_good_one_goes_live(self):
        self.assertEqual(self.go(), "live")
        self.assertEqual(self.fb.commit(), NEW)

    def test_what_goes_live_is_the_version_that_was_tested(self):
        self.go()
        shown = [c.split()[1:] for c in self.fb.calls if c.startswith("release ")]
        self.assertEqual([c for c, _ in shown], [TAG, "live"])
        self.assertEqual(shown[0][1], shown[1][1])

    def test_every_file_arrives_once(self):
        self.go()
        v = self.fb.versions[self.fb.channels["live"]]
        self.assertEqual(set(v["files"]), {"/index.html", "/saved/version.json", "/saved/a.json", "/saved/b.json"})
        self.assertEqual(self.fb.calls.count("upload"), 3)      # two of the four are the same

    def test_the_host_answers_as_the_app_does(self):
        self.go()
        url = self.fb._url(self.fb.sites["live"])
        with urllib.request.urlopen(url + "/us/holdings") as r:
            self.assertEqual(r.read(), b"<html>new")
            for k, v in RL.PUB.HEADERS.items(): self.assertEqual(r.headers[k], v)
            self.assertEqual(r.headers["Cache-Control"], "no-cache")
        with self.assertRaises(urllib.error.HTTPError) as e:    # not the page with a 200
            urllib.request.urlopen(url + "/saved/none.json")
        e.exception.close()
        self.assertEqual(e.exception.code, 404)

    def test_one_that_fails_its_tests_is_never_seen(self):
        self.assertEqual(self.go(passes=lambda w: w != "test"), "rejected")
        self.assertEqual(self.fb.commit(), "old")
        self.assertFalse([c for c in self.fb.calls if c.startswith("release live")])

    def test_an_upload_that_fails_is_never_seen(self):
        self.assertEqual(self.go(fail={"PATCH": [400]}), "rejected")
        self.assertEqual(self.fb.commit(), "old")

    def test_one_that_fails_once_live_is_undone(self):
        self.assertEqual(self.go(passes=lambda w: w != "live"), "rolled_back")
        self.assertEqual(self.fb.commit(), "old")

    def test_the_first_ever_release_is_undone_by_switching_the_site_off(self):
        self.assertEqual(self.go(passes=lambda w: w != "live", live=None), "rolled_back")
        self.assertTrue(self.fb.disabled)
        self.assertEqual(self.go(live=None), "live")

    def test_a_fault_that_passes_is_tried_again(self):
        self.assertEqual(self.go(fail={"POST sites/demo/versions": [503, 429], "release live": [500]}), "live")

    def test_going_back_is_tried_again(self):
        old = "release live sites/demo/versions/v0"
        self.assertEqual(self.go(passes=lambda w: w != "live", fail={old: [500] * 9}), "rolled_back")
        self.assertEqual(self.fb.commit(), "old")

    def test_when_it_cannot_go_back_it_says_how(self):
        old = "release live sites/demo/versions/v0"
        self.assertEqual(self.go(passes=lambda w: w != "live", fail={old: [500] * 12}), "stuck")
        self.assertIn("COULD NOT GO BACK", self.said)
        with mock.patch.dict(os.environ, {"RELEASE_STATE": self.state}):
            self.assertEqual(self.release.recover(), "rolled_back")     # the clean-up step tries once more
        self.assertEqual(self.fb.commit(), "old")

    def test_failing_to_tidy_up_does_not_undo_a_good_one(self):
        fb = FakeHosting()
        self.addCleanup(fb.close)
        fb.fail = {"DELETE": [400]}
        r = RL.Release(RL.Hosting("demo", "secret", fb.url, pause=0), self.folder, NEW, None, wait=0)
        with mock.patch.object(r, "tested"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(r.run(), "live")
            self.assertEqual(r.run(), "live")       # and the address left behind is used again

    def test_an_old_version_still_answering_is_not_a_pass(self):
        fb = FakeHosting()
        self.addCleanup(fb.close)
        fb.stale = "sites/demo/versions/v0"
        r = RL.Release(RL.Hosting("demo", "secret", fb.url, pause=0), self.folder, NEW, ["true"], wait=0)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(r.run(), "rolled_back")

    def test_the_sign_in_goes_to_google_only(self):
        for url in ("https://evil.example/x", "http://upload-firebasehosting.googleapis.com/x",
                    "https://googleapis.com.evil.example/x"):
            with self.assertRaises(RL.Stop):
                RL.Hosting("demo", "secret").send("POST", url, b"", "text/plain")

    def test_the_tests_are_told_what_to_expect_and_no_secret(self):
        check = ("import os,sys; e=os.environ; sys.exit(e['BASE_URL']!='https://x' or e['EXPECT_VERSION']!='%s'"
                 " or any('TOKEN' in k for k in e if k.startswith(('GOOGLE','ACTIONS'))))" % NEW)
        r = RL.Release(None, None, NEW, [sys.executable, "-c", check], wait=0)
        with mock.patch.object(r, "answers"), mock.patch.dict(os.environ, {
                "GOOGLE_TOKEN": "secret", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "secret"}):
            r.tested("https://x")
            with self.assertRaises(RL.Stop):
                r.tested("https://y")

    @unittest.skipIf(os.name == "nt", "signals")
    def test_a_cancelled_or_killed_release_is_put_right(self):
        """The script itself, stopped as GitHub stops a job, while the live address is being tested."""
        for sig, code in ((signal.SIGTERM, 1), (signal.SIGKILL, -signal.SIGKILL)):
            with self.subTest(signal=sig):
                fb = FakeHosting()
                self.addCleanup(fb.close)
                live, state = fb._url(fb.sites["live"]), os.path.join(self.dir, sig.name)
                check = "import os,time; print('CHECK', os.environ['BASE_URL'], flush=True); " \
                        f"os.environ['BASE_URL'] == '{live}' and time.sleep(20)"
                run = f"import sys; sys.path.insert(0, {os.path.dirname(RL.__file__)!r}); import release as R; " \
                      f"R.Hosting.__init__.__defaults__ = ({fb.url!r}, 0); sys.exit(R.main())"
                cmd = [sys.executable, "-c", run, "--site", "demo", "--version", NEW]
                env = {**os.environ, "GOOGLE_TOKEN": "secret", "RELEASE_STATE": state}
                env.pop("GITHUB_OUTPUT", None)
                p = subprocess.Popen([*cmd, "--folder", self.folder, "--", sys.executable, "-c", check],
                                     env=env, stdout=subprocess.PIPE, text=True)
                for line in p.stdout:
                    if "CHECK " + live in line:
                        break
                self.assertEqual(fb.commit(), NEW)
                p.send_signal(sig)
                self.assertEqual(p.wait(20), code)
                p.stdout.close()
                self.assertEqual(fb.commit(), "old" if sig == signal.SIGTERM else NEW)
                done = subprocess.run([*cmd, "--recover"], env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(fb.commit(), "old")


if __name__ == "__main__":
    unittest.main()
