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

# Words that can be a ticker someone holds and are ordinary text in this repo: an exchange,
# a broker's name inside a setting, and a test constant. Nothing here says who owns what.
# Add a word only when it means something else in the file that uses it.
NOT_A_HOLDING = {"BSE", "NSE", "PAYTM", "CLEAN"}

# A folio or trade id. Eight-digit dates are the same length and are left out.
ID = re.compile(r"\d{7,}")
DATE = re.compile(r"(19|20)\d\d(0[1-9]|1[0-2])([0-2]\d|3[01])$")


def holdings():
    """(tickers, ids) that belong to whoever runs this: from the database and config.json.

    Nothing about them is written here, so a clone checks for its own owner's holdings,
    and one with neither file checks for nothing.
    """
    sys.path.insert(0, os.path.join(ROOT, "app"))
    import db as D
    raw = set()
    p = os.path.join(ROOT, "config.json")
    if os.path.exists(p):
        with open(p) as fh: mine = json.load(fh)
        with open(os.path.join(ROOT, "config.example.json")) as fh: shipped = json.load(fh)
        for key in ("ticker_sectors", "splits", "unmatched_ok", "ticker_aliases", "demergers"):
            got = mine.get(key) or {}
            if got == (shipped.get(key) or {}):     # an untouched copy of the template
                continue
            raw |= set(got)
            if key in ("ticker_aliases", "demergers"):
                raw |= set(got.values())
    if os.path.exists(D.DB_PATH):
        c = D.connect()
        try:
            demo = c.execute("SELECT value FROM meta WHERE key='demo'").fetchone()
            if not (demo and demo[0] == "1"):
                for q in ("SELECT DISTINCT ticker FROM transactions",
                          "SELECT DISTINCT ticker FROM positions",
                          "SELECT DISTINCT order_id FROM transactions WHERE order_id IS NOT NULL"):
                    raw |= {str(r[0]) for r in c.execute(q)}
        finally:
            c.close()
    ids = {n for r in raw for n in ID.findall(r) if not DATE.match(n)}
    # An order id is not a ticker, and one or two letters match ordinary words.
    tickers = {t.upper() for t in raw if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.&\-]{2,24}", t)
               and re.search(r"[A-Za-z]", t) and ":" not in t and not re.search(r"[0-9a-f]{8}-", t)}
    return tickers - NOT_A_HOLDING, ids


WORD = re.compile(r"[A-Z0-9][A-Z0-9.&\-]*[A-Z0-9]")


def named(text, held, ids=()):
    """Which holdings and account-level numbers a text names. Tickers match in capitals,
    as whole words, with or without a suffix such as an exchange or series code."""
    out = set()
    for w in WORD.findall(text):
        out |= {x for x in (w, *re.split(r"[.\-]", w)) if x in held}
    return out | {n for n in ID.findall(text) if n in ids}


def unpushed():
    """[(label, text)] for branch names and commit messages no remote has yet."""
    def git(*a):
        r = subprocess.run(["git", *a], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""
    out = [("branch name", b.upper()) for b in git("branch", "--format=%(refname:short)").splitlines()]
    for m in git("log", "--branches", "--not", "--remotes", "--format=%h%n%B%x00").split("\0"):
        head, _, body = m.strip().partition("\n")
        if head: out.append((f"commit message {head}", body))
    return out


def private(files, message=None, push=False):
    """Complaint lines for every tracked file or message naming a holding."""
    held, ids = holdings()
    if not held and not ids:
        return []
    texts = [("this commit message", message)] if message is not None else []
    # Only on push: checked at commit time, a bad message could never be amended away.
    texts += unpushed() if push else []
    for f in files:
        if os.path.isfile(f) and not f.endswith((".png", ".db")):
            with open(f, errors="ignore") as fh: texts.append((f, fh.read()))
    out = []
    for where, text in texts:
        hits = sorted(named(text, held, ids))
        if hits:
            out.append(f"  {where}  <- names {len(hits)} of your holdings or ids "
                       f"({', '.join(hits[:5])}{'…' if len(hits) > 5 else ''})")
    return out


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
        # The demo carries one unmatched sale on purpose, to show what a rename looks
        # like. Without this, installing it would block every commit in a fork.
        demo = c.execute("SELECT value FROM meta WHERE key='demo'").fetchone()
        if demo and demo[0] == "1":
            return [], "the sample portfolio is installed, not your own data"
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


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    message = None
    if argv[:1] == ["--message"]:             # from .githooks/commit-msg
        with open(argv[1], errors="ignore") as fh:
            message = "\n".join(ln for ln in fh.read().splitlines() if not ln.startswith("#"))
    push = argv[:1] == ["--push"]             # from .githooks/pre-push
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
    # a shared repo should not disclose which tickers you hold, not even one
    bad += private(files, message, push)
    if bad:
        print("REFUSING: personal data would be committed:\n" + "\n".join(sorted(set(bad))))
        print("\nUse an invented name instead, or keep the file out of git: add it to"
              "\n.gitignore, then git rm --cached <file>")
        return 1
    print(f"clean — {len(files)} files safe to commit"
          + (f"; {len(sec)} account number(s) checked for" if sec else ""))
    if message is not None or push:           # the portfolio check is for you to run
        return 0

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
