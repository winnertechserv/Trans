#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Save the public demo as plain files, so a host that runs no code can show it.

    python3 tools/site/build.py                 writes site/
    python3 tools/site/build.py --serve 8896    the same, then shows it on this computer

It starts the real app in public-demo mode, asks it everything the page can ask, and keeps
each answer as a file under site/saved/. The page is the same page with one mark on it that
says which day the answers are from, and it reads those files instead of a server.

The app runs from a temporary copy holding the code and the invented sample and nothing
else, so a real portfolio.db or config.json beside this clone is never opened. Standard
library only.
"""
import argparse, concurrent.futures, datetime as dt, functools, http.server, json, os, re, shutil
import socket, subprocess, sys, tempfile, time, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "app"))
import public as PUB        # only for its headers: this script opens no database

SAVED = "saved"
MARKETS = ("us", "in")
DAYS = (7, 14, 30, 60, 90)                          # the windows offered on Daily buys
JOBS = ("daily", "fundamentals", "valuations")      # the three jobs on Sync & cost

ALWAYS = ["/api/version", "/api/markets", "/api/costs", "/api/backups", "/api/analysis"]
PER_MARKET = [f"/api/{x}?market={{m}}" for x in (
    "overview", "health", "contributions", "dividends", "allocation", "plan", "invest",
    "fundamentals", "valuation", "neff", "lynch", "research")]
PER_MARKET += [f"/api/{x}?days={d}&market={{m}}" for x in ("daily-buys", "buy-program") for d in DAYS]
PER_MARKET += [f"/api/sync/{x}?kind={k}&market={{m}}" for x in ("prompt", "local") for k in JOBS]
PER_TICKER = ["/api/stock/{t}?market={m}", "/api/research/{t}?market={m}", "/api/trades/{t}?market={m}"]
PER_TICKER_ONLY = ["/api/fundamentals/{t}", "/api/analysis/{t}"]


def name(url):
    """The file an address is kept in. savedName() in index.html must agree with this."""
    return re.sub(r"[^A-Za-z0-9.-]+", "_", urllib.parse.unquote(url[len("/api/"):])) + ".json"


def tickers(reply):
    """Every symbol a reply mentions, since any of them may be a link."""
    found, todo = set(), [reply]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            if isinstance(x.get("ticker"), str):
                found.add(x["ticker"])
            todo += x.values()
        elif isinstance(x, list):
            todo += x
    return found


class App:
    """The real app in public-demo mode, from a clean copy."""

    def __enter__(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="trans-site-"))
        try:
            shutil.copytree(os.path.join(ROOT, "app"), os.path.join(self.dir, "app"),
                            ignore=lambda d, names: [n for n in names if not (
                                n.endswith(".py") or n in ("static", "index.html"))])
            os.mkdir(os.path.join(self.dir, "samples"))
            shutil.copy2(os.path.join(ROOT, "samples", "demo.db"), os.path.join(self.dir, "samples"))
            for f in ("config.example.json", "pricing.json", "portfolio.py", "xirr.py"):
                shutil.copy2(os.path.join(ROOT, f), self.dir)
            # An empty home, so the answers do not depend on what this computer has.
            env = {k: v for k, v in os.environ.items() if not k.startswith("TRANS_")}
            env.update(HOME=self.dir, TRANS_PUBLIC_DEMO="1", PYTHONDONTWRITEBYTECODE="1",
                       TRANS_VERSION=os.environ.get("TRANS_VERSION", ""))
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            self.url = f"http://127.0.0.1:{port}"
            self.log = open(os.path.join(self.dir, "server.log"), "w+")
            self.proc = subprocess.Popen([sys.executable, "app/server.py", str(port)], cwd=self.dir, env=env,
                                         stdout=self.log, stderr=subprocess.STDOUT)
            for _ in range(100):
                try:
                    self.ask("/api/version")
                    return self
                except OSError:
                    if self.proc.poll() is not None:
                        break
                    time.sleep(0.1)
            self.log.seek(0)
            raise RuntimeError("the app did not start:\n" + self.log.read())
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *exc):
        if hasattr(self, "proc"):
            self.proc.terminate()
            self.proc.wait(10)
        if hasattr(self, "log"):
            self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def ask(self, url):
        with urllib.request.urlopen(self.url + url, timeout=60) as r:
            if r.headers.get("X-Trans-Demo") != "1":
                raise RuntimeError(f"{url} was not answered from the sample")
            return r.read().decode()


def collect(app):
    """-> ({address: answer}, the page). Stops on any answer that is an error."""
    got = {}

    def ask(urls):
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            got.update(zip(urls, pool.map(app.ask, urls)))

    ask(ALWAYS + [u.format(m=m) for u in PER_MARKET for m in MARKETS])
    found = sorted(tickers([json.loads(x) for x in got.values()]))
    quoted = [urllib.parse.quote(t, safe="") for t in found]
    ask([u.format(t=t, m=m) for u in PER_TICKER for t in quoted for m in MARKETS]
        + [u.format(t=t) for u in PER_TICKER_ONLY for t in quoted])
    for url, text in got.items():
        answer = json.loads(text)
        if isinstance(answer, dict) and answer.get("error"):
            raise RuntimeError(f"{url} answered with an error: {answer['error']}")
        for private in (app.dir, os.path.expanduser("~"), ROOT):
            if len(private) > 1 and private in text:
                raise RuntimeError(f"{url} names a folder on this computer")
    return got, app.ask("/")


def mark(page, day):
    """Tell the page its answers are saved, and from when."""
    out = page.replace("<html data-public", f'<html data-public data-saved="{day}"', 1)
    if out == page:
        raise RuntimeError("the page is not marked as the public demo")
    return out


def build(out):
    """Replace the folder `out` with a fresh copy of the demo. -> how many answers."""
    out = os.path.abspath(out)
    mine = os.path.exists(os.path.join(out, SAVED, "version.json"))
    if os.path.lexists(out) and not mine and (not os.path.isdir(out) or os.listdir(out)):
        raise SystemExit(f"{out} exists and was not made by this script, so it is left alone.")
    with App() as app:
        got, page = collect(app)
    files = {name(u): text for u, text in got.items()}
    # Some disks treat a.json and A.json as one file.
    if len({f.lower() for f in files}) != len(got):
        raise RuntimeError("two addresses would be kept in the same file")
    page = mark(page, dt.date.today().isoformat())
    fresh = tempfile.mkdtemp(prefix=".site-", dir=os.path.dirname(out))
    try:
        os.chmod(fresh, 0o755)
        os.mkdir(os.path.join(fresh, SAVED))
        for f, text in {"index.html": page, **{os.path.join(SAVED, k): v for k, v in files.items()}}.items():
            with open(os.path.join(fresh, f), "w", encoding="utf-8") as fh:
                fh.write(text)
        if os.path.exists(out):
            shutil.rmtree(out)
        os.rename(fresh, out)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    return len(files)


class Host(http.server.SimpleHTTPRequestHandler):
    """A plain file host: a file if there is one, the page for any address without a dot."""

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if "." not in path:
            self.path = "/index.html"
        try:
            super().do_GET()
        except ConnectionError:     # the browser moved on before the file had arrived
            self.close_connection = True

    def end_headers(self):
        for k, v in PUB.HEADERS.items():
            self.send_header(k, v)
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def list_directory(self, path):
        return self.send_error(404)

    def log_message(self, *a):
        pass


def host(folder, port):
    return http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Host, directory=folder))


def main():
    p = argparse.ArgumentParser(description="Save the public demo as plain files.")
    p.add_argument("--out", default=os.path.join(ROOT, "site"))
    p.add_argument("--serve", type=int, metavar="PORT", help="then show it on this computer")
    a = p.parse_args()
    n = build(a.out)
    size = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(a.out) for f in fs)
    print(f"{a.out}: the page and {n} saved answers, {size / 1e6:.1f} MB")
    if a.serve:
        print(f"saved demo -> http://127.0.0.1:{a.serve}", flush=True)
        try:
            host(a.out, a.serve).serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
