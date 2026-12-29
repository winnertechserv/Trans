"""Run the Sync tab's jobs on this machine, with a local Ollama model.

The Sync tab used to end at a prompt to paste into Claude Code, because the broker
sign-ins live in Claude Code's MCP client and nowhere this app can use. That is still
where they live. What changes here is who drives: the server starts Claude Code itself,
headless, and points it at Ollama's Anthropic-compatible endpoint, so the model answering
is the one on this machine and nothing is billed.

A small local model is not trusted with either of the two things that could go wrong:

*Numbers.* It never writes one down. The model's whole job is to issue one named read;
the raw result is taken off the event stream and Python builds the envelopes from it. A
model that transcribed forty holdings would eventually drop a digit, and nothing
downstream could tell.

*Actions.* Broker MCP servers also carry tools that place orders, sometimes as a `mode`
of the very tool that lists them. So each call gets a process of its own in which exactly
one tool is visible, that one tool is the only one allowed, and a hook refuses any call
whose arguments are not exactly the ones asked for. The hook is proved to refuse before
the first call of every run.

Everything is fetched before anything is written, so a run that dies half way leaves the
database as it was.

    python3 app/local_sync.py                       is it ready, and if not why
    python3 app/local_sync.py daily us              run a job
    python3 app/local_sync.py fundamentals us ABC  only the named holdings
    python3 app/local_sync.py daily us --dry-run    fetch and report, write nothing

Optional config.json block; every key has a default:

    "local_sync": {"model": "qwen3:8b", "ollama_url": "http://localhost:11434",
                   "claude_bin": "/path/to/claude", "servers": {"zerodha": "kite"}}
"""
# SPDX-License-Identifier: Apache-2.0
import datetime as dt
import glob
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import brokers as B
import config as CFG
import db as D
import ingest as I
import markets as MK
import sectors as S
import sync as SY
import yahoo_valuations as Y

ROOT = SY.ROOT
KINDS = ("daily", "fundamentals", "valuations")
CALL_TIMEOUT = 180          # one read; a cold model takes most of a minute to load
ATTEMPTS = 3
# Orders are asked for by the day they were created but the cursor is the day they
# filled, and a reinvestment created before a holiday fills after it. Asking a week
# further back costs nothing, because ingest dedupes on the order id.
OVERLAP_DAYS = 7


class SyncError(Exception):
    """Something the user can act on. The message is shown on screen as it is."""


# ---------------------------------------------------------------- what is installed
def settings():
    raw = CFG.load().get("local_sync")
    raw = raw if isinstance(raw, dict) else {}
    return {"model": raw.get("model"),
            "url": (raw.get("ollama_url") or "http://localhost:11434").rstrip("/"),
            "claude_bin": raw.get("claude_bin"),
            "servers": raw.get("servers") or {}}


def _http(url, body=None, timeout=3):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _num_ctx(show):
    for line in (show.get("parameters") or "").splitlines():
        p = line.split()
        if len(p) == 2 and p[0] == "num_ctx" and p[1].isdigit():
            return int(p[1])
    return 0


def pick_model(url, wanted=None):
    """The configured model, or the installed tool-calling one with the most context."""
    names = [m["name"] for m in _http(url + "/api/tags").get("models") or []]
    if wanted:
        if wanted in names or wanted + ":latest" in names:
            return wanted
        raise SyncError(f"Ollama has no model called {wanted}. Run: ollama pull {wanted}")
    best = None
    for n in names:
        show = _http(url + "/api/show", {"model": n})
        if "tools" in (show.get("capabilities") or []):
            ctx = _num_ctx(show)
            if best is None or ctx > best[0]:
                best = (ctx, n)
    if not best:
        raise SyncError("Ollama has no model that can call tools. Run: ollama pull qwen3:8b")
    return best[1]


def claude_bin(configured=None):
    """The Claude Code executable: configured, on PATH, or the desktop app's own copy."""
    if configured:
        p = os.path.expanduser(configured)
        return p if os.access(p, os.X_OK) else None
    found = shutil.which("claude")
    if found:
        return found
    for p in ("~/.local/bin/claude", "~/.claude/local/claude", "/opt/homebrew/bin/claude",
              "/usr/local/bin/claude"):
        p = os.path.expanduser(p)
        if os.access(p, os.X_OK):
            return p
    # The desktop app keeps versioned copies and deletes old ones, so look every time.
    apps = [p for p in glob.glob(os.path.expanduser(
        "~/Library/Application Support/Claude/claude-code/*/**/MacOS/claude"),
        recursive=True) if os.access(p, os.X_OK)]
    return max(apps, key=os.path.getmtime) if apps else None


