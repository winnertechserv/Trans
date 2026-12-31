# SPDX-License-Identifier: Apache-2.0
"""What goes into the public container: enough to run, and nothing of the owner's."""
import fnmatch, json, os, re, shutil, socket, subprocess, sys, tempfile, time, unittest, urllib.request
from tests.fixtures import ROOT


def read(name):
    with open(os.path.join(ROOT, name)) as fh:
        return fh.read()


def allowed():
    """The patterns .dockerignore lets through."""
    rules = [ln for ln in read(".dockerignore").splitlines() if ln and not ln.startswith("#")]
    assert rules[0] == "*" and all(r.startswith("!") for r in rules[1:]), "must refuse everything first"
    return [r[1:] for r in rules[1:]]


def gets_in(path):
    return any(fnmatch.fnmatchcase(path, p) and path.count("/") == p.count("/") for p in allowed())


class Image(unittest.TestCase):
    def test_personal_files_stay_out(self):
        for f in ("config.json", "portfolio.db", "portfolio.db-wal", "portfolio.db.pre-restore", ".git/config",
                  "data/export.csv", "sync/inbox/orders.json", "sync/archive/tradebook.csv", "analysis/report.md",
                  "samples/portfolio.db", "app/portfolio.db", "app/notes.json", ".demo/today.db", ".env"):
            with self.subTest(file=f):
                self.assertFalse(gets_in(f))

    def test_nothing_is_copied_wholesale(self):
        for line in re.findall(r"^COPY (.+)$", read("Dockerfile"), re.M):
            self.assertNotIn(line.split()[0], (".", "./", "*"))
        self.assertNotRegex(read("Dockerfile"), r"(?m)^ADD ")

    def test_it_does_not_run_as_root_and_the_base_is_pinned(self):
        text = read("Dockerfile")
        self.assertRegex(text, r"(?m)^FROM \S+@sha256:[0-9a-f]{64}$")
        self.assertRegex(text, r"(?m)^USER trans$")
        self.assertIn("TRANS_PUBLIC_DEMO=1", text)

    def test_the_files_it_names_are_enough_to_run(self):
        """Builds the image's /srv in a temp folder, by the same two files, and starts it."""
        srv = tempfile.mkdtemp(prefix="trans-image-")
        self.addCleanup(shutil.rmtree, srv, ignore_errors=True)
        for line in re.findall(r"^COPY (.+)$", read("Dockerfile"), re.M):
            *sources, dest = line.split()
            for s in sources:
                full = os.path.join(ROOT, s)
                found = [s] if os.path.isfile(full) else [
                    os.path.relpath(os.path.join(d, f), ROOT) for d, _, fs in os.walk(full) for f in fs]
                for f in filter(gets_in, found):
                    to = os.path.join(srv, dest, os.path.relpath(f, s) if os.path.isdir(full) else os.path.basename(f))
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    shutil.copy2(os.path.join(ROOT, f), to)
        # As in the container: the code is not the app's to change, and one folder is.
        os.mkdir(os.path.join(srv, ".demo"))
        folders = [d for d, _, _ in os.walk(srv) if not d.endswith(".demo")]
        self.addCleanup(lambda: [os.chmod(d, 0o755) for d in folders])
        for d in folders:
            os.chmod(d, 0o555)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {**os.environ, "TRANS_PUBLIC_DEMO": "1", "TRANS_VERSION": "abc", "PORT": str(port),
               "PYTHONDONTWRITEBYTECODE": "1"}
        p = subprocess.Popen([sys.executable, "app/server.py"], cwd=srv, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(p.stderr.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)

        def ask(path):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
                return r.read().decode()

        for _ in range(100):
            try:
                got = ask("/api/version")
                break
            except OSError:
                if p.poll() is not None:
                    self.fail(p.stderr.read().decode())
                time.sleep(0.1)
        self.assertEqual(json.loads(got), {"version": "abc", "public": True})
        for path in ("/", "/api/overview?market=us", "/api/overview?market=in", "/api/research?market=us",
                     "/api/plan?market=us", "/api/invest?market=us", "/api/neff?market=us", "/api/costs",
                     "/api/analysis", "/api/backups", "/api/sync/local", "/api/sync/prompt"):
            with self.subTest(path=path):
                ask(path)
        # The app may write one folder, so nothing else may appear.
        self.assertEqual(set(os.listdir(srv)) - {".demo"},
                         {"LICENSE", "NOTICE", "config.example.json", "pricing.json", "portfolio.py", "xirr.py",
                          "app", "samples"})
        self.assertEqual(os.listdir(os.path.join(srv, "samples")), ["demo.db"])


if __name__ == "__main__":
    unittest.main()
