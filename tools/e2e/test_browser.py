# SPDX-License-Identifier: Apache-2.0
"""What a visitor sees, in a real browser.

    pip install -r tools/e2e/requirements.txt && playwright install chromium
    python3 tools/e2e/test_browser.py                                 a server of its own
    BASE_URL=https://... EXPECT_VERSION=<sha> python3 tools/e2e/test_browser.py
                                                                      one already deployed

E2E_CHANNEL=chrome uses the Chrome you have, and then `playwright install` is not needed.

Three things are tested: the ordinary app, the public demo, and the public demo saved as
plain files (tools/site/build.py). Given a BASE_URL it only reads, and only the tests for
the kind of demo found there run. Otherwise the app is
copied to a temp folder and started from there, so a portfolio.db beside your clone is
never opened. Set E2E_SHOTS to a folder for a screenshot of how each test ended.

This lives in tools/ because Playwright is not in the standard library; run_tests.py does
not run it.
"""
import functools, http.server, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time, unittest
import urllib.parse, urllib.request

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BASE = os.environ.get("BASE_URL", "").rstrip("/")
SHOTS = os.environ.get("E2E_SHOTS")
WORTH = {"us": "$1,000,000", "in": "₹5,00,00,000"}      # the sample's totals, by design
TABS = 13
REFUSED = "read-only demo"
BROKEN = r"\bNaN\b|\bundefined\b|could not (load|start)"


class Server:
    """The app, from a copy that holds tracked code and the sample and nothing else."""

    def __init__(self, public):
        self.dir = tempfile.mkdtemp(prefix="trans-e2e-")
        for d in ("app", "samples"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(self.dir, d),
                            ignore=shutil.ignore_patterns("__pycache__", "*.db-wal", "*.db-shm"))
        for f in ("config.example.json", "pricing.json", "portfolio.py", "xirr.py"):
            shutil.copy2(os.path.join(ROOT, f), self.dir)
        os.makedirs(os.path.join(self.dir, "sync", "prompts"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("TRANS_")}
        if public:
            env.update(TRANS_PUBLIC_DEMO="1", TRANS_VERSION="e2e")
        else:       # no Drive folder and no job runner, whatever this machine has
            env["HOME"] = self.dir
            subprocess.run([sys.executable, "app/samples.py", "load"], cwd=self.dir, env=env,
                           check=True, stdout=subprocess.DEVNULL)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.log = open(os.path.join(self.dir, "server.log"), "w+")
        self.proc = subprocess.Popen([sys.executable, "app/server.py", str(port)], cwd=self.dir,
                                     env=env, stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                return urllib.request.urlopen(self.url + "/api/version", timeout=2).close()
            except OSError:
                if self.proc.poll() is not None:
                    break
                time.sleep(0.1)
        self.log.seek(0)
        said = self.log.read()
        self.stop()
        raise RuntimeError("the server did not start:\n" + said)

    def stop(self):
        self.proc.terminate()
        self.proc.wait(10)
        self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)


class SavedSite:
    """The saved demo, built fresh and shown by the plain file host in build.py."""

    def __init__(self):
        sys.path.insert(0, os.path.join(ROOT, "tools", "site"))
        import build
        self.dir = tempfile.mkdtemp(prefix="trans-e2e-")
        out = os.path.join(self.dir, "site")
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "site", "build.py"), "--out", out],
                       check=True, stdout=subprocess.DEVNULL, env={**os.environ, "TRANS_VERSION": "e2e"})
        self.host = build.host(out, 0)
        self.url = f"http://127.0.0.1:{self.host.server_address[1]}"
        threading.Thread(target=self.host.serve_forever, daemon=True).start()

    def stop(self):
        self.host.shutdown()
        self.host.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


@functools.lru_cache
def deployed_as_files():
    """Is the demo at BASE_URL the saved kind? Its page carries the mark."""
    with urllib.request.urlopen(BASE, timeout=30) as r:
        return " data-saved=" in r.read(400).decode("utf-8", "replace")