def mcp_server(name):
    """This server's entry from Claude Code's own config: project first, then user."""
    try:
        with open(os.path.expanduser("~/.claude.json")) as fh:
            conf = json.load(fh)
    except (OSError, ValueError):
        return None
    here = ((conf.get("projects") or {}).get(ROOT) or {}).get("mcpServers") or {}
    return here.get(name) or (conf.get("mcpServers") or {}).get(name)


def available():
    """{ready, reason, model}. Never raises: the Sync tab renders the reason."""
    st = settings()
    out = {"ready": False, "reason": None, "model": st["model"]}
    try:
        out["model"] = pick_model(st["url"], st["model"])
    except SyncError as e:
        out["reason"] = str(e)
        return out
    except Exception:
        out["reason"] = f"Ollama is not answering at {st['url']}. Run: ollama serve"
        return out
    if not claude_bin(st["claude_bin"]):
        out["reason"] = ("Claude Code was not found. It holds the broker sign-ins, so it "
                         "has to be installed even though the model is local. Set "
                         "local_sync.claude_bin in config.json if it is somewhere unusual.")
        return out
    out["ready"] = True
    return out


# ---------------------------------------------------------------- one guarded read
# Exit 2 is the code that blocks a call. Anything unexpected in here must block too, so
# the whole body sits inside the try.
_GUARD = r'''
import json, os, sys
try:
    e = json.load(sys.stdin)
    ok = (e["tool_name"] == os.environ["TRANS_TOOL"]
          and e["tool_input"] == json.loads(os.environ["TRANS_ARGS"]))
except BaseException:
    ok = False
if not ok:
    sys.stderr.write("blocked: not the read that was asked for")
    os._exit(2)
'''


def _guard_env(tool, args):
    return {"TRANS_TOOL": tool, "TRANS_ARGS": json.dumps(args)}


def guard_blocks():
    """Does the hook refuse a wrong call, and pass the right one, on this machine?"""
    def code(tool_input):
        return subprocess.run(
            [sys.executable, "-c", _GUARD], text=True, capture_output=True, timeout=20,
            input=json.dumps({"tool_name": "t", "tool_input": tool_input}),
            env={**os.environ, **_guard_env("t", {"mode": "read"})}).returncode
    return code({"mode": "place"}) == 2 and code({"mode": "read"}) == 0


