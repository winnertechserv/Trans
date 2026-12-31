# SPDX-License-Identifier: Apache-2.0
"""The public demo: this app on the open internet, over the invented portfolio only.

Set TRANS_PUBLIC_DEMO=1 and the server changes in four ways, none of which a visitor can
undo with a header, a cookie or a button:

  every request is a demo request      the real-data route does not exist
  nothing is saved                     one copy of the sample serves every visitor, so a
                                       saved edit would be shown to strangers
  it will not start beside real data   a portfolio.db or config.json is a reason to stop
  it listens on every interface        a container cannot be reached on loopback

Without the variable nothing here applies and the server stays on 127.0.0.1.
"""
import os

ENV = "TRANS_PUBLIC_DEMO"
OFF = "This is a read-only demo, so nothing is saved. Run Trans on your own computer to use this."

# The POSTs that only work something out and hand it back. Anything else is refused, a new
# endpoint included, and db.connect() makes the database read-only underneath as well.
COMPUTES = {"/api/neff/propose", "/api/plan/contribute", "/api/analysis/estimate",
            "/api/costs/estimate"}

MAX_BODY = 64 * 1024        # the largest real request is a page of targets, a few KB
TIMEOUT = 30                # seconds a silent connection may hold a thread

# The page is one file with its script and styles inline, hence 'unsafe-inline'. Nothing
# may be loaded from, sent to or framed by another site.
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
}


def on():
    """Any value but empty or 0 counts, so a near miss like "true" is not a silent no."""
    return os.environ.get(ENV, "").strip() not in ("", "0")


def version():
    """The commit being served, given by whatever deployed it."""
    return os.environ.get("TRANS_VERSION", "").strip() or "dev"


def real_data():
    """Files that must not exist where the public can reach the server."""
    import config as CFG, db as D
    return [p for p in (D.DB_PATH, CFG.PATH) if os.path.exists(p)]


def page(html):
    """Tell the page it is public before its script runs. bytes -> bytes."""
    out = html.replace(b"<html", b"<html data-public", 1)
    if out == html:
        raise RuntimeError("index.html has no <html> tag to mark")
    return out