class Browser(unittest.TestCase):
    PUBLIC = True
    SAVED = False

    @classmethod
    def setUpClass(cls):
        cls.url = BASE
        if BASE and deployed_as_files() != cls.SAVED:
            raise unittest.SkipTest("the other kind of demo is deployed there")
        if not BASE:
            srv = SavedSite() if cls.SAVED else Server(cls.PUBLIC)
            cls.addClassCleanup(srv.stop)
            cls.url = srv.url
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.chrome = pw.chromium.launch(channel=os.environ.get("E2E_CHANNEL") or None)
        cls.addClassCleanup(cls.chrome.close)

    def setUp(self):
        self.open_page()

    def open_page(self, **options):
        ctx = self.chrome.new_context(**options)
        self.addCleanup(ctx.close)
        self.page = p = ctx.new_page()
        p.set_default_timeout(15000)
        self.problems = []
        # A blocked script, style or request reaches the console as an error, so this also
        # fails when the Content-Security-Policy stops something the page needs.
        p.on("console", lambda m: m.type == "error" and self.problems.append("console: " + m.text))
        p.on("pageerror", lambda e: self.problems.append(f"script error: {e}"))
        p.on("request", self.saw)
        p.on("response", self.answered)

    def saw(self, r):
        u = urllib.parse.urlsplit(r.url)
        if u.scheme not in ("data", "blob") and f"{u.scheme}://{u.netloc}" != self.url:
            self.problems.append("request to another site: " + r.url)

    def answered(self, r):
        path = urllib.parse.urlsplit(r.url).path
        if r.status >= 400 and path != "/favicon.ico":
            self.problems.append(f"{r.status} from {path}")
        if self.PUBLIC and path.startswith("/api/") and r.headers.get("x-trans-demo") != "1":
            self.problems.append("a reply not marked as the demo: " + path)
        if self.SAVED and path.startswith("/api/"):
            self.problems.append("asked for a server there is not: " + path)

    def tearDown(self):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.screenshot(path=os.path.join(SHOTS, self.id().split(".", 1)[-1] + ".png"))
        self.assertEqual(self.problems, [])

    def visit(self, path):
        self.page.goto(self.url + path)
        self.settle()

    def settle(self):
        self.page.wait_for_function(
            "() => { const m = document.querySelector('#main');"
            " return m && !m.querySelector('[aria-busy]') && m.innerText.trim().length > 40 }")

    def tab(self, name):
        self.page.locator("#nav a", has_text=re.compile(f"^\\s*{re.escape(name)}\\s*$")).click()
        self.settle()

    def said(self):
        t = self.page.locator("#toast p")
        t.wait_for()
        return t.inner_text()


@unittest.skipIf(BASE, "needs a server of its own")
class AtHome(Browser):
    """The ordinary app, where saving works and demo mode is a button."""
    PUBLIC = False

    def test_a_target_is_saved_and_demo_mode_is_a_way_in_and_out(self):
        self.visit("/us/plan")
        box = self.page.locator("#main input[data-target]").first
        ticker, was = box.get_attribute("data-target"), box.input_value()
        new = "7" if was != "7" else "8"
        box.fill(new)
        self.page.click("#psave")
        self.assertEqual(self.said(), "Targets saved")
        self.visit("/us/plan")
        same = f'#main input[data-target="{ticker}"]'
        self.assertEqual(self.page.input_value(same), new)
        self.page.click("#demob")
        self.page.locator("#demobar.on").wait_for()
        self.visit("/us/plan")
        self.assertEqual(self.page.input_value(same), was)      # the demo has its own copy
        self.page.click("#demob")
        self.page.locator("#demobar:not(.on)").wait_for()
        self.visit("/us/plan")
        self.assertEqual(self.page.input_value(same), new)

    def test_another_website_cannot_change_anything(self):
        class Other(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<h1>another site</h1>")

            def log_message(self, *a): pass

        other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        target = "() => document.querySelector('#main input[data-target=\"BIGFUND\"]').value"
        self.visit("/us/plan")
        was = self.page.evaluate(target)
        ctx = self.chrome.new_context()
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(f"http://localhost:{other.server_address[1]}/")
        sent = page.evaluate("""async u => { try { await fetch(u, {method: 'POST', mode: 'no-cors',
            body: JSON.stringify({market: 'us', targets: {BIGFUND: 3}})}); return true } catch (e) { return String(e) } }""",
            self.url + "/api/plan/targets")
        self.assertIs(sent, True)                   # it did arrive; the app turned it away
        self.visit("/us/plan")
        self.assertEqual(self.page.evaluate(target), was)


class Demo:
    """What holds for both kinds of public demo."""
    VERSION = "/api/version"

    def test_it_is_the_version_that_was_deployed(self):
        with urllib.request.urlopen(self.url + self.VERSION, timeout=30) as r:
            got = json.load(r)
        self.assertEqual(got, {"version": os.environ.get("EXPECT_VERSION") or
                               (got["version"] if BASE else "e2e"), "public": True})

    def test_every_tab_opens_in_both_markets(self):
        for market, worth in WORTH.items():
            self.visit("/" + market)
            self.assertIn(worth, self.page.locator("h1").first.inner_text())
            links = self.page.locator("#nav a[href]").evaluate_all("a => a.map(x => x.getAttribute('href'))")
            self.assertEqual(len(links), TABS)
            for href in links:
                with self.subTest(path=href):
                    self.problems.clear()
                    self.visit(href)
                    text = self.page.locator("#main").inner_text()
                    self.assertNotRegex(text, BROKEN)
                    self.assertTrue(self.page.locator("h1").first.inner_text().strip())
                    self.assertEqual(self.problems, [])

    def test_there_is_no_way_to_real_data(self):
        self.visit("/us")
        self.assertEqual(self.page.locator("#demob").count(), 0)
        self.page.evaluate("localStorage.setItem('trans.demo', '0'); localStorage.setItem('trans.seen', '1')")
        self.visit("/us/holdings")
        self.assertIn("Public demo", self.page.locator("#demobar").inner_text())
        self.assertNotIn("real data", self.page.locator("body").inner_text())

    def test_the_browser_is_told_to_keep_other_sites_out(self):
        with urllib.request.urlopen(self.url + "/us", timeout=30) as r:
            policy = r.headers["Content-Security-Policy"]
            self.assertIn("default-src 'none'", policy)
            self.assertIn("frame-ancestors 'none'", policy)
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    def test_it_says_where_to_get_trans(self):
        for width in (1280, 375):
            self.page.set_viewport_size({"width": width, "height": 812})
            self.visit("/us")
            link = self.page.locator("#demobar a")
            self.assertTrue(link.is_visible())
            self.assertEqual(link.get_attribute("href"), "https://github.com/winnertechserv/trans")
            self.assertEqual(link.get_attribute("target"), "_blank")
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)

    def test_every_stock_opens(self):
        for market in WORTH:
            self.visit(f"/{market}/holdings")
            links = sorted(set(self.page.locator(f'#main a[href^="/{market}/stock/"]').evaluate_all(
                "a => a.map(x => x.getAttribute('href'))")))
            self.assertGreater(len(links), 5)
            for href in links:
                for path in (href, href.replace("/stock/", "/research/")):
                    with self.subTest(path=path):
                        self.problems.clear()
                        self.visit(path)
                        self.assertNotRegex(self.page.locator("#main").inner_text(), BROKEN)
                        self.assertEqual(self.problems, [])

    def test_a_refused_save_says_so_and_changes_nothing(self):
        self.visit("/us/plan")
        box = self.page.locator("#main input[data-target]").first
        was = box.input_value()
        box.fill("93")
        self.page.click("#psave")
        self.assertIn(REFUSED, self.said())
        self.assertTrue(self.page.is_enabled("#psave"))
        self.visit("/us/plan")
        self.assertEqual(self.page.locator("#main input[data-target]").first.input_value(), was)

    def test_regular_investing_puts_back_what_is_on_file(self):
        self.visit("/us/invest")
        box = self.page.locator('[data-iv="amount"]').first
        was = box.input_value()
        box.fill("77777")
        box.press("Tab")
        self.assertIn(REFUSED, self.said())
        self.page.wait_for_function(
            "v => document.querySelector('[data-iv=\"amount\"]')?.value === v", arg=was)

    def test_links_back_and_the_market_switch(self):
        self.visit("/us")
        self.tab("Dividends")
        self.assertTrue(self.page.url.endswith("/us/dividends"))
        self.page.go_back()
        self.page.wait_for_url("**/us")
        self.page.get_by_role("button", name="India portfolio").click()
        self.page.wait_for_function("w => document.querySelector('h1')?.innerText.includes(w)", arg=WORTH["in"])

    def test_it_fits_a_phone(self):
        self.open_page(viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True)
        for path in ("/us", "/us/holdings", "/us/plan", "/in/research"):
            with self.subTest(path=path):
                self.visit(path)
                wide = self.page.evaluate("document.documentElement.scrollWidth - innerWidth")
                self.assertLessEqual(wide, 0)
        self.page.click("#moreb")
        self.assertEqual(self.page.locator("#nav2 a").count() > 5, True)