class Reader:
    """Issues broker reads through the local model, one process per read."""

    def __init__(self, server, progress=lambda msg: None):
        st = settings()
        self.server, self.progress = server, progress
        self.url = st["url"]
        self.model = pick_model(st["url"], st["model"])
        self.bin = claude_bin(st["claude_bin"])
        if not self.bin:
            raise SyncError("Claude Code was not found.")
        entry = mcp_server(server)
        if not entry:
            raise SyncError(f'Claude Code has no MCP server called "{server}". Add it '
                            "there, or name yours under local_sync.servers in config.json.")
        if not guard_blocks():
            raise SyncError("The safety check that limits the model to reads did not "
                            "pass, so nothing was started.")
        self.entry = entry
        self.calls = self.tokens_in = self.tokens_out = 0
        self._tools = None

    # -- process plumbing
    def _command(self, tool, prompt, conf, deny):
        hook = shlex.join([sys.executable, "-c", _GUARD])
        hooks = {"hooks": {"PreToolUse": [
            {"matcher": ".*", "hooks": [{"type": "command", "command": hook}]}]}}
        cmd = [self.bin, "-p", prompt, "--model", self.model,
               "--output-format", "stream-json", "--verbose", "--include-partial-messages",
               "--tools", "", "--setting-sources", "", "--settings", json.dumps(hooks),
               "--strict-mcp-config", "--mcp-config", conf,
               "--allowedTools", tool, "--permission-mode", "dontAsk",
               "--system-prompt", "You make the one tool call you are asked for, with "
                                  "exactly the input given, and nothing else.",
               "--no-session-persistence", "--max-turns", "2"]
        return cmd + (["--disallowedTools", ",".join(deny)] if deny else [])

    def _env(self, tool, args):
        # Built up rather than copied: an ANTHROPIC_API_KEY in the server's environment
        # must have no way of reaching a process that is meant to be free.
        env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "PATH", "TMPDIR",
                                          "LANG") if k in os.environ}
        env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        env.update(ANTHROPIC_BASE_URL=self.url, ANTHROPIC_AUTH_TOKEN="ollama",
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                   ENABLE_TOOL_SEARCH="false", MAX_THINKING_TOKENS="0",
                   MAX_MCP_OUTPUT_TOKENS="1000000", **_guard_env(tool, args))
        return env

    def _events(self, tool, args, prompt, deny):
        """Yield stream events, killing the process when the caller stops listening."""
        fd, conf = tempfile.mkstemp(suffix=".json")       # 0600: an entry may hold a token
        with os.fdopen(fd, "w") as fh:
            json.dump({"mcpServers": {self.server: self.entry}}, fh)
        p = subprocess.Popen(self._command(tool, prompt, conf, deny), text=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=self._env(tool, args), cwd=ROOT)
        timer = threading.Timer(CALL_TIMEOUT, p.kill)
        timer.start()
        try:
            for line in p.stdout:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
        finally:
            timer.cancel()
            p.kill()
            p.stdout.close()
            p.wait()
            os.unlink(conf)

    def _check_init(self, ev):
        me = next((s for s in ev.get("mcp_servers") or [] if s.get("name") == self.server), {})
        if me.get("status") != "connected":
            raise SyncError(f"{self.server} is not signed in. In Claude Code, open /mcp, "
                            f"sign in to {self.server}, then run this again.")
        return set(ev.get("tools") or [])

    def tools(self):
        """Every tool this server offers. Read off the start-up event, before any model."""
        if self._tools is None:
            for ev in self._events("none", {}, "Stop.", None):
                if ev.get("subtype") == "init":
                    self._tools = self._check_init(ev)
                    break
            else:
                raise SyncError("Claude Code did not start.")
        return self._tools

    # -- the read itself
    def call(self, name, args, label=None):
        """The parsed result of one tool call, or SyncError."""
        tool = f"mcp__{self.server}__{name}"
        if tool not in self.tools():
            raise SyncError(f"{self.server} no longer offers {name}.")
        self.progress(label or name.replace("_", " "))
        why = "the model did not make the call"
        for _ in range(ATTEMPTS):
            ok, got = self._attempt(tool, args)
            if ok:
                return got
            why = got
        raise SyncError(f"{name} failed after {ATTEMPTS} tries: {why}")

    def _attempt(self, tool, args):
        prompt = f"/no_think Call {tool} with exactly this input: {json.dumps(args)}"
        deny = sorted(self.tools() - {tool})
        self.calls += 1
        for ev in self._events(tool, args, prompt, deny):
            if ev.get("subtype") == "init":
                seen = self._check_init(ev)
                if seen != {tool}:
                    raise SyncError("More than the one requested tool was visible to the "
                                    "model, so the run was stopped.")
            elif ev.get("type") == "stream_event":
                e = ev.get("event") or {}
                if e.get("type") == "message_delta":
                    u = e.get("usage") or {}
                    # A repeated prompt is mostly served from cache; it was still read.
                    self.tokens_in += sum(u.get(k) or 0 for k in (
                        "input_tokens", "cache_read_input_tokens",
                        "cache_creation_input_tokens"))
                    self.tokens_out += u.get("output_tokens") or 0
            elif ev.get("type") == "user":
                for b in (ev.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        return self._result(b)
        return False, "no result before the time limit"

    @staticmethod
    def _result(block):
        text = block.get("content")
        if isinstance(text, list):
            text = "".join(x.get("text", "") for x in text if x.get("type") == "text")
        if block.get("is_error"):
            return False, str(text)[:200]
        try:
            return True, json.loads(text)
        except (TypeError, ValueError):
            return False, "the reply was not complete JSON"


# ---------------------------------------------------------------- shaping helpers
def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _chunks(xs, n):
    return [xs[i:i + n] for i in range(0, len(xs), n)]


def _held(c, broker, asset=None):
    q = "SELECT COUNT(*) FROM positions WHERE broker=? AND quantity>0"
    return c.execute(q + (" AND asset=?" if asset else ""),
                     (broker, asset) if asset else (broker,)).fetchone()[0]


def _pages(read, name, args, key, label):
    """Follow `next` until it is empty. A repeated cursor would loop for ever."""
    out, seen, cur = [], set(), None
    while True:
        d = read.call(name, {**args, **({"cursor": cur} if cur else {})}, label)["data"]
        out.extend(d.get(key) or [])
        cur = d.get("next")
        if not cur:
            return out
        if cur in seen:
            raise SyncError(f"{name} returned the same page twice.")
        seen.add(cur)


def _envelope(kind, data, **extra):
    return {"kind": kind, "fetched_at": dt.datetime.now().astimezone()
            .isoformat(timespec="seconds"), **extra, "data": data}


def _since(day):
    if not day:
        return "2022-01-01"
    return (dt.date.fromisoformat(day) - dt.timedelta(days=OVERLAP_DAYS)).isoformat()


def latest_price(q):
    """Regular or extended-hours trade, whichever happened last."""
    trades = [(q.get("venue_last_trade_time"), _f(q.get("last_trade_price"))),
              (q.get("venue_last_non_reg_trade_time"), _f(q.get("last_non_reg_trade_price")))]
    trades = [t for t in trades if t[0] and t[1]]
    return max(trades)[1] if trades else None


# ---------------------------------------------------------------- daily jobs
def robinhood_daily(c, read, only=None):
    acct, br = SY.ACCOUNT(), "robinhood"
    cur = SY.cursor(c, B.get(br)["market"])
    had_crypto = bool(cur["crypto_through"] or _held(c, br, "crypto"))
    eq = _pages(read, "get_equity_orders",
                {"account_number": acct, "states": ["filled"],
                 "created_at_gte": _since(cur["equity_through"])}, "orders", "stock orders")
    pos = _pages(read, "get_equity_positions", {"account_number": acct},
                 "positions", "stock positions")
    cr, cpos, notes = [], [], []
    try:
        cr = _pages(read, "get_crypto_orders",
                    {"rhs_account_number": acct, "state": "filled",
                     "created_at_gte": _since(cur["crypto_through"]) + "T00:00:00Z"},
                    "results", "crypto orders")
        cpos = _pages(read, "get_crypto_positions", {"rhs_account_number": acct},
                      "results", "crypto positions")
    except SyncError as e:
        if had_crypto:
            raise
        notes.append(f"crypto skipped: {e}")
    rows = ([(p["symbol"], _f(p["quantity"]), "equity") for p in pos]
            + [(p["currency"]["code"], _f(p["quantity"]), "crypto") for p in cpos])
    rows = [r for r in rows if r[1]]
    if not any(r[2] == "equity" for r in rows) and _held(c, br, "equity"):
        raise SyncError("The broker returned no stock positions but this database has "
                        "some, so nothing was changed.")
    quotes = {}
    for part in _chunks([t for t, _q, a in rows if a == "equity"], 15):
        for r in read.call("get_equity_quotes", {"symbols": part}, "stock quotes")["data"]["results"]:
            q = (r or {}).get("quote") or {}
            quotes[q.get("symbol")] = (latest_price(q), _f(q.get("adjusted_previous_close")))
    coins = [t for t, _q, a in rows if a == "crypto"]
    if coins:
        for r in read.call("get_crypto_quotes", {"symbols": [t + "-USD" for t in coins]},
                           "crypto quotes")["data"]["results"]:
            quotes[r["symbol"].replace("-", "")[:-3]] = (_f(r["mark_price"]), _f(r["open_price"]))
    missing = [t for t, _q, _a in rows if not (quotes.get(t) or (None,))[0]]
    if missing:
        raise SyncError("No price came back for " + ", ".join(missing)
                        + ", so nothing was changed.")
    return {"orders_equity": _envelope("orders_equity", eq),
            "orders_crypto": _envelope("orders_crypto", cr),
            "positions": _envelope("positions", [
                {"ticker": t, "quantity": q, "price": quotes[t][0], "asset": a}
                for t, q, a in rows], broker=br),
            "quotes": _envelope("quotes", [
                {"ticker": t, "price": quotes[t][0], "prev_close": quotes[t][1]}
                for t, _q, _a in rows])}, notes


def zerodha_daily(c, read, only=None):
    s = read.call("session", {"mode": "status"}, "session check")
    if not s.get("authenticated") or s.get("kite_session_expired"):
        raise SyncError(f"The {read.server} session has expired. In Claude Code, open "
                        f"/mcp, sign in to {read.server}, then run this again.")

    def paged(tool, mode, label):
        out = []
        while True:
            args = {"mode": mode, "limit": 500, **({"from": len(out)} if out else {})}
            d = read.call(tool, args, label)
            out.extend(d.get("data") or [])
            if not (d.get("pagination") or {}).get("has_more") or not d.get("data"):
                return out

    hold = paged("portfolio", "holdings", "holdings")
    if not hold and _held(c, "zerodha"):
        raise SyncError("The broker returned no holdings but this database has some, so "
                        "nothing was changed.")
    mf = read.call("mutual_funds", {"mode": "holdings"}, "mutual funds").get("data") or []
    trades = paged("orders", "all_trades", "today's trades")
    return {"kite_holdings": _envelope("kite_holdings", hold),
            "kite_mf_holdings": _envelope("kite_mf_holdings", mf),
            "kite_trades": _envelope("kite_trades", trades)}, []


# ---------------------------------------------------------------- filings
def annual(facts):
    """{concept: {period end: value}} — consolidated, full-year or point-in-time, in USD.

    Rows with anything in `axises` are segments and reconciling items; summing or picking
    from those is how a division's revenue ends up on the company's row.
    """
    out = {}
    for f in facts:
        v, end = _f(f.get("value")), f.get("end_date")
        unit = f.get("unit") or ""
        if f.get("axises") or v is None or not end:
            continue
        if "iso4217:" in unit and "iso4217:USD" not in unit:
            continue
        if f.get("start_date"):
            days = (dt.date.fromisoformat(end) - dt.date.fromisoformat(f["start_date"])).days
            if not 350 <= days <= 380:
                continue
        out.setdefault(f["concept"], {})[end] = v
    return out


CFO = "NetCashProvidedByUsedInOperatingActivities"
CAPEX = ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets")
_PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxes"
PRETAX = (_PRETAX + "ExtraordinaryItemsNoncontrollingInterest",
          _PRETAX + "MinorityInterestAndIncomeLossFromEquityMethodInvestments")
DA = ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
      "DepreciationAmortizationAndOther", "DepreciationAmortizationAndAccretionNet")
