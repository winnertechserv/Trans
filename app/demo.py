# SPDX-License-Identifier: Apache-2.0
"""Demo mode: the whole app over an invented portfolio, for showing it to someone.

The browser asks for it by sending `X-Trans-Demo: 1` with every request. While such a
request is being answered, `db.connect()` opens a scratch copy of samples/demo.db and
`config.load()` returns the shipped example, so no screen can reach the owner's
portfolio, account numbers or holdings list: they are never opened. That is why this is
done here and not by hiding figures in the page.

The switch is per request (a context variable), so a sync writing to the real database
in another thread carries on undisturbed.

Three things do not go through those two calls and are handled by name: backups, jobs
already running in this process, and the sync prompts, which are written to disk. A POST
works only if it is listed in WRITES, so a new endpoint is refused until someone has
looked at what it touches.
"""
import contextlib, datetime as dt, glob, os, shutil, sqlite3, threading

import config as CFG, db as D, public as PUB

DIR = os.path.join(CFG.ROOT, ".demo")
HEADER = "X-Trans-Demo"
OFF = "This is off in demo mode. Switch to your real data to use it."

# These write only to the scratch copy, and fetch nothing.
WRITES = {"/api/neff/save", "/api/neff/propose", "/api/neff/remove", "/api/watch/remove",
          "/api/lynch/save", "/api/thesis/save", "/api/decisions/add",
          "/api/decisions/delete", "/api/research/limits", "/api/plan/targets",
          "/api/plan/contribute", "/api/invest/save",
          "/api/invest/remove", "/api/invest/fit", "/api/analysis/estimate", "/api/costs/estimate"}

_lock = threading.Lock()


def on():
    return D.OVERRIDE.get() is not None


def off():
    """Why something does not run here. A public visitor has no real data to switch to."""
    return PUB.OFF if PUB.on() else OFF


def writes():
    return PUB.COMPUTES if PUB.on() else WRITES


def prepare(today=None):
    """Path of today's scratch copy, made if it is not there yet.

    Named after the day and the shipped file it came from, so tomorrow or after an
    upgrade a new copy is made rather than one replaced under a request reading it.
    Anything typed into the demo lasts until then.
    """
    import samples as S
    today = today or dt.date.today()
    path = os.path.join(DIR, f"{today.isoformat()}-{os.stat(S.DEMO).st_mtime_ns}.db")
    with _lock:
        if not os.path.exists(path):
            os.makedirs(DIR, exist_ok=True)
            for old in glob.glob(os.path.join(DIR, "*")):
                with contextlib.suppress(OSError):
                    os.remove(old)
            part = path + ".part"
            shutil.copy2(S.DEMO, part)
            S.freshen(part, today)
            os.replace(part, path)
    return path


def config(path):
    """The shipped example, with only the sample's own companies in its sector list.

    The template may map others, as examples for someone filling it in.
    """
    cfg = CFG.example()
    with contextlib.closing(sqlite3.connect(path)) as con:
        ours = {r[0] for r in con.execute("SELECT ticker FROM transactions UNION SELECT ticker"
                                          " FROM positions UNION SELECT ticker FROM fundamentals")}
    cfg["ticker_sectors"] = {t: s for t, s in cfg.get("ticker_sectors", {}).items() if t in ours}
    return cfg


@contextlib.contextmanager
def session():
    """Everything inside reads and writes the demo, in this thread only."""
    path = prepare()
    cfg = config(path)
    a = D.OVERRIDE.set(path)
    b = CFG.OVERRIDE.set(cfg)
    try:
        yield
    finally:
        CFG.OVERRIDE.reset(b)
        D.OVERRIDE.reset(a)


def answer(path, c, kind="daily", market="us"):
    """The reply for a GET that would otherwise describe this computer, or None."""
    if path == "/api/sync/prompt":
        import markets as MK, sync as SY
        return {"kind": kind, "market": MK.get(market), "cursor": SY.cursor(c, market),
                "inbox": "sync/inbox",
                "prompt": PUB.OFF if PUB.on() else "Demo mode. With your real data, the prompt to paste into Claude Code is here."}
    if path == "/api/sync/local":
        return {"available": {"ready": False, "reason": off(), "model": None},
                "supported": True, "uses_model": True, "job": None}
    if path == "/api/analysis":
        import analysis as AN
        return {"available": {"ready": False, "paid": False, "reason": off()},
                "estimate": AN.estimate(), "reports": AN.reports(), "jobs": []}
    if path == "/api/analysis/status":
        return []
    if path == "/api/backups":
        return backups()
    return None


def backups():
    import backup as B
    now = dt.datetime.now().replace(hour=8, minute=30, second=0, microsecond=0)
    resume = B.resume_info()
    rows = []
    for i, days in enumerate((2, 9, 16)):
        at = now - dt.timedelta(days=days)
        rows.append({"file": f"demo-{at:%Y%m%d}.db.gz", "created_at": at.isoformat(),
                     "bytes": 412000 - i * 9000,
                     "n_transactions": resume["n_transactions"] - i})
    return {"ready": True, "dir": "Demo Drive/trans", "backups": rows, "newest": rows[0],
            "stale_days": 2, "count": len(rows), "age_days": 2.0, "max_age_days": 7,
            "due": False, "resume": resume}
