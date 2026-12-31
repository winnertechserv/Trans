# SPDX-License-Identifier: Apache-2.0
"""Which requests may reach the app: those from its own page, and from this computer's tools.

Listening on 127.0.0.1 keeps other computers out. It does not keep out other websites,
because the browser they are open in runs here. Two ways in, and what stops each:

  a page sends a command to 127.0.0.1    the browser says where a request came from
  a site points its own name here        the name is still in the Host header, and it is
  (DNS rebinding), and reads the reply   not one of this computer's

A request that says nothing about where it came from is let through: every current browser
says, so it is a script such as curl, which could read the database without asking.
"""
import urllib.parse

import config as CFG

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _host(value):
    """The name in a Host header, without its port. None if it is not one."""
    try:
        return (urllib.parse.urlsplit("//" + value).hostname or "").rstrip(".") or None
    except ValueError:
        return None


def refuse(headers, path):
    """Why this request is not answered, or None. Text is shown, so it says what to do."""
    host = headers.get("Host")
    if host is not None and _host(host) not in LOOPBACK | CFG.allowed_hosts():
        return ("Trans does not answer to this address. Open it at http://127.0.0.1, or add "
                "the name to allowed_hosts in config.json.")
    if not path.startswith("/api/"):
        return None             # a link or bookmark to a page carries nothing
    # "same-site" is refused too: it covers any other port on this computer.
    came = headers.get("Sec-Fetch-Site")
    origin = headers.get("Origin")
    if came not in (None, "same-origin", "none") or (
            origin is not None and urllib.parse.urlsplit(origin).netloc.lower() != (host or "").lower()):
        return "This request came from another website, so Trans did not answer it."
    return None