DA_PARTS = ("Depreciation", "AmortizationOfIntangibleAssets")
EPS, SHARES = "EarningsPerShareDiluted", "WeightedAverageNumberOfDilutedSharesOutstanding"
REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues")
COGS = ("CostOfRevenue", "CostOfGoodsAndServicesSold")
FLOW = (*REVENUE, *COGS, "OperatingIncomeLoss", "NetIncomeLoss",
        "ResearchAndDevelopmentExpense", *CAPEX, CFO)
BALANCE = ("Assets", "AssetsCurrent", "LiabilitiesCurrent", "StockholdersEquity",
           "LongTermDebtNoncurrent", "InventoryNet")


def _first(a, names, end):
    return next((a[n][end] for n in names if end in a.get(n, {})), None)


def valuation_rows(ticker, a):
    """The six inputs app/valuation.py reads, one row per fiscal year. Never a zero for a
    line the filing does not tag — the formula that needs it is withheld instead."""
    out = []
    for end in sorted({e for name in (CFO, EPS) for e in a.get(name, {})}):
        parts = [_first(a, (n,), end) for n in DA_PARTS]
        da = _first(a, DA, end)
        if da is None and None not in parts:
            da = sum(parts)
        capex = _first(a, CAPEX, end)
        vals = {"operating_cash_flow": _first(a, (CFO,), end),
                "capex": abs(capex) if capex is not None else None,
                "pretax_income": _first(a, PRETAX, end),
                "depreciation_amortisation": da,
                "eps_diluted": _first(a, (EPS,), end),
                "shares_diluted": _first(a, (SHARES,), end)}
        out += [{"ticker": ticker, "asof": end, "metric": m, "value": v}
                for m, v in vals.items() if v is not None]
    return out


