#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Put one tested copy of the saved demo live on Firebase Hosting, or leave things as they were.

    release.py --site SITE --folder site --version <commit> -- <test command>

  1  upload the folder as a new version, which nobody can see yet
  2  show it at a temporary address and run the test command there. If that fails, stop
  3  make the same version live
  4  run the test command again, on the real address. If that fails, or this is stopped
     part way, make the version before live again

    release.py --recover --site SITE --version <commit>
                                finish step 4 for a release that was killed before it could

The temporary address is public but hard to guess, and is deleted afterwards. If there was no
version before, going back means switching the site off until the next release.

GOOGLE_TOKEN is the sign-in, and is not passed to the test command, which gets BASE_URL and
EXPECT_VERSION. Standard library only. The calls are those of Google's own firebase-tools:
https://firebase.google.com/docs/reference/hosting/rest
"""
import argparse, concurrent.futures, gzip, hashlib, json, os, signal, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "app"))
import public as PUB        # only for its headers: this script opens no database

API = "https://firebasehosting.googleapis.com/v1beta1/"
SECRETS = ("GOOGLE_TOKEN", "ACTIONS_ID_TOKEN_REQUEST")      # what the tests have no use for

# How the host should answer: as the app does, and the page for any address without a dot.
# no-cache means ask whether it changed, so nobody sees a new page with last week's figures.
CONFIG = {"headers": [{"glob": "**", "headers": {**PUB.HEADERS, "Cache-Control": "no-cache"}}],
          "rewrites": [{"regex": "^/[^.]*$", "path": "/index.html"}]}


class Stop(Exception):
    """The release cannot go on. The message is for whoever reads the log."""


class Hosting:
    """The few Firebase Hosting calls a release needs."""

    def __init__(self, site, token, api=API, pause=2):
        self.site, self.token, self.api, self.pause = f"sites/{site}", token, api, pause

    def send(self, method, url, data, kind, allow=()):
        """One request, tried again when the fault may pass. -> (status, body)"""
        # The token goes to Google and nowhere a reply might point.
        host = urllib.parse.urlsplit(url)
        if self.api == API and (host.scheme != "https" or not (host.hostname or "").endswith(".googleapis.com")):
            raise Stop(f"will not send the sign-in to {host.hostname}")
        what = f"{method} {host.path}"
        for left in (3, 2, 1, 0):
            req = urllib.request.Request(url, data, method=method, headers={
                "Authorization": "Bearer " + self.token, "Content-Type": kind})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                with e:
                    if e.code in allow:
                        return e.code, b""
                    why = f"{e.code} {e.read(400).decode(errors='replace')}"
                if e.code != 429 and e.code < 500:
                    raise Stop(f"{what}: {why}")
            except OSError as e:
                why = str(e)
            if left:
                time.sleep(self.pause * (4 - left))
        raise Stop(f"{what}: {why}")

    def call(self, method, path, body=None, allow=(), **query):
        url = self.api + path + ("?" + urllib.parse.urlencode(query) if query else "")
        status, got = self.send(method, url, None if body is None else json.dumps(body).encode(),
                                "application/json", allow)
        return status, json.loads(got or b"{}")

    def upload(self, folder, commit):
        """-> the name of a finished version holding every file in the folder."""
        files, blobs = {}, {}
        for d, _, names in os.walk(folder):
            for n in names:
                path = os.path.join(d, n)
                with open(path, "rb") as fh:
                    blob = gzip.compress(fh.read(), mtime=0)
                digest = hashlib.sha256(blob).hexdigest()
                files["/" + os.path.relpath(path, folder).replace(os.sep, "/")] = digest
                blobs[digest] = blob
        if "/index.html" not in files:
            raise Stop(f"there is no page in {folder}")
        version = self.call("POST", self.site + "/versions",
                            {"config": CONFIG, "labels": {"commit": commit[:40].lower()}})[1]["name"]
        listed = list(files.items())
        for i in range(0, len(listed), 1000):       # the most one request may name
            got = self.call("POST", version + ":populateFiles", {"files": dict(listed[i:i + 1000])})[1]
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda h: self.send("POST", f"{got['uploadUrl']}/{h}", blobs[h],
                                                  "application/octet-stream"),
                              got.get("uploadRequiredHashes") or []))
        self.call("PATCH", version, {"status": "FINALIZED"}, updateMask="status")
        return version

    def channel(self, name):
        return self.call("GET", f"{self.site}/channels/{name}")[1]

    def live(self):
        """-> the version visitors get, or None."""
        return ((self.channel("live").get("release") or {}).get("version") or {}).get("name")

    def open(self, name):
        """A temporary address. Google deletes it after an hour if this script cannot."""
        body = {"ttl": "3600s"}
        status, got = self.call("POST", self.site + "/channels", body, allow=(409,), channelId=name)
        if status == 409:           # left by an earlier try at this commit
            got = self.call("PATCH", f"{self.site}/channels/{name}", body, updateMask="ttl")[1]
        return got["url"]

    def show(self, channel, version):
        path = f"{self.site}/channels/{channel}/releases"
        if version:
            self.call("POST", path, {}, versionName=version)
        else:
            self.call("POST", path, {"type": "SITE_DISABLE"})

    def close(self, name):
        self.call("DELETE", f"{self.site}/channels/{name}", allow=(404,))


class Release:
    def __init__(self, hosting, folder, version, check, wait=120):
        self.host, self.folder, self.version = hosting, folder, version
        self.check, self.wait = check, wait
        self.tag = "c" + version[:10].lower()

    def answers(self, url):
        """Wait until the address serves this version: a switch takes a few seconds."""
        end = time.monotonic() + self.wait
        while True:
            try:
                with urllib.request.urlopen(url + "/saved/version.json", timeout=15) as r:
                    got = json.load(r).get("version")
            except (OSError, ValueError, AttributeError) as e:
                got = f"no answer ({e})"
            if got == self.version:
                return
            if time.monotonic() > end:
                raise Stop(f"{url} should serve {self.version} and gives {got}")
            time.sleep(min(3, self.wait))

    def tested(self, url):
        self.answers(url)
        env = {k: v for k, v in os.environ.items() if not k.startswith(SECRETS)}
        if subprocess.run(self.check, env={**env, "BASE_URL": url, "EXPECT_VERSION": self.version}).returncode:
            raise Stop(f"the tests failed on {url}")

    def note(self, before=None, outcome=None):
        """What --recover needs if this process is killed: what was live."""
        path = os.environ.get("RELEASE_STATE")
        if path:
            with open(path, "w") as fh:
                json.dump({"before": before, "outcome": outcome}, fh)

    def recover(self):
        """Go back if a release was cut off after it began to go live."""
        path = os.environ.get("RELEASE_STATE") or ""
        if not os.path.exists(path):
            return "nothing to undo"
        with open(path) as fh:
            was = json.load(fh)
        if was["outcome"]:
            return "nothing to undo"
        self.host.show("live", was["before"])
        self.tidy()
        return "rolled_back"

    def tidy(self):
        try:
            self.host.close(self.tag)
        except Stop as e:               # tidying up is no reason to undo a good release
            print("note:", e)

    def run(self):
        """-> 'live', 'rejected' (never seen by visitors), 'rolled_back' or 'stuck'."""
        try:
            live_url, before = self.host.channel("live")["url"], self.host.live()
            print(f"live now: {before or 'nothing'}", flush=True)
            new = self.host.upload(self.folder, self.version)
            url = self.host.open(self.tag)
            self.host.show(self.tag, new)
            print(f"testing {new} at {url}", flush=True)
            self.tested(url)
        except BaseException as e:
            print(f"::error::Not released, and no visitor saw it: {e or type(e).__name__}", flush=True)
            self.tidy()
            return "rejected"
        try:
            self.note(before)
            self.host.show("live", new)
            self.tested(live_url)
        except BaseException as e:
            print(f"::error::Going back to {before or 'no site'}: {e or type(e).__name__}", flush=True)
            for left in (2, 1, 0):      # the one step that has to work
                try:
                    self.host.show("live", before)
                    break
                except Stop as why:
                    print("note:", why, flush=True)
                    if not left:
                        print("::error::COULD NOT GO BACK. By hand: Firebase console, Hosting, release "
                              "history, then Roll back on the release before this one.", flush=True)
                        return "stuck"
                    time.sleep(min(5, self.wait))
            self.note(before, "rolled_back")
            self.tidy()
            return "rolled_back"
        self.note(before, "live")
        print(f"live: {new} at {live_url}", flush=True)
        self.tidy()
        return "live"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--site", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--folder")
    p.add_argument("--recover", action="store_true")
    argv = list(sys.argv[1:] if argv is None else argv)
    cut = argv.index("--") if "--" in argv else len(argv)
    a, check = p.parse_args(argv[:cut]), argv[cut + 1:]
    token = os.environ.get("GOOGLE_TOKEN")
    if not token:
        p.error("GOOGLE_TOKEN is not set")
    if not a.recover and not (check and a.folder):
        p.error("give --folder, and the test command after --")

    def stopped(signum, frame):         # a cancelled job still puts things back
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise Stop("the job was stopped")

    release = Release(Hosting(a.site, token), a.folder, a.version, check,
                      float(os.environ.get("RELEASE_WAIT", 120)))
    if a.recover:
        outcome = release.recover()
    else:
        signal.signal(signal.SIGTERM, stopped)
        signal.signal(signal.SIGINT, stopped)
        outcome = release.run()
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
                fh.write(f"outcome={outcome}\n")
    print("outcome:", outcome)
    return 0 if a.recover or outcome == "live" else 1


if __name__ == "__main__":
    sys.exit(main())
