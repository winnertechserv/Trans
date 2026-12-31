# SPDX-License-Identifier: Apache-2.0
"""A release either works or leaves visitors where they were."""
import contextlib, io, json, os, signal, subprocess, sys, tempfile, unittest
from types import SimpleNamespace
from unittest import mock
from tests.fixtures import ROOT

sys.path.insert(0, os.path.join(ROOT, "tools", "deploy"))
import release as RL

LIVE, TEST = "https://trans.example", "https://c1234567890---trans.example"
ARGS = SimpleNamespace(service="trans", region="r", project="p", version="1234567890abcdef",
                       image="reg/web@sha256:aa", runtime_account="web@p")


class Cloud(RL.Release):
    """Cloud Run in memory: which revision each address serves, and every command."""

    def __init__(self, passes=lambda url: True, broken=()):
        super().__init__(ARGS, None, wait=0)
        self.passes, self.broken = passes, list(broken)
        self.live, self.tags, self.did = "trans-old", {}, []

    def gcloud(self, *a):
        what = a[1] if a[1] == "deploy" else a[2]
        if what == "update-traffic":
            what = a[-1]
        self.did.append(what)
        if what in self.broken:
            self.broken.remove(what)
            raise RL.Stop("gcloud failed")
        if what == "describe":
            return json.dumps({"status": {"url": LIVE, "traffic": [
                {"revisionName": self.live, "percent": 100, "latestRevision": True},
                *({"revisionName": r, "tag": t, "url": TEST} for t, r in self.tags.items())]}})
        if what == "deploy":
            assert "--no-traffic" in a
            self.tags["c1234567890"] = "trans-new"
        elif what.startswith("--to-revisions="):
            self.live = what.split("=")[1]
        elif what.startswith("--remove-tags="):
            self.tags.pop(what.split("=")[1], None)
        return ""

    def tested(self, url):
        serving = self.live if url == LIVE else self.tags["c1234567890"]
        assert serving == "trans-new", "tested the wrong version"
        if not self.passes(url):
            raise RL.Stop("the tests failed")


class ReleaseTest(unittest.TestCase):
    def go(self, **kw):
        c = Cloud(**kw)
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as out:
            with mock.patch.dict(os.environ, {"RELEASE_STATE": os.path.join(d, "s.json")}):
                outcome = c.run()
                again = c.recover()     # the workflow's clean-up step must find nothing to do
        self.assertEqual(again, "nothing to undo")
        self.said = out.getvalue()
        return outcome, c

    def test_a_good_one_goes_live(self):
        outcome, c = self.go()
        self.assertEqual((outcome, c.live, c.tags), ("live", "trans-new", {}))

    def test_one_that_fails_its_tests_never_has_visitors(self):
        outcome, c = self.go(passes=lambda url: url != TEST)
        self.assertEqual((outcome, c.live, c.tags), ("rejected", "trans-old", {}))
        self.assertFalse([x for x in c.did if x.startswith("--to-revisions")])

    def test_one_that_does_not_start_never_has_visitors(self):
        outcome, c = self.go(broken=["deploy"])
        self.assertEqual((outcome, c.live), ("rejected", "trans-old"))

    def test_one_that_fails_once_live_is_undone(self):
        outcome, c = self.go(passes=lambda url: url != LIVE)
        self.assertEqual((outcome, c.live, c.tags), ("rolled_back", "trans-old", {}))

    def test_a_switch_that_fails_is_undone(self):
        outcome, c = self.go(broken=["--to-revisions=trans-new=100"])
        self.assertEqual((outcome, c.live), ("rolled_back", "trans-old"))

    def test_going_back_is_tried_again(self):
        back = "--to-revisions=trans-old=100"
        outcome, c = self.go(passes=lambda url: url != LIVE, broken=[back, back])
        self.assertEqual((outcome, c.live), ("rolled_back", "trans-old"))

    def test_when_it_cannot_go_back_it_says_how(self):
        back = "--to-revisions=trans-old=100"
        c = Cloud(passes=lambda url: url != LIVE, broken=[back] * 3)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(c.run(), "stuck")
        self.assertIn("COULD NOT GO BACK", out.getvalue())

    def test_failing_to_tidy_up_does_not_undo_a_good_one(self):
        outcome, c = self.go(broken=["--remove-tags=c1234567890"])
        self.assertEqual((outcome, c.live), ("live", "trans-new"))

    def test_one_killed_part_way_is_finished_by_recover(self):
        c = Cloud()
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.dict(os.environ, {"RELEASE_STATE": os.path.join(d, "s.json")}):
                self.assertEqual(c.recover(), "nothing to undo")    # killed before it moved anyone
                c.note("trans-old")
                c.live = "trans-new"
                self.assertEqual((c.recover(), c.live), ("rolled_back", "trans-old"))

    def test_the_tests_are_told_what_to_expect(self):
        r = RL.Release(ARGS, [sys.executable, "-c", "import os,sys;sys.exit(os.environ['BASE_URL']!='https://x'"
                              " or os.environ['EXPECT_VERSION']!='1234567890abcdef')"], wait=0)
        with mock.patch.object(r, "answers"):
            r.tested("https://x")
            with self.assertRaises(RL.Stop):
                r.tested("https://y")

    def test_an_old_version_still_answering_is_not_a_pass(self):
        r = RL.Release(ARGS, [], wait=0)
        with mock.patch.object(RL.urllib.request, "urlopen",
                               side_effect=lambda *a, **k: contextlib.closing(io.BytesIO(b'{"version":"old"}'))):
            with self.assertRaises(RL.Stop):
                r.answers("https://x", "new")

    def test_an_image_without_a_digest_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            RL.main(["--service", "s", "--region", "r", "--project", "p", "--image", "web:latest",
                     "--version", "1", "--runtime-account", "w", "--", "true"])