def filing_ratios(a, shares=None):
    """Ratios off one annual report, so both halves of each cover the same period."""
    ends = sorted({e for n in REVENUE for e in a.get(n, {})})
    if not ends:
        return {}
    end = ends[-1]
    g = lambda *names: _first(a, names, end)
    div = lambda x, y: x / y if x is not None and y and y > 0 else None
    rev, eq, ni = g(*REVENUE), g("StockholdersEquity"), g("NetIncomeLoss")
    capex, cfo, debt = g(*CAPEX), g(CFO), g("LongTermDebtNoncurrent")
    inv = div(g("InventoryNet"), g(*COGS))
    out = {"operating_margin": div(g("OperatingIncomeLoss"), rev),
           "roe": div(ni, eq), "roa": div(ni, g("Assets")),
           "capex_to_revenue": div(capex, rev),
           "rnd_to_revenue": div(g("ResearchAndDevelopmentExpense"), rev),
           "fcf_margin": div(cfo - capex, rev) if None not in (cfo, capex) else None,
           "inventory_days": inv * 365 if inv is not None else None,
           "current_ratio": div(g("AssetsCurrent"), g("LiabilitiesCurrent")),
           "debt": debt, "debt_to_equity": div(debt, eq),
           "book_value_per_share": div(eq, shares)}
    return {k: v for k, v in out.items() if v is not None}