class PublicDemo(Demo, Browser):
    """The app itself, serving the sample."""

    def test_splitting_an_amount_still_works(self):
        self.visit("/us/plan")
        self.page.fill("#pamt", "100000")
        self.page.get_by_role("button", name="Split it").click()
        self.page.locator("#pout tbody tr").first.wait_for()
        amounts = self.page.locator("#pout tbody tr td:nth-child(2)").all_inner_texts()
        total = sum(float(re.sub(r"[^\d.]", "", a)) for a in amounts)
        self.assertAlmostEqual(total, 100000, delta=1)


class SavedDemo(Demo, Browser):
    """The same demo as plain files, with no app behind it."""
    SAVED = True
    VERSION = "/saved/version.json"

    def test_it_says_which_day_the_figures_are_from(self):
        self.visit("/us")
        self.assertRegex(self.page.locator("#demobar").inner_text(), r"as of [A-Z][a-z]{2} \d{1,2}, \d{4}")

    def test_what_needs_the_app_is_off_and_says_so(self):
        self.visit("/us/plan")
        self.assertEqual(self.page.locator("#pform").count(), 0)
        self.assertIn("turned off in this demo", self.page.locator("#main").inner_text())
        self.visit("/us/neff")
        self.page.locator("[data-npull]:visible").first.click()
        self.page.wait_for_function("t => document.querySelector('#main').innerText.includes(t)", arg=REFUSED)

    def test_every_window_on_daily_buys_opens(self):
        self.visit("/us/daily-buys")
        for days in self.page.locator("#dsel option").evaluate_all("o => o.map(x => x.value)"):
            self.page.select_option("#dsel", days)
            self.page.wait_for_function(
                "d => document.querySelector('#main').innerText.includes(`last ${d} days`)", arg=days)


if __name__ == "__main__":
    unittest.main(verbosity=2)
