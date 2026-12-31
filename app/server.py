"""Local dashboard server. Stdlib only — no pip install, matches the repo's
zero-dependency convention. Binds to 127.0.0.1 so it is never exposed off-machine. The one
exception is the public demo (public.py), which can only serve the invented portfolio.
"""
# SPDX-License-Identifier: Apache-2.0
import os, sys, json, urllib.parse, datetime as dt
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
import db as D, analytics as A, sync as SY, costs as C, sectors as S, ingest as I
import backup as B, config as CFG, analysis as AN, explain as EX, markets as MK
import valuation as V, neff as NF, plan as PL, local_sync as LS
import checklist as CK, figures as FG, lynch as LY, thesis as TH, watch as W
import demo as DM, invest as IV, public as PUB, guard as GD

STATIC = os.path.join(HERE, "static")

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass  # quiet

    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        if DM.on():                         # the page shows a demo reply only if it says so
            self.send_header(DM.HEADER, "1")
        if PUB.on():
            for k, v in PUB.HEADERS.items(): self.send_header(k, v)
        else:       # framed in another site's page, a click there could land on a button here
            self.send_header("X-Frame-Options", "DENY")
        self.end_headers(); self.wfile.write(b)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, default=str))

    def _failed(self, e, code=500):
        """The reason goes to the log; a stranger gets no paths or internals."""
        import traceback; traceback.print_exc()
        return self._json({"error": "Something went wrong." if PUB.on() else str(e)}, code)

    def setup(self):
        if PUB.on(): self.timeout = PUB.TIMEOUT
        super().setup()

    def version_string(self):
        return "trans" if PUB.on() else super().version_string()

    def do_GET(self):  self._route(self._get)
    def do_POST(self): self._route(self._post)

    def _route(self, fn):
        """Demo mode wraps the whole request, so nothing inside has to know about it."""
        if not PUB.on():                    # the public demo has nothing to protect
            no = GD.refuse(self.headers, urllib.parse.urlparse(self.path).path)
            if no: return self._json({"ok": False, "error": no}, 403)
        if not PUB.on() and self.headers.get(DM.HEADER) != "1":
            return fn()
        try:
            DM.prepare()
        except Exception as e:              # no sample file: never fall back to real data
            if PUB.on(): return self._failed(e)
            return self._json({"error": f"demo mode could not start: {e}"}, 500)
        with DM.session():
            return fn()

    def _get(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path
        try:
            # Client-side routing: every tab has a real URL (/holdings, /research/CLOUDCO),
            # so serve the app shell for any non-API path that is not a file request.
            # Deep links, bookmarks, back/forward and refresh then all work.
            if not p.startswith("/api/"):
                if "." in os.path.basename(p) and p != "/index.html":
                    return self._send(404, b"not found", "text/plain")
                with open(os.path.join(STATIC, "index.html"), "rb") as fh:
                    html = fh.read()
                return self._send(200, PUB.page(html) if PUB.on() else html,
                                  "text/html; charset=utf-8")
            if p == "/api/version":             # a deploy checks it reached the right commit
                return self._json({"version": PUB.version(), "public": PUB.on()})
            c = D.connect()
            mk = MK.get(q.get("market", [None])[0])["key"]
            if DM.on():
                r = DM.answer(p, c, q.get("kind", ["daily"])[0], mk)
                if r is not None:
                    return self._json(r)
            if p == "/api/markets":
                return self._json({"markets": MK.all_markets(), "default": MK.DEFAULT})
            if p == "/api/overview":
                try:
                    if not DM.on(): B.maybe_auto_backup()
                except Exception: pass
                rows, ov = A.results(c, market=mk)
                return self._json({"market": MK.get(mk), "overall": ov, "results": rows,
                                   "health": A.health(c, market=mk),
                                   "pricing_verified": C.pricing().get("verified", False)})
            if p == "/api/results":
                rows, ov = A.results(c, market=mk); return self._json({"results": rows, "overall": ov, "market": MK.get(mk)})
            if p == "/api/daily-buys":
                return self._json(A.daily_buys(c, int(q.get("days", ["30"])[0]), market=mk))
            if p == "/api/buy-program":
                return self._json(A.buy_program(c, int(q.get("days", ["30"])[0]), market=mk))
            if p == "/api/dividends":   return self._json(A.dividends(c, market=mk))
            if p == "/api/allocation":  return self._json(A.allocation(c, market=mk))
            if p == "/api/contributions": return self._json(A.contributions(c, market=mk))
            if p == "/api/costs":       return self._json(A.costs(c))
            if p == "/api/health":      return self._json(A.health(c, market=mk))
            if p.startswith("/api/trades/"):
                return self._json(A.trades(c, urllib.parse.unquote(p.rsplit("/", 1)[1]),
                                           market=mk))
            if p == "/api/fundamentals":
                ex = [x for x in (q.get("extra", [""])[0] or "").split(",") if x.strip()]
                return self._json(A.fundamentals_matrix(c, market=mk, extra=ex))
            if p.startswith("/api/fundamentals/"):
                return self._json(A.fundamentals(c, p.rsplit("/", 1)[1].upper()))
            if p == "/api/valuation":
                return self._json({**V.results(c, market=mk), "market": MK.get(mk)})
            if p.startswith("/api/valuation/"):
                t = urllib.parse.unquote(p.rsplit("/", 1)[1]).upper()
                return self._json(V.value(c, t))
            if p.startswith("/api/stock/"):
                t = urllib.parse.unquote(p[len("/api/stock/"):]).upper()
                return self._json(A.stock(c, t, market=mk))
            if p == "/api/neff":
                return self._json({**NF.results(c, market=mk), "market_meta": MK.get(mk)})
            if p == "/api/lynch":
                return self._json(LY.results(c, market=mk))
            if p == "/api/research":
                return self._json(CK.results(c, market=mk))
            if p.startswith("/api/research/"):
                return self._json(CK.detail(c, mk, urllib.parse.unquote(p[len("/api/research/"):])))
            if p == "/api/plan":
                return self._json(PL.plan(c, mk))
            if p == "/api/invest":
                return self._json(IV.view(c, mk))
            if p == "/api/sync/prompt":
                k = q.get("kind", ["daily"])[0]
                pr = SY.write_prompt_files(c)
                key = f"{mk}:{k}"
                return self._json({"kind": k, "market": MK.get(mk),
                                   "prompt": pr.get(key, pr.get(f"{mk}:daily", "")),
                                   "cursor": SY.cursor(c, mk), "inbox": SY.INBOX})
            if p == "/api/sync/local":
                return self._json(LS.status(q.get("kind", ["daily"])[0], mk))
            if p == "/api/analysis":
                return self._json({"available": AN.available(),
                                   "estimate": AN.estimate(),
                                   "reports": AN.reports(),
                                   "jobs": AN.status()})
            if p == "/api/analysis/status":
                return self._json(AN.status(q.get("job", [None])[0]))
            if p.startswith("/api/analysis/"):
                return self._json(AN.reports(p.rsplit("/", 1)[1].upper()))
            if p == "/api/backups":
                return self._json(B.status())
            if p == "/api/sectors":
                return self._json({"map": S.TICKER_SECTOR(),
                                   "metrics": S.SECTOR_METRICS, "meta": S.METRIC_META})
            return self._json({"error": "unknown endpoint"}, 404)
        except Exception as e:
            return self._failed(e)

    def _post(self):
        u = urllib.parse.urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0: raise ValueError("negative length")   # read(-1) waits for the hang-up
            if PUB.on() and n > PUB.MAX_BODY:
                return self._json({"ok": False, "error": "That request is too large."}, 413)
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict): raise ValueError("not an object")
        except ValueError:
            return self._json({"ok": False, "error": "The request was not valid JSON."}, 400)
        try:
            if DM.on() and u.path not in DM.writes():
                return self._json({"ok": False, "error": DM.off()})
            c = D.connect()
            if u.path == "/api/sync/ingest":
                total, files = I.run_inbox(c)
                D.log_tokens(c, "sync_ingest", "local", note=f"{total} rows")
                return self._json({"ok": True, "rows": total, "files": files,
                                   "cursor": SY.cursor(c)})
            if u.path == "/api/sync/local/run":
                return self._json(LS.start(body.get("kind", "daily"),
                                           MK.get(body.get("market"))["key"]))
            if u.path == "/api/neff/save":
                mk = MK.get(body.get("market"))["key"]
                NF.save(c, mk, body.get("ticker"), body.get("fields") or {})
                return self._json({"ok": True,
                                   **NF.results(c, market=mk), "market_meta": MK.get(mk)})
            if u.path == "/api/neff/propose":
                # Proposes figures for one or more benchmark cohorts and saves none of
                # them. The screen fills its boxes with the result and the user decides.
                mk = MK.get(body.get("market"))["key"]
                keys = body.get("keys")
                syms = dict(body.get("symbols") or {})
                if keys is None:
                    keys = [body.get("key") or ""]
                    if body.get("symbol"):
                        syms.setdefault(keys[0], body["symbol"])
                live = body.get("live", True) and not DM.on()
                rows = NF.results(c, market=mk)["rows"]   # once, not once per cohort
                out = {}
                for k in keys[:40]:
                    out[k] = NF.propose(c, mk, k, syms.get(k), live=live, rows=rows)
                return self._json({"ok": True, "market": mk,
                                   "proposals": out,
                                   "sources": NF.PROPOSE_SOURCES})
            if u.path == "/api/watch/add":
                return self._json(W.add(c, body.get("market"), body.get("ticker")))
            if u.path == "/api/watch/remove":
                mk = MK.get(body.get("market"))["key"]
                return self._json({"ok": True, "removed": W.remove(c, mk, body.get("ticker"))})
            if u.path == "/api/figures/refresh":
                return self._json({"ok": True, **FG.refresh(c, body.get("market"))})
            if u.path == "/api/figures/fill":
                return self._json({"ok": True, **FG.fill(c, body.get("market"))})
            if u.path == "/api/lynch/save":
                mk, t = MK.get(body.get("market"))["key"], body.get("ticker")
                f = body.get("fields") or {}
                err = LY.save_stock(c, mk, t, f) if t else LY.save_dials(c, mk, f)
                return self._json({"ok": not err, "error": err})
            if u.path == "/api/thesis/save":
                mk = MK.get(body.get("market"))["key"]
                err = TH.save(c, mk, body.get("ticker"), body.get("fields"))
                return self._json({"ok": not err, "error": err})
            if u.path == "/api/decisions/add":
                mk, t = MK.get(body.get("market"))["key"], str(body.get("ticker") or "").upper()
                row = next((r for r in CK.results(c, mk)["rows"] if r["ticker"] == t), None)
                err = TH.log(c, mk, t, body.get("action"), body.get("reason"), body.get("date"), row=row)
                return self._json({"ok": not err, "error": err})
            if u.path == "/api/decisions/delete":
                mk = MK.get(body.get("market"))["key"]
                return self._json({"ok": True, "removed": TH.delete(c, mk, body.get("id"))})
            if u.path == "/api/research/limits":
                mk = MK.get(body.get("market"))["key"]
                err = CK.save_limits(c, mk, body.get("fields"))
                return self._json({"ok": not err, "error": err})
            if u.path == "/api/plan/targets":
                mk = MK.get(body.get("market"))["key"]
                _, bad = PL.save_targets(c, mk, body.get("targets") or {})
                return self._json({"ok": not bad, "rejected": bad, **PL.plan(c, mk)})
            if u.path == "/api/plan/refresh":
                mk = MK.get(body.get("market"))["key"]
                r = PL.refresh(c, mk, force=bool(body.get("force")))
                return self._json({"ok": not r["error"], **r, **PL.plan(c, mk)})
            if u.path == "/api/plan/contribute":
                mk = MK.get(body.get("market"))["key"]
                d = PL.drift(c, mk)
                return self._json(PL.contribute(d, body.get("amount")))
            if u.path == "/api/invest/save":
                mk, t = MK.get(body.get("market"))["key"], body.get("ticker")
                f = body.get("fields")
                err = IV.save_dials(c, mk, f) if t is None else IV.save_row(c, mk, t, f)
                return self._json({**IV.view(c, mk), "ok": not err, "error": err})
            if u.path == "/api/invest/remove":
                mk = MK.get(body.get("market"))["key"]
                IV.remove(c, mk, body.get("ticker"))
                return self._json({**IV.view(c, mk), "ok": True})
            if u.path == "/api/invest/fit":
                mk = MK.get(body.get("market"))["key"]
                err = IV.apply_fit(c, mk)
                return self._json({**IV.view(c, mk), "ok": not err, "error": err})
            if u.path == "/api/invest/refresh":
                mk = MK.get(body.get("market"))["key"]
                problems = IV.refresh(c, mk)
                return self._json({**IV.view(c, mk), "ok": True, "problems": problems})
            if u.path == "/api/neff/remove":
                mk = MK.get(body.get("market"))["key"]
                NF.remove(c, mk, body.get("ticker"))
                W.remove(c, mk, body.get("ticker"))
                return self._json({"ok": True,
                                   **NF.results(c, market=mk), "market_meta": MK.get(mk)})
            if u.path == "/api/analysis/explain":
                return self._json(EX.explain(body.get("ticker"),
                                             consented=bool(body.get("consented"))))
            if u.path == "/api/analysis/probe":
                return self._json(AN.probe(body.get("ticker")))
            if u.path == "/api/analysis/estimate":
                return self._json(AN.estimate(body.get("ticker"), body.get("model")))
            if u.path == "/api/analysis/run":
                return self._json(AN.run(body.get("ticker"), body.get("date"),
                                         consented=bool(body.get("consented")),
                                         model=body.get("model")))
            if u.path == "/api/backup":
                rec = B.snapshot(kind=body.get("kind", "manual"))
                removed = B.prune()
                D.log_tokens(c, "backup", "local", note=f"{rec['file']} ({rec['n_transactions']} txns)")
                return self._json({"ok": True, "backup": rec, "pruned": removed,
                                   "note": "snapshot written and queued to Google Drive — "
                                           "Drive uploads in the background, so confirm in Drive "
                                           "that it finished."})
            if u.path == "/api/restore":
                c.close()                                 # release our handle first
                r = B.restore(body["file"], force=True)   # this process is the server
                c = D.connect()                           # reopen against restored data
                SY.write_prompt_files(D.connect())        # cursor moved -> refresh prompts
                D.log_tokens(c, "restore", "local", note=r["restored"])
                return self._json({"ok": True, **r})
            if u.path == "/api/backup/auto":
                return self._json(B.maybe_auto_backup(throttle_sec=0))
            if u.path == "/api/costs/estimate":
                return self._json(C.estimate_chars(body.get("model", "claude-sonnet-5"),
                                                   int(body.get("prompt_chars", 4000)),
                                                   int(body.get("expected_output_tokens", 1200))))
            if u.path == "/api/costs/log":
                rid = C.record(body["operation"], body.get("source", "claude_code"),
                               body.get("model"), int(body.get("input_tokens", 0)),
                               int(body.get("output_tokens", 0)),
                               1 if body.get("consented") else 0, body.get("note"))
                return self._json({"ok": True, "id": rid})
            return self._json({"error": "unknown endpoint"}, 404)
        except Exception as e:
            return self._failed(e)