def trailing(quarters):
    """TTM revenue, income and margins, and growth on the year before."""
    q = sorted(quarters, key=lambda r: r["period_end_date"], reverse=True)

    def year(rows):
        # Four rows only make a year if they are four consecutive quarters.
        if len(rows) < 4:
            return None
        a, b = (dt.date.fromisoformat(rows[i]["period_end_date"]) for i in (0, 3))
        return rows[:4] if 250 <= (a - b).days <= 300 else None

    def total(rows, key):
        vals = [_f(r.get(key)) for r in rows or []]
        return sum(vals) if vals and None not in vals else None

    now, before = year(q), year(q[4:])
    rev, ni, gp = (total(now, k) for k in ("revenue", "net_income", "gross_profit"))
    prior = total(before, "revenue")
    out = {"revenue": rev, "net_income": ni}
    if rev and rev > 0:
        out["gross_margin"] = gp / rev if gp is not None else None
        out["net_margin"] = ni / rev if ni is not None else None
        out["revenue_growth"] = rev / prior - 1 if prior and prior > 0 else None
        if None not in (out["net_margin"], out["revenue_growth"]):
            out["rule_of_40"] = out["revenue_growth"] + out["net_margin"]
    return {k: v for k, v in out.items() if v is not None}


def _company(c, market, only):
    out = [t for t, _e, a in SY._holdings(c, market)
           if a == "equity" and not S.sector_of(t).endswith("_etf")]
    return [t for t in out if not only or t in only]


def _filing(read, t):
    since = (dt.date.today() - dt.timedelta(days=550)).isoformat()
    f = read.call("get_sec_filing_index", {"symbol": t, "form_type": ["10-K", "20-F"],
                                           "since": since}, f"{t}: latest annual report")
    rows = f["data"].get("filings") or []
    if not rows:
        raise SyncError("no annual report in the filing index")
    return max(rows, key=lambda r: r["date_filed"])["filing_id"]


def _facts(read, t, fid, concepts, label):
    return read.call("get_sec_filing_facts", {"filing_ids": [fid], "concepts": list(concepts)},
                     f"{t}: {label}")["data"].get("facts") or []


def robinhood_valuations(c, read, only=None):
    data, notes = [], []
    for t in _company(c, B.get("robinhood")["market"], only):
        try:
            fid = _filing(read, t)
            facts = _facts(read, t, fid, (CFO, *CAPEX, PRETAX[0], *DA, EPS, SHARES),
                           "cash flow and earnings")
            a = annual(facts)
            if not any(n in a for n in DA) or PRETAX[0] not in a:
                a = annual(facts + _facts(read, t, fid, (*DA_PARTS, PRETAX[1]),
                                          "alternative tags"))
            rows = valuation_rows(t, a)
            if not rows:
                notes.append(f"{t}: the filing carries no usable figures in USD")
            data += rows
        except SyncError as e:
            notes.append(f"{t}: {e}")
    return {"valuation_inputs": _envelope("fundamentals", data, source="sec")}, notes


def robinhood_fundamentals(c, read, only=None):
    market = B.get("robinhood")["market"]
    held = [t for t, _e, a in SY._holdings(c, market)
            if a == "equity" and (not only or t in only)]
    got, notes, shares, funds = {}, [], {}, set()
    for part in _chunks(held, 15):
        for r in read.call("get_equity_fundamentals", {"symbols": part},
                           "prices and multiples")["data"].get("results") or []:
            t, y = r["symbol"], _f(r.get("dividend_yield"))
            shares[t] = _f(r.get("shares_outstanding"))
            got[t] = {"dividend_yield": y / 100 if y is not None else None}
            if (S.sector_of(t).endswith("_etf")
                    or "mutual funds" in (r.get("industry") or "").lower()):
                funds.add(t)
                continue
            got[t].update(pe=_f(r.get("pe_ratio")), pb=_f(r.get("pb_ratio")),
                          market_cap=_f(r.get("market_cap")),
                          high_52=_f(r.get("high_52_weeks")), low_52=_f(r.get("low_52_weeks")))
    notes += [f"{t}: no figures returned" for t in held if t not in got]
    firms = [t for t in held if t in got and t not in funds]
    for part in _chunks(firms, 10):
        for r in read.call("get_financials", {"symbols": part, "period": "quarterly", "limit": 8},
                           "quarterly results")["data"].get("results") or []:
            if r:
                got[r["symbol"]].update(trailing(r.get("financials") or []))
    for t in firms:
        try:
            fid = _filing(read, t)
            a = annual(_facts(read, t, fid, FLOW, "income and cash flow")
                       + _facts(read, t, fid, BALANCE, "balance sheet"))
            got[t].update(filing_ratios(a, shares.get(t)))
        except SyncError as e:
            notes.append(f"{t}: {e}")
    data = [{"ticker": t, "metric": m, "value": v}
            for t, ms in got.items() for m, v in ms.items() if v is not None]
    return {"fundamentals": _envelope("fundamentals", data)}, notes


