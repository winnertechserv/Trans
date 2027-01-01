# SPDX-License-Identifier: Apache-2.0
"""Firebase Hosting in memory: the calls release.py makes, and the sites they publish.

Written from Google's reference and the source of firebase-tools. It refuses what the real
one is documented to refuse, and it is still a stand-in: only a real release proves the rest.
"""
import contextlib, gzip, hashlib, http.server, json, re, threading, urllib.parse


class FakeHosting:
    def __init__(self, live_commit="old"):
        self.versions, self.channels, self.calls, self.fail = {}, {"live": None}, [], {}
        self.stale = None           # a version the live address keeps serving, whatever is released
        self.disabled = False
        self.api = self._serve(self._api)
        self.sites = {"live": self._serve(lambda h: self._site(h, "live"))}
        if live_commit:
            self.versions["sites/demo/versions/v0"] = {
                "status": "FINALIZED", "config": {}, "need": set(), "files": {
                    "/index.html": b"<html>", "/saved/version.json": json.dumps({"version": live_commit}).encode()}}
            self.channels["live"] = "sites/demo/versions/v0"

    @property
    def url(self): return self._url(self.api) + "/v1beta1/"

    def close(self):
        for s in (self.api, *self.sites.values()):
            s.shutdown()
            s.server_close()

    def commit(self, channel="live"):
        v = self.versions.get(self.channels.get(channel))
        return json.loads(v["files"]["/saved/version.json"])["version"] if v else None

    @staticmethod
    def _url(srv): return f"http://127.0.0.1:{srv.server_address[1]}"

    @staticmethod
    def _serve(answer):
        class H(http.server.BaseHTTPRequestHandler):
            def handle_any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.body = body
                code, out, headers = answer(self)
                with contextlib.suppress(ConnectionError):
                    self.send_response(code)
                    for k, v in headers.items(): self.send_header(k, v)
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
            do_GET = do_POST = do_PATCH = do_DELETE = handle_any
            def log_message(self, *a): pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        return srv

    def _site(self, h, channel):
        v = self.versions.get(self.stale if channel == "live" and self.stale else self.channels.get(channel))
        path = urllib.parse.urlsplit(h.path).path
        if not v or channel == "live" and self.disabled:
            return 404, b"no site", {}
        headers = {}
        for rule in v["config"].get("headers", []):
            assert rule["glob"] == "**"
            headers.update(rule["headers"])
        path = "/index.html" if path == "/" else path
        if path not in v["files"]:
            path = next((r["path"] for r in v["config"].get("rewrites", []) if re.search(r["regex"], path)), None)
        if path not in v["files"]:
            return 404, b"not found", headers
        kind = "text/html; charset=utf-8" if path.endswith(".html") else "application/json"
        return 200, v["files"][path], {**headers, "Content-Type": kind}

    def _api(self, h):
        def no(code, why): return code, json.dumps({"error": why}).encode(), {}
        def yes(x): return 200, json.dumps(x).encode(), {}
        u = urllib.parse.urlsplit(h.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        path, call = u.path.replace("/v1beta1/", "", 1).lstrip("/"), h.command
        if h.headers.get("Authorization") != "Bearer secret":
            return no(401, "sign in")
        if path.startswith("upload/"):
            version, digest = re.fullmatch(r"upload/(.+)/files/(\w+)", path).groups()
            self.calls.append("upload")
            if hashlib.sha256(h.body).hexdigest() != digest: return no(400, "hash")
            v = self.versions[version]
            for name, want in v["hashes"].items():
                if want == digest: v["files"][name] = gzip.decompress(h.body)
            v["need"].discard(digest)
            return yes({})
        body = json.loads(h.body or b"{}")
        what = f"{call} {path}"
        if call == "POST" and path.endswith("/releases"):
            what = "release " + path.split("/")[3] + " " + (q.get("versionName") or body.get("type", ""))
        self.calls.append(what)
        for start, codes in self.fail.items():
            if what.startswith(start) and codes: return no(codes.pop(0), "broken on purpose")
        if call == "POST" and path == "sites/demo/versions":
            name = f"sites/demo/versions/v{len(self.versions)}"
            self.versions[name] = {"status": "CREATED", "config": body["config"], "files": {}, "need": set(), "hashes": {}}
            return yes({"name": name})
        if path.endswith(":populateFiles"):
            v, files = self.versions[path[:-len(":populateFiles")]], body["files"]
            if len(files) > 1000: return no(400, "too many")
            v["hashes"].update(files)
            v["need"] |= set(files.values())
            return yes({"uploadRequiredHashes": sorted(set(files.values())),
                        "uploadUrl": f"{self._url(self.api)}/upload/{path[:-len(':populateFiles')]}/files"})
        if call == "PATCH" and path in self.versions:
            if self.versions[path]["need"]: return no(400, "files missing")
            self.versions[path]["status"] = body["status"]
            return yes({})
        m = re.fullmatch(r"sites/demo/channels(?:/([\w-]+))?(/releases)?", path)
        if not m: return no(404, "unknown")
        name, releasing = m.groups()
        if call == "POST" and not name:
            name = q["channelId"]
            if name in self.channels: return no(409, "exists")
            self.channels[name] = None
            self.sites.setdefault(name, self._serve(lambda h: self._site(h, name)))
        elif name not in self.channels:
            return no(404, "no channel")
        elif releasing:
            if body.get("type") == "SITE_DISABLE":
                if q.get("versionName"): return no(400, "both")
                self.channels[name], self.disabled = None, True
                return yes({})
            if self.versions.get(q["versionName"], {}).get("status") != "FINALIZED": return no(400, "not finished")
            self.channels[name] = q["versionName"]
            if name == "live": self.disabled = False
            return yes({})
        elif call == "DELETE":
            if name == "live": return no(400, "live stays")
            del self.channels[name]
            return yes({})
        now = self.channels[name]
        return yes({"name": path, "url": self._url(self.sites[name]),
                    **({"release": {"version": {"name": now}}} if now else {})})