class Whole(unittest.TestCase):
    """The script itself, with a stand-in gcloud on the PATH, stopped as GitHub stops a job."""

    @unittest.skipIf(os.name == "nt", "signals")
    def test_a_cancelled_release_puts_visitors_back(self):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "cloud.json")
            with open(state, "w") as fh: json.dump({"live": "old", "tag": None}, fh)
            fake = os.path.join(d, "gcloud")
            with open(fake, "w") as fh:
                fh.write(f"#!{sys.executable}\n" + '''
import json, sys
p, a = %r, sys.argv
s = json.load(open(p))
for x in a:
    if x.startswith("--to-revisions="): s["live"] = x.split("=")[1]
    if x.startswith("--tag="): s["tag"] = x.split("=")[1]
json.dump(s, open(p, "w"))
if "describe" in a:
    t = [{"revisionName": s["live"], "percent": 100}]
    if s["tag"]: t.append({"revisionName": "new", "tag": s["tag"], "url": "http://test"})
    print(json.dumps({"status": {"url": "http://live", "traffic": t}}))
''' % state)
            os.chmod(fake, 0o755)
            # The tests pass beside the live one, then hang once it is live.
            check = "import os,time; print('CHECK', os.environ['BASE_URL'], flush=True); " \
                    "os.environ['BASE_URL'] == 'http://live' and time.sleep(60)"
            run = "import sys; sys.path.insert(0, %r); import release as R; " \
                  "R.Release.answers = lambda *a: None; sys.exit(R.main())" % os.path.join(ROOT, "tools", "deploy")
            p = subprocess.Popen([sys.executable, "-c", run, "--service", "t", "--region", "r", "--project", "p",
                                  "--image", "w@sha256:a", "--version", "123", "--runtime-account", "w",
                                  "--", sys.executable, "-c", check],
                                 env={**os.environ, "PATH": d + os.pathsep + os.environ["PATH"]},
                                 stdout=subprocess.PIPE, text=True)
            self.addCleanup(p.stdout.close)
            for line in p.stdout:
                if "CHECK http://live" in line:
                    break
            with open(state) as fh: self.assertEqual(json.load(fh)["live"], "new")
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(20), 1)
            with open(state) as fh: self.assertEqual(json.load(fh)["live"], "old")


if __name__ == "__main__":
    unittest.main()