# ---------------------------------------------------------------- no model needed
# Yahoo is public and needs no sign-in, so these two run as plain scripts. Putting a
# model in front of one would make it slower and no better.
_INFO_WORKER = r'''
import json, sys
import yfinance as yf
MAP = json.loads(sys.argv[1])
rows, problems = [], {}
for arg in sys.argv[2:]:
    t, sym = arg.split("=", 1)
    try:
        i = yf.Ticker(sym).get_info() or {}
    except Exception as e:
        problems[t] = ("%s: %s" % (type(e).__name__, e))[:140]
        continue
    n = 0
    for k, (metric, scale) in MAP.items():
        v = i.get(k)
        if isinstance(v, (int, float)) and v == v and abs(v) != float("inf"):
            rows.append({"ticker": t, "metric": metric, "value": v * scale}); n += 1
    if not n:
        problems[t] = "Yahoo returned nothing for " + sym
    elif i.get("longName"):
        rows.append({"ticker": t, "metric": "name", "text_value": i["longName"]})
print(json.dumps({"rows": rows, "problems": problems}))
'''
# Yahoo reports these two as percentages; everything else here is already a fraction.
INFO_MAP = {"trailingPE": ("pe", 1), "priceToBook": ("pb", 1), "marketCap": ("market_cap", 1),
            "fiftyTwoWeekHigh": ("high_52", 1), "fiftyTwoWeekLow": ("low_52", 1),
            "profitMargins": ("net_margin", 1), "grossMargins": ("gross_margin", 1),
            "operatingMargins": ("operating_margin", 1),
            "revenueGrowth": ("revenue_growth", 1), "returnOnEquity": ("roe", 1),
            "totalRevenue": ("revenue", 1), "dividendYield": ("dividend_yield", 0.01),
            "debtToEquity": ("debt_to_equity", 0.01)}


def _yahoo_python():
    vp = Y.venv_python()
    if not vp:
        raise SyncError("This job reads Yahoo through yfinance, which is not installed. "
                        "Run: python3 -m venv tools/.venv && "
                        "tools/.venv/bin/pip install yfinance")
    return vp


def yahoo_fundamentals(c, market, progress, only=None):
    vp, rows, notes = _yahoo_python(), [], []
    pairs = [(t, MK.yahoo_symbol(t, market, e)) for t, e, a in SY._holdings(c, market)
             if a == "equity" and (not only or t in only)]
    for part in _chunks(pairs, 10):
        progress("Yahoo: " + ", ".join(t for t, _ in part))
        try:
            p = subprocess.run([vp, "-c", _INFO_WORKER, json.dumps(INFO_MAP)]
                               + [f"{t}={y}" for t, y in part],
                               capture_output=True, text=True, timeout=180)
            got = json.loads(p.stdout.strip().splitlines()[-1])
        except (subprocess.TimeoutExpired, ValueError, IndexError):
            notes += [f"{t}: Yahoo did not answer" for t, _ in part]
            continue
        rows += got["rows"]
        notes += [f"{t}: {w}" for t, w in got["problems"].items()]
    return {"fundamentals_" + market: _envelope("fundamentals", rows, source="yahoo")}, notes


def yahoo_valuations(c, market, progress, only=None):
    vp = _yahoo_python()
    pairs = [p for p in Y.holdings(c, market) if not only or p[0] in only]
    rows, bad = Y.fetch(pairs, vp=vp, currency=MK.get(market)["currency"],
                        log=lambda m: progress("Yahoo:" + m.split(":", 1)[-1]))
    return {"valuation_inputs_" + market: _envelope("fundamentals", rows, source=Y.SOURCE)}, \
        [f"{t}: {w}" for t, w in bad.items()]


# Which integration does which job, and what Claude Code calls its server. Markets with
# no entry for a job fall through to Yahoo, which covers any of them.
RECIPES = {
    "robinhood": {"server": "robinhood", "daily": robinhood_daily,
                  "fundamentals": robinhood_fundamentals, "valuations": robinhood_valuations},
    "zerodha": {"server": "kite", "daily": zerodha_daily},
}
YAHOO = {"fundamentals": yahoo_fundamentals, "valuations": yahoo_valuations}


def recipe(kind, market):
    """(function, MCP server or None). None means no model and no sign-in are involved."""
    br = MK.broker_of(market)
    r = RECIPES.get(br) or {}
    if kind in r:
        return r[kind], settings()["servers"].get(br) or r["server"]
    return YAHOO.get(kind), None


# ---------------------------------------------------------------- running one
_lock = threading.Lock()
_job = None


