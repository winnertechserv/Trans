#!/usr/bin/env python3
"""Refuse to commit personal data, or a portfolio that does not add up. Run before
every commit.

The privacy half checks the files git would actually track — not the working tree — so
anything correctly ignored is invisible here.

The integrity half checks the database, which is never committed, and is here for the
same reason: a commit is the last moment anyone looks. A sale FIFO cannot match against
any purchase is dropped from booked profit and from XIRR without a word, so it has to
be something that stops you rather than something you notice later.
"""
import subprocess, sys, os, json, re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)

def tracked():
    r = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                       capture_output=True, text=True)
    return [f for f in r.stdout.splitlines() if f]

FORBIDDEN_PATHS = [
    # samples/demo.db is the one database that belongs in git: entirely invented data,
    # rebuildable with samples/build_demo.py. Every other .db is someone's portfolio.
    (re.compile(r"^(?!samples/demo\.db$).*\.db$|\.db-wal$|\.db-shm$"), "SQLite database"),
    # Anything under a sync folder is raw broker data whatever its extension. The old
    # rule named only .json, so Zerodha tradebook CSVs (account code in the filename)
    # and Paytm statement PDFs (PAN, address, phone) were reported clean and committed.
    (re.compile(r"^sync/(inbox|archive)/(?!\.gitkeep$).+"), "raw broker data"),
    (re.compile(r"\.pdf$", re.I), "PDF — broker statements carry PAN and address"),
    (re.compile(r"tradebook|_statement|Transactions_\d", re.I), "broker export"),
    (re.compile(r"^(transactions|positions)\.csv$"), "exported holdings"),
    (re.compile(r"^report\.json$"), "generated report"),
    (re.compile(r"^config\.json$"), "local config with account number"),
]

def secrets():
    """Account numbers from config.json, so the check adapts to whoever runs it."""
    out = set()
    p = os.path.join(ROOT, "config.json")
    if os.path.exists(p):
        b = json.load(open(p)).get("broker", {})
        for v in b.values():
            if v and v != "REPLACE_ME" and len(str(v)) >= 6: out.add(str(v))
    return out

# Files allowed to name tickers because they describe the shipped demo, not a portfolio.
DEMO_FILES = {"samples/build_demo.py", "docs/DEMO.md"}


def holdings():
    """Your ticker list is personal — this repo is shared, so it must stay in config."""
    p = os.path.join(ROOT, "config.json")
    if not os.path.exists(p): return set()
    return {t.upper() for t in (json.load(open(p)).get("ticker_sectors") or {})}

def fifo():
    """Sales no purchase can account for — the fingerprint of a missing corporate action.

    Returns (list of complaint lines, note). Absent database is not a failure: a fresh
    clone has none, and neither does CI.
    """
    sys.path.insert(0, os.path.join(ROOT, "app"))
    try:
        import db as D, config as CFG, splits as S
    except Exception as exc:                       # a broken import must not pass silently
        return [f"  could not load the portfolio modules to check FIFO: {exc}"], None
    if not os.path.exists(D.DB_PATH):
        return [], "no database here, so nothing to replay"
    c = D.connect()
    try:
        short = S.shortfalls(c)
    finally:
        c.close()
    allowed = CFG.unmatched_ok()
    out, waived = [], 0
    for t, qty in sorted(short.items()):
        if t.upper() in allowed:
            waived += 1
            continue
        out.append(f"  {t}  <- {qty:g} share(s) sold that no purchase accounts for;"
                   " run `python3 app/splits.py`")
    n = len(short) - waived
    note = (f"{len(short) - n} acknowledged shortfall(s) waived" if waived else None)
    return out, note


def main():
    files, bad = tracked(), []
    for f in files:
        for rx, why in FORBIDDEN_PATHS:
            if rx.search(f): bad.append(f"  {f}  <- {why}")
    sec = secrets()
    if sec:
        for f in files:
            if f in ("config.example.json",) or not os.path.isfile(f): continue
            try: txt = open(f, "r", errors="ignore").read()
            except Exception: continue
            for s in sec:
                if s in txt: bad.append(f"  {f}  <- contains account number {s[:3]}***")
    # a shared repo should not disclose which tickers you hold
    held = holdings()
    if held:
        for f in files:
            if not f.endswith((".py", ".md", ".html")) or f in ("config.example.json",):
                continue
            # Two files name large-cap US tickers on purpose: the demo builder and the
            # doc describing it. A demo built from invented symbols teaches nothing, and
            # no rule can tell that apart from a leak. Exempted by exact name rather than
            # by prefix, so the hole cannot widen without someone editing this line.
            if f in DEMO_FILES:
                continue
            if not os.path.isfile(f): continue
            try: txt = open(f, "r", errors="ignore").read()
            except Exception: continue
            hits = {t for t in held if re.search(r"\b%s\b" % re.escape(t), txt)}
            # 3+ matches in one file means a holdings list, not an incidental mention
            if len(hits) >= 3:
                bad.append(f"  {f}  <- names {len(hits)} of your holdings ({', '.join(sorted(hits)[:5])}…)")
    if bad:
        print("REFUSING: personal data would be committed:\n" + "\n".join(sorted(set(bad))))
        print("\nFix .gitignore, then: git rm --cached <file>")
        return 1
    print(f"clean — {len(files)} files safe to commit"
          + (f"; {len(sec)} account number(s) checked for" if sec else ""))

    broken, note = fifo()
    if broken:
        print("\nREFUSING: a holding's sales cannot be matched to any purchase:\n"
              + "\n".join(broken))
        print("\nThat is what an unrecorded split, bonus or ADR ratio change looks like."
              "\nAdd the confirmed ratio to `splits` in config.json, or, if the shares"
              "\ngenuinely have no purchase row, say so in `unmatched_ok` with a reason.")
        return 1
    print("FIFO replay clean — every sale matches a purchase"
          + (f" ({note})" if note else ""))
    return 0

if __name__ == "__main__":
    sys.exit(main())
