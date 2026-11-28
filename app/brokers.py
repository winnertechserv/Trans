"""Which brokers exist, and what each one can and cannot do.

Everything in here is data. That is the whole point. A broker's quirks — whether its
API can serve order history, whether holdings arrive live or from an export — are facts
about that broker, not sentences this app says to everybody. They used to be written
into UI copy, which meant a clone belonging to someone with entirely different brokers
was shown a banner naming mine. Reading them from a registry instead means adding a
broker is a config entry, and the dashboard says nothing about brokers nobody has.

Three are built in because they are the three the repo ships integrations for. They are
defaults, not a closed list: `brokers` in config.json adds or overrides any of it, and
`app/import_csv.py` will ingest a transaction history from any broker on earth without
one being registered at all. A user with a broker nobody has written an integration for
is a first-class user of this app, not a special case.

    "brokers": {
      "fidelity": {"label": "Fidelity", "market": "us", "history": "file"},
      "zerodha":  {"history": "live"}
    }

`market` is the key of a market in markets.py; adding a broker to a market makes its
holdings show up there. `history` says where trade history comes from:

    live   the integration fetches it, so a sync brings it current
    file   it arrives as an export dropped in sync/inbox
    none   there is none, and the app should stop implying there could be

`capabilities` is free-form and advisory — it records what a broker's integration
actually reaches, so the Sync tab can describe it without any screen hardcoding it.
"""
# SPDX-License-Identifier: Apache-2.0
import config as CFG

LIVE, FILE, NONE = "live", "file", "none"

# The integrations this repo ships. Note what is NOT here: nothing about anyone's
# holdings, account numbers or positions. A broker being listed says the code knows how
# to talk to it, not that anybody uses it.
BUILTIN = {
    "robinhood": {
        "label": "Robinhood", "market": "us", "history": LIVE,
        "how": "fetched from the broker on every sync",
        "capabilities": ["orders", "positions", "quotes", "fundamentals"],
    },
    "zerodha": {
        "label": "Zerodha", "market": "in", "history": FILE,
        "how": "arrives as a tradebook export; the API serves the current day only",
        "capabilities": ["positions", "quotes", "orders-today"],
    },
    "paytm": {
        "label": "Paytm Money", "market": "in", "history": FILE,
        "how": "arrives as a periodic statement export",
        "capabilities": ["statements"],
    },
}

# What a broker nobody registered looks like. Reached by any CSV import under a new
# name, and deliberately unopinionated: the app knows a name and nothing else, which is
# exactly true.
UNKNOWN = {"label": None, "market": None, "history": FILE,
           "how": "imported from a file", "capabilities": ["import"]}

_DEFAULTS = {"history": FILE, "how": "imported from a file", "capabilities": []}


def _configured():
    try:
        raw = CFG.load().get("brokers") or {}
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def all():
    """{key: record} — the built-ins, with config layered over the top.

    Config merges per field rather than replacing a record, so overriding one broker's
    `history` does not silently drop its label and capabilities.
    """
    out = {k: dict(v) for k, v in BUILTIN.items()}
    for k, v in _configured().items():
        key = str(k).strip().lower()
        if not key:
            continue
        rec = out.setdefault(key, dict(UNKNOWN))
        if isinstance(v, dict):
            rec.update({kk: vv for kk, vv in v.items() if vv is not None})
    for key, rec in out.items():
        for f, d in _DEFAULTS.items():
            rec.setdefault(f, d)
        rec["key"] = key
        rec["label"] = rec.get("label") or key.replace("_", " ").title()
        if rec.get("history") not in (LIVE, FILE, NONE):
            rec["history"] = FILE
    return out


def get(key):
    """One broker's record. An unregistered name gets a usable one, not a KeyError.

    A name reaches here straight from imported data, so refusing to describe an unknown
    broker would turn "you imported a CSV under a new name" into a crash.
    """
    k = (key or "").strip().lower()
    rec = all().get(k)
    if rec:
        return rec
    return {**UNKNOWN, "key": k, "label": k.replace("_", " ").title() or "unknown"}


def label(key):
    return get(key)["label"]


def of_market(market):
    """Every registered broker whose holdings belong to this market, in key order."""
    return sorted(k for k, r in all().items() if r.get("market") == market)


def is_live(key):
    """Can a sync bring this broker's trade history up to date?"""
    return get(key).get("history") == LIVE


def known(c):
    """Broker keys actually present in the database, registered or not.

    The registry says what the app understands; this says what the user has. They are
    different questions, and the dashboard should describe the second.
    """
    seen = set()
    for t in ("transactions", "positions"):
        for r in c.execute(f"SELECT DISTINCT broker FROM {t}"):
            if r["broker"]:
                seen.add(r["broker"])
    return sorted(seen)


if __name__ == "__main__":
    for k, r in sorted(all().items()):
        print(f"  {r['label']:16} {r.get('market') or '—':4} history={r['history']:5}"
              f"  {', '.join(r.get('capabilities') or []) or '—'}")