def execute(kind, market, progress=lambda m: None, only=None, dry=False):
    """Fetch everything, then write and ingest. Returns a summary dict."""
    fn, server = recipe(kind, market)
    if not fn:
        raise SyncError(f"There is no local {kind} job for this market's broker yet.")
    c = D.connect()
    read, state = None, "failed"
    try:
        if server:
            read = Reader(server, progress)
            envs, notes = fn(c, read, only)
        else:
            envs, notes = fn(c, market, progress, only)
        counts = {k: len(e["data"]) for k, e in envs.items()}
        if not sum(counts.values()):
            raise SyncError("Nothing came back, so nothing was changed. "
                            + "; ".join(notes[:3]))
        out = {"fetched": counts, "notes": notes, "rows": 0, "files": []}
        if dry:
            out["envelopes"] = envs
        else:
            progress("saving")
            os.makedirs(SY.INBOX, exist_ok=True)
            for name, env in envs.items():
                # Named ahead and moved into place, so an ingest started from another tab
                # cannot pick up half a file.
                path = os.path.join(SY.INBOX, f"local_{name}.json")
                with open(path + ".part", "w") as fh:
                    json.dump(env, fh)
                os.replace(path + ".part", path)
            out["rows"], out["files"] = I.run_inbox(c)
            # run_inbox logs a bad file and carries on; here that is a failed run.
            stuck = [n for n in envs if os.path.exists(os.path.join(SY.INBOX, f"local_{n}.json"))]
            if stuck:
                raise SyncError("These could not be saved and are still in sync/inbox: "
                                + ", ".join(stuck))
        state = "dry run" if dry else "finished"
        return out
    finally:
        if read:
            D.log_tokens(c, f"sync_{kind}_{market}", "ollama", read.model, read.tokens_in,
                         read.tokens_out, 0.0, 0, f"{read.calls} read(s), {state}")
        elif not dry:
            D.log_tokens(c, f"sync_{kind}_{market}", "local", note=f"no model needed, {state}")
        c.close()


def start(kind, market):
    """Begin a background run. One at a time: they share a model and an inbox."""
    global _job
    if kind not in KINDS:
        return {"ok": False, "error": f"unknown job: {kind}"}
    if recipe(kind, market)[1]:
        a = available()
        if not a["ready"]:
            return {"ok": False, "error": a["reason"]}
    with _lock:
        if _job and _job["state"] == "running":
            return {"ok": False, "error": "A sync is already running."}
        job = _job = {"kind": kind, "market": market, "state": "running", "step": "starting",
                      "done": 0, "t0": time.time(), "result": None, "error": None}

    def progress(msg):
        job["step"] = msg
        job["done"] += 1

    def work():
        try:
            job["result"] = execute(kind, market, progress)
            job["state"] = "finished"
        except Exception as e:
            if not isinstance(e, (SyncError, CFG.ConfigError)):
                import traceback; traceback.print_exc()
            job["error"], job["state"] = str(e) or type(e).__name__, "failed"
        finally:
            job["seconds"] = round(time.time() - job["t0"])
    threading.Thread(target=work, daemon=True).start()
    return {"ok": True}


def status(kind, market):
    """What the Sync tab needs: can it run, does this job use a model, what is it doing."""
    fn, server = recipe(kind, market)
    job = dict(_job) if _job else None
    if job:
        job["seconds"] = job.get("seconds") or round(time.time() - job.pop("t0"))
    a = available() if server else {"ready": bool(fn), "reason": None, "model": None}
    if server and a["ready"] and not mcp_server(server):
        a.update(ready=False, reason=f'Claude Code has no MCP server called "{server}".')
    return {"available": a, "supported": bool(fn), "uses_model": bool(server), "job": job}


def main(argv):
    dry = "--dry-run" in argv
    words = [w for w in argv if not w.startswith("-")]
    if not words:
        a = available()
        print(f"ready — {a['model']}" if a["ready"] else a["reason"])
        return 0 if a["ready"] else 1
    kind = words[0]
    market = words[1].lower() if len(words) > 1 else MK.DEFAULT
    if kind not in KINDS or market not in {m["key"] for m in MK.all_markets()}:
        print(__doc__)
        return 2
    try:
        out = execute(kind, market, lambda m: print("  " + m, flush=True),
                      {w.upper() for w in words[2:]}, dry)
    except (SyncError, CFG.ConfigError) as e:
        print(f"stopped: {e}")
        return 1
    print("fetched:", ", ".join(f"{k} {n}" for k, n in out["fetched"].items()))
    for n in out["notes"]:
        print("  note:", n)
    print("dry run: nothing written" if dry
          else f"ingested {out['rows']} row(s): {'; '.join(out['files'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
