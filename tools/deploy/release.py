#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Put one tested image live, or leave things as they were.

    release.py --service trans --region us-central1 --project P --image IMAGE@sha256:... \\
               --version <commit> --runtime-account EMAIL -- <test command>

  1  start the new version beside the live one, with no visitors
  2  run the test command against it. If that fails, stop: nobody saw it
  3  send it every visitor
  4  run the test command again, on the real address. If that fails, or this is stopped
     part way, send visitors back to the version before

    release.py --recover ...    the same options, no test command: finish step 4 for a
                                release that was killed before it could

The test command gets BASE_URL and EXPECT_VERSION. Standard library and gcloud only.
The service has to exist already: tools/deploy/setup_cloud.sh makes it.
"""
import argparse, json, os, signal, subprocess, sys, time, urllib.request

# The size of the thing, kept here so that every release sets it. One instance and none
# when idle is what keeps this inside the free allowance.
SHAPE = ["--cpu=1", "--memory=512Mi", "--concurrency=40", "--min-instances=0", "--max-instances=1",
         "--timeout=30", "--cpu-throttling", "--port=8080"]


class Stop(Exception):
    """The release cannot go on. The message is for whoever reads the log."""


class Release:
    def __init__(self, a, check, wait=120):
        self.a, self.check, self.wait = a, check, wait
        self.tag = "c" + a.version[:10].lower()

    def gcloud(self, *args):
        cmd = ["gcloud", *args, f"--project={self.a.project}", f"--region={self.a.region}", "--quiet"]
        r = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
        if r.returncode:
            raise Stop(f"gcloud {' '.join(args[:3])} failed")
        return r.stdout

    def service(self):
        return json.loads(self.gcloud("run", "services", "describe", self.a.service, "--format=json"))["status"]

    def send_to(self, revision):
        self.gcloud("run", "services", "update-traffic", self.a.service, f"--to-revisions={revision}=100")

    def answers(self, url, version):
        """Wait until the address serves this version: a switch takes a few seconds."""
        end = time.monotonic() + self.wait
        got = None
        while True:
            try:
                with urllib.request.urlopen(url + "/api/version", timeout=15) as r:
                    got = json.load(r).get("version")
            except (OSError, ValueError, AttributeError) as e:
                got = f"no answer ({e})"
            if got == version:
                return
            if time.monotonic() > end:
                raise Stop(f"{url} should serve {version} and gives {got}")
            time.sleep(min(3, self.wait))

    def tested(self, url):
        self.answers(url, self.a.version)
        env = {**os.environ, "BASE_URL": url, "EXPECT_VERSION": self.a.version}
        if subprocess.run(self.check, env=env).returncode:
            raise Stop(f"the tests failed on {url}")

    def note(self, before=None, outcome=None):
        """What --recover needs if this process is killed: where visitors were."""
        path = os.environ.get("RELEASE_STATE")
        if path:
            with open(path, "w") as fh:
                json.dump({"before": before, "outcome": outcome}, fh)

    def recover(self):
        """Put visitors back if a release was cut off after it began to move them."""
        path = os.environ.get("RELEASE_STATE") or ""
        if not os.path.exists(path):
            return "nothing to undo"
        with open(path) as fh:
            was = json.load(fh)
        if was["outcome"]:
            return "nothing to undo"
        self.send_to(was["before"])
        self.untag()
        return "rolled_back"

    def untag(self):
        try:
            self.gcloud("run", "services", "update-traffic", self.a.service, f"--remove-tags={self.tag}")
        except Stop as e:               # tidying up is no reason to undo a good release
            print("note:", e)

    def run(self):
        """-> 'live', 'rejected' (never had visitors) or 'rolled_back'."""
        now = self.service()
        live = max((t for t in now["traffic"] if t.get("percent")), key=lambda t: t["percent"])
        before = live["revisionName"]
        print(f"live now: {before}", flush=True)
        try:
            self.gcloud("run", "deploy", self.a.service, f"--image={self.a.image}", "--no-traffic",
                        f"--tag={self.tag}", f"--service-account={self.a.runtime_account}",
                        f"--set-env-vars=TRANS_VERSION={self.a.version}", *SHAPE)
            new = next((t for t in self.service()["traffic"] if t.get("tag") == self.tag), None)
            if not new:
                raise Stop("the new version did not get its test address")
            print(f"testing {new['revisionName']} at {new['url']}", flush=True)
            self.tested(new["url"])
        except BaseException as e:
            print(f"::error::Not released, and no visitor saw it: {e or type(e).__name__}", flush=True)
            self.untag()
            return "rejected"
        try:
            self.note(before)
            self.send_to(new["revisionName"])
            self.tested(now["url"])
        except BaseException as e:
            print(f"::error::Going back to {before}: {e or type(e).__name__}", flush=True)
            for left in (2, 1, 0):      # the one step that has to work
                try:
                    self.send_to(before)
                    break
                except Stop:
                    if not left:
                        print(f"::error::COULD NOT GO BACK. By hand: gcloud run services update-traffic "
                              f"{self.a.service} --region={self.a.region} --to-revisions={before}=100", flush=True)
                        return "stuck"
                    time.sleep(min(5, self.wait))
            self.note(before, "rolled_back")
            self.untag()
            return "rolled_back"
        self.note(before, "live")
        print(f"live: {new['revisionName']}", flush=True)
        self.untag()
        return "live"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    for name in ("service", "region", "project", "image", "version", "runtime-account"):
        p.add_argument("--" + name, required=True)
    argv = list(sys.argv[1:] if argv is None else argv)
    p.add_argument("--recover", action="store_true")
    if "--recover" in argv:
        outcome = Release(p.parse_args(argv), []).recover()
        print("outcome:", outcome)
        return 0
    if "--" not in argv or not argv[argv.index("--") + 1:]:
        p.error("give the test command after --")
    cut = argv.index("--")
    a = p.parse_args(argv[:cut])
    if "@sha256:" not in a.image:
        p.error("name the image by its digest, so what was tested is what runs")

    def stopped(signum, frame):         # a cancelled job still puts things back
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise Stop("the job was stopped")
    signal.signal(signal.SIGTERM, stopped)
    signal.signal(signal.SIGINT, stopped)

    outcome = Release(a, argv[cut + 1:], float(os.environ.get("RELEASE_WAIT", 120))).run()
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
            fh.write(f"outcome={outcome}\n")
    print("outcome:", outcome)
    return 0 if outcome == "live" else 1


if __name__ == "__main__":
    sys.exit(main())