def _backup_at_start():
    import threading
    def run():
        try:
            r = B.maybe_auto_backup(throttle_sec=0)
            if r.get("ran"):
                print(f"auto-backup: {r['backup']['file']} ({r['reason']})")
        except Exception as e:
            print("auto-backup skipped:", e)
    threading.Thread(target=run, daemon=True).start()

def main(port=8787):
    if PUB.on():
        found = PUB.real_data()
        if found:
            raise SystemExit("The public demo will not start beside real data. Found: "
                             + ", ".join(os.path.basename(f) for f in found)
                             + ".\nRun it from a separate clone.")
        DM.prepare()                            # a missing sample stops the start, not a visitor
    else:
        D.init()
        _backup_at_start()
    # Threaded, not the plain HTTPServer. A single-threaded server waits on one connection
    # at a time, and browsers open spare connections ahead of need and leave them idle:
    # one of those froze every other request, health checks included, until the browser
    # gave it up — so a process supervisor watching the URL restarted a healthy app each
    # time the dashboard was opened. Every request opens its own database connection
    # (D.connect() per request), so there is no shared handle to guard.
    try:
        srv = ThreadingHTTPServer(("0.0.0.0" if PUB.on() else "127.0.0.1", port), H)
    except OSError as e:
        if getattr(e, "errno", None) in (48, 98):     # EADDRINUSE (mac, linux)
            print(f"Port {port} is already in use.\n"
                  f"  Another copy may be running:  ./run.sh <other-port>\n"
                  f"  Or stop it:  pkill -f 'app/server.py'")
            raise SystemExit(1)
        raise
    print(f"{'public demo' if PUB.on() else 'portfolio dashboard'} -> http://127.0.0.1:{port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")

if __name__ == "__main__":
    main(int(sys.argv[1] if len(sys.argv) > 1 else PUB.on() and os.environ.get("PORT") or 8787))
