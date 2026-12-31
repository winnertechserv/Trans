# Trans — application internals

Zero dependencies — stdlib `http.server` + `sqlite3`. Start with `./run.sh`
then open http://127.0.0.1:8787 (bound to loopback only; `public.py` is the one exception).

## Why sync works the way it does

The Robinhood MCP server is reachable **only from inside a Claude Code session** —
the OAuth token lives in Claude Code's MCP client. A browser tab cannot call it.
So every broker fetch originates in Claude Code and lands in `sync/inbox/`:

    Claude Code --(MCP)--> sync/inbox/*.json --(ingest)--> portfolio.db --> web UI

The app generates the exact prompt; you copy one line, or just say "sync" in an
open session. No data is ever copied by hand.

Envelope format:

    {"kind":"orders_equity|orders_crypto|positions|quotes|fundamentals",
     "fetched_at":"<ISO>","data":[ ... ]}

Ingest is **idempotent** — deduped on broker `order_id`, so overlapping fetches
are safe. Re-running a full bootstrap adds 0 rows.

## Layout

| file | role |
|---|---|
| `db.py`        | schema (transactions, positions, fundamentals, quotes, token_ledger, sync_runs) |
| `ingest.py`    | envelope -> SQLite, idempotent. `bootstrap` \| `inbox` |
| `analytics.py` | XIRR, allocation, dividends, buy programme, concentration |
| `sectors.py`   | ticker -> sector -> which metrics actually matter |
| `sync.py`      | delta cursor + prompt generation |
| `costs.py`     | token/cost ledger, pre-flight estimates |
| `backup.py`    | VACUUM INTO snapshot, manifest, prune, restore |
| `analysis.py`  | optional TradingAgents bridge (subprocess; never imports it) |
| `config.py`    | config.json loader; no hardcoded account numbers |
| `restore_cli.py` | interactive restore, never auto-picks |
| `server.py`    | JSON API + static UI |
| `guard.py`     | turns away requests from other websites |
| `demo.py`      | demo mode: one request at a time over the sample |
| `public.py`    | the public demo: always the sample, read-only, reachable from outside |

## Sector-aware metrics

`sectors.py` is the opinionated part. P/E is omitted for REITs and MLPs (depreciation
and D&A distort earnings), P/B leads for banks, P/NAV leads for BDCs, and ETFs get
fund-level figures only. Editing `SECTOR_METRICS` changes what the UI shows.

## Cost policy

- `ollama` — a Sync-tab job run by a local model. Tokens logged, `cost_usd = 0`.
- `claude_code` — work done in the session you already pay for. Tokens logged for
  visibility, `cost_usd = 0` (no incremental charge).
- `claude_api`  — direct API call. Requires consent **before** running; logged with
  a dollar cost.

`pricing.json` starts with `"verified": false` and placeholder rates. The UI shows a
warning banner until you confirm rates at anthropic.com/pricing and set it true.

## Daily use

0. With Ollama running: **Sync & cost** -> **Run with Ollama**, and that is all of it.
   Otherwise:
1. Open the app -> **Sync & cost** -> copy the daily prompt into Claude Code.
2. Claude Code writes to `sync/inbox/` and runs `python3 app/ingest.py inbox`.
3. Refresh. (Or press **Ingest inbox now** if files are already waiting.)

Weekly-ish, run the **Fundamentals** prompt to refresh company metrics.

## Endpoints

| Method | Path | Does |
|---|---|---|
| GET | `/api/overview` `/api/results` `/api/allocation` `/api/dividends` `/api/daily-buys` `/api/buy-program` `/api/contributions` `/api/fundamentals/<t>` `/api/health` `/api/costs` `/api/sectors` | read models |
| GET | `/api/backups` | backup status + list (manifest, mtime fallback) |
| GET | `/api/sync/prompt?kind=daily\|fundamentals\|bootstrap` | generated prompt + delta cursor |
| POST | `/api/sync/ingest` | ingest `sync/inbox/*.json` |
| POST | `/api/backup` | snapshot -> Drive folder, prune, log |
| POST | `/api/restore` | restore `{file}` (refuses while serving) |
| POST | `/api/costs/estimate` `/api/costs/log` | pre-flight estimate; ledger entry |
| GET | `/api/analysis` `/api/analysis/<t>` `/api/analysis/status` | availability, stored report, job state |
| POST | `/api/analysis/estimate` `/api/analysis/run` | cost range; start a background run (paid runs need consent) |

See `BACKUP.md` for why backups use `VACUUM INTO` rather than `cp`.

## Syncing with a local model

`app/local_sync.py` runs the Sync tab's jobs without a Claude Code window. It needs
[Ollama](https://ollama.com) with a model that can call tools (`ollama pull qwen3:8b`), and
Claude Code installed and signed in to your broker, because that is where the sign-in lives.
`python3 app/local_sync.py` says whether it is ready and, if not, why.

The model triggers reads and does nothing else. Each read is a separate process that can see
one tool, and a hook rejects any arguments but the expected ones, so a tool that can also
place an order cannot be used to. Figures go from the broker's reply to the inbox in Python.
Nothing is written until everything has been fetched.

Jobs that read Yahoo need neither a model nor a sign-in, and run as plain scripts.

Everything is optional in `config.json`:

    "local_sync": {
      "model": "qwen3:8b",              default: the installed tool-calling model with most context
      "ollama_url": "http://localhost:11434",
      "claude_bin": "/path/to/claude",  default: found on PATH or in the desktop app
      "servers": {"zerodha": "kite"}    if you named a broker's MCP server differently
    }
