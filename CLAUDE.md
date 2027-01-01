# Trans — working notes for Claude Code

*Not documentation — this file is loaded automatically by Claude Code when it is opened in
this folder, and it is what makes the trigger words below actually work. It has to stay at
the repo root. Human-facing docs are in [docs/](docs/).*

**Trans** — transparency for your portfolio: a local dashboard over brokerage data. `./run.sh` → http://127.0.0.1:8787

Config lives in **`config.json`**, which is gitignored: account number, Drive folder,
and `ticker_sectors` (the holdings list). Read it via `app/config.py`. Never hardcode an
account number or a real holdings list in the repo — this code is shared.

## Trigger words

**"accounts"** — call `get_accounts` and show the account numbers (mask all but the
last 4 when displaying). Offer to write the default one into `config.json` under
`broker.account_number` and `broker.crypto_account_number`. This is usually the first
thing a new user needs.

**"import a csv" / "my broker isn't supported"** — `python3 app/import_csv.py <file>
--broker <name>`. Works for any broker, registered or not; the broker name is the
user's to pick. Always `--dry-run` first and read back the column mapping it prints —
it is a guess. It refuses rather than guesses on two things (day/month vs month/day
dates, and comma-vs-period decimals) and both refusals name the flag that settles it.
Anything that can write JSON can skip the importer entirely: see `docs/IMPORTING.md`.

**"classify tickers"** — run `python3 app/classify_cli.py` to list unmapped holdings and
the valid sector keys, decide the right sector for each (P/B leads for banks, P/FFO for
REITs, distribution yield for MLPs, P/NAV for BDCs, and so on), and write them into
`config.json` under `ticker_sectors`. Never put a real holdings list in a committed file.

**"sync" / "update the data"** — follow `sync/prompts/daily.txt` verbatim. It is
regenerated on every Sync-tab load and already carries the correct delta cursor
(`created_at_gte`). It ends by running `python3 app/ingest.py inbox`. Report rows added
per kind and the new data-through date. Do not ask for confirmation first.

**"sync with ollama" / "local sync"** — `python3 app/local_sync.py daily us` (or `in`;
`fundamentals` and `valuations` too), the same thing as the Sync tab's button. The local
model only triggers reads; Python builds the envelopes. Never widen its tool allowlist or
relax the argument guard: broker servers put order placement behind the same tools.

**"sync fundamentals" / "refresh metrics"** — same, with `sync/prompts/fundamentals.txt`.

**"bootstrap"** — a full-history build for an empty database. Follow
`sync/prompts/bootstrap.txt`. Paginate to exhaustion; the cursor is base64 of
`p=<ISO timestamp>` so you may forge cursors at date boundaries and fetch in parallel,
but you MUST merge the page ranges afterwards and verify coverage is contiguous before
reporting success. Gaps are silent data loss.

**"analyse <TICKER>" / "research <TICKER>"** — optional TradingAgents integration.
Check `python3 app/analysis.py` first; if it is not ready, show the reason and stop.
On the **anthropic** backend the run costs money: show the estimate and get explicit
confirmation before starting, then POST /api/analysis/run with `consented: true`.
On **ollama** it is free — just start it. Runs take minutes; poll
GET /api/analysis/status rather than blocking. Report the decision line and where the
report lives. Always present the result as **third-party generated research, not a
recommendation**, and never restate it as your own investment advice.

**"refresh navs" / "update nav"** — `python3 app/navs.py`. Fetches AMFI's daily NAV file
(public, no key, nothing personal sent) and marks every mutual fund position. Zerodha
funds match on ISIN; Paytm funds carry none, so the scheme name must reduce to exactly one
Direct/Growth scheme or it is skipped and reported. Report which funds moved and by how
much. `--dry-run` writes nothing.

**"infer splits" / "fix splits"** — `python3 app/splits.py` proposes ratios for holdings
whose sales exceed their purchases, validated against the broker's own share count and
average cost. Show what it found, including the ambiguous and unexplained ones, and get
confirmation before running `--write`. A wrong ratio silently rewrites realised profit.

**"refresh valuations" / "intrinsic value"** — the two markets take different routes,
and which one you are on decides it.
*US*: follow `sync/prompts/us_valuations.txt`, regenerated on every Sync-tab load. It
pulls three fiscal years of operating cash flow, capex, pre-tax income, depreciation,
diluted EPS and diluted shares from the latest 10-K/20-F and ends by running
`python3 app/ingest.py inbox`. Filers tag the same line differently — capex is
`PaymentsToAcquirePropertyPlantAndEquipment` for some and
`PaymentsToAcquireProductiveAssets` for others, D&A has four common spellings — so try
the synonyms before reporting a concept missing, and take only rows with empty `axises`.
*India*: no prompt needed. Run `python3 app/yahoo_valuations.py`, which reads the same
six lines from Yahoo via yfinance in the TradingAgents venv and ingests them itself
(`--dry-run` to look first, ticker arguments to narrow). Do not hand-transcribe a cash
flow statement a script can read.
*US holdings the SEC route cannot reach*: `python3 app/yahoo_valuations.py us --gaps`.
It fetches only holdings with no figures at all, so a figure read off a filing is never
replaced by a vendor's, and stamps what it writes as Yahoo-sourced. Reach for it only
after the SEC prompt has been tried and reported what it could not find.
Either way, `python3 app/valuation.py [us|in]` then prints every holding valued four
ways. Report the figures as mechanical estimates from the user's own assumptions, never
as a view on what anything is worth.

**"neff screen" / "low P/E screen" / "total return ratio"** —
`python3 app/neff.py [us|in]`, and the Neff screen tab. It runs John Neff's six steps
over whatever is on file. The benchmark it needs has no default and is not in the repo:
it is set per cohort on the tab (saved in the database) or under `neff.benchmarks` in
`config.json`. **Pull** reads a P/E and a dividend yield from a proxy ETF — the
database first, then Yahoo through `yahoo_valuations.quote_metrics` — and a growth rate
from nowhere, because no public source publishes one for an index. The tab is also the
one place in this app that takes figures from the user: a typed price, EPS, dividend or
pair of forward EPS estimates overrides the data for that stock and is remembered.
Report the result as a filter it passed or failed, never as a view on the stock.

**"lynch screen" / "PEG"** — `python3 app/lynch.py [us|in]`, and the Lynch screen tab.
Three tests: EPS growth, PEG, debt to equity. Lynch published no list of three, so never
call them "Lynch's three rules"; they are the ones he leaned on that figures can answer.

**"fill missing figures" / "fetch debt"** — `python3 app/figures.py [us|in]` (`--dry-run`
lists the gaps). Reads Yahoo and writes only what is not on file.

**"refresh figures" / "earnings dates"** — `python3 app/figures.py [us|in] --refresh`, or
the button on the Research tab. Writes today's P/E, margins and debt from Yahoo beside the
old ones, plus the next results date. Report which companies did not answer.

**"backup"** — `python3 app/backup.py snapshot manual` (or POST /api/backup). Only the
database file is copied; code lives in git, not Drive. Snapshots go to
`<drive root>/trans`, auto-detected on macOS and Linux. Report the filename and
transaction count, and say it is *queued* to Drive, not uploaded — Drive syncs
asynchronously and the app cannot see whether the upload finished.
`python3 app/backup.py auto` applies the staleness rule instead (backs up only if the
newest snapshot is older than `backup.max_age_days`, default 7).

**"demo mode"** — the button at the top of every page (`app/demo.py`), nothing to run. To
install the sample as the database of an empty clone instead: `./run.sh --demo`.

**"restore"** — `python3 app/restore_cli.py`, or POST /api/restore from the web app.
Always list options and confirm before overwriting; never auto-pick a snapshot.
After restoring, the sync cursor rewinds automatically to the restored data's last
transaction date and the prompts are regenerated — so the natural follow-up is to tell
the user to say `sync`, which will fetch exactly the gap.

`sync/prompts/*.txt` are generated and gitignored, so a fresh clone has none. `./run.sh`
regenerates them on every start; if you need them sooner, run `python3 app/sync.py`.

## Rules

- **This repo is cloned and used by people whose brokers are not the ones it ships
  integrations for.** Nothing may hardcode a particular broker, market or holding in
  code or, worse, in text shown on screen. A dashboard banner once read "Zerodha needs
  a tradebook CSV from Console" — true for one user, noise for everyone else. Broker
  facts belong in `app/brokers.py`, which `config.json` extends, so adding a broker is
  data rather than a code change. Explanatory copy describes *what the data does or
  does not contain*, never which company it came from. The test: what would a fresh
  clone with a different broker see?
- Ingest is idempotent (deduped on broker `order_id`) — overlapping fetches are safe.
  Never dedupe by hand; re-running is always the correct fix.
- Never call the Anthropic API for a sync, a backup, or a restore. All of it is free at
  point of use. Log runs to `token_ledger` with `source='claude_code'`.
- **Demo mode must never reach real data.** A request marked `X-Trans-Demo` runs inside
  `demo.session()`, where `db.connect()` and `config.load()` give the sample. Code that
  opens `db.DB_PATH`, reads `config.json`, holds state in memory or writes to disk by any
  other route needs its own answer in `demo.answer()`. A new POST stays off in the demo
  until it is added to `demo.WRITES`. `tests/test_demo_mode.py` walks every endpoint.
- **Every request passes `guard.refuse()` first.** Loopback does not keep out other websites
  open in the same browser. Never add a route, CORS header or proxy that goes round it.
- **The public demo (`app/public.py`, `TRANS_PUBLIC_DEMO=1`) is the only thing that may listen
  beyond loopback.** It is demo mode with no way out and no saving. A new POST is refused
  there until it is added to `public.COMPUTES`, and only one that stores nothing and fetches
  nothing belongs in it. Never let it start beside a real database.
- **What goes online is that demo saved as files** (`tools/site/build.py`), so a new
  `get('/api/...')` in the page needs a line there, and anything that posts needs to say it is
  off when `SAVED` is set. Deploying is `docs/DEPLOYING.md`; never run a release by hand.
- **No owned ticker, folio, trade id or amount goes into git**, commit messages, branch
  names and PR text included. Invented names only (`SOMECO`, `PHONECO`), round numbers
  only. Renames and demergers belong in `config.json`, because a list of them is a list
  of holdings. The gate refuses a single mention; do not widen `NOT_A_HOLDING` to get past it.
- Before any commit, run `python3 scripts/check_clean.py`. It refuses if personal data
  (database, raw broker JSON, exported CSVs, account numbers) would be committed.
- Nothing outside `tools/` may import a third-party package; `scripts/check_stdlib.py`
  parses every file and fails the build on one. A dependency belongs in `tools/`, reached
  as a subprocess — `app/yahoo_valuations.py` holds its worker's source as a string and
  runs it in the TradingAgents venv, which is why that string says `import yfinance`
  while the module itself imports only the stdlib. Do not "fix" such a string to please a
  text search; the gate reads imports, not text.
- If the broker MCP tools are not in the tool list, the session predates the OAuth
  handshake. Tell the user to restart Claude Code. Do not curl the endpoint — it returns
  `authentication required` for any unauthenticated call and proves nothing.

## Data notes that are easy to get wrong

- **Dividends are reconstructed from DRIP orders** (`placed_agent='drip'`), recorded as a
  dividend inflow *plus* the reinvestment buy. There is no dividend endpoint on the MCP.
  This captures reinvested dividends only; cash dividends taken as cash are invisible.
- **Stock splits and ADR ratio changes**: order history holds pre-split quantities, so
  derived share counts will not match the broker's current position for any ticker that
  split. This does **not** affect XIRR — it is cash-flow driven and terminal value uses
  the broker's current share count. Do not "correct" historical quantities; reconcile
  and explain the difference instead.
- **Period alignment**: when deriving a margin, the numerator and denominator must cover
  the same period. Filing-year operating income over TTM revenue is wrong. Pull revenue
  from the same filing.
- **Zerodha symbols need normalising on both sides.** Holdings carry the NSE series code
  (`SOMECO-BE`) and the tradebook does not (`SOMECO`); renamed companies keep the old
  symbol on old trades (`OLDCO` -> `NEWCO`). Everything goes through
  `markets.canonical_symbol()`. If a holding shows no XIRR, suspect a rename first and
  check whether an old symbol's net quantity completes it — add confirmed renames to
  `ticker_aliases` in `config.json`, never to code: a list of renames is a list of holdings.
- **Tradebook re-uploads are safe.** Dedupe is `INSERT OR IGNORE` on
  `zt:<trade_id>:<date>:<raw symbol>` — the *raw* symbol from the CSV, never the
  normalised one, so re-uploading the same or overlapping exports adds nothing even if
  `ticker_aliases` changed in between. The flip side: a rename added later does
  not reach rows already stored, because the whole row is skipped. Run
  `python3 app/ingest.py remap` for that — re-uploading will not do it.
- **Paytm Money is statements only.** No API, no MCP. Per-financial-year PDFs go in
  `sync/inbox`; `app/paytm.py` parses the text (`pdftotext -layout`, poppler — a system
  tool, not a pip dependency) and the password comes from `PAYTM_PDF_PASSWORD`, never
  config. Each statement is checked against its own Fresh Purchase and Withdrawal totals
  and skipped whole if it does not add up. No ISIN and no trade id: holdings key on folio
  plus a hash of the scheme name, because one folio can hold several schemes and one
  scheme is spelled several ways across years. Paytm reports no holdings or live NAV, so
  positions are derived from the transactions and marked at the last transacted NAV, with
  `asof` showing how stale that is.
- **Demerged shares carry no cost basis** (`demergers` in config.json,
  child to parent). A demerger should apportion the parent's basis between
  parent and children; Zerodha instead gives the children their own average and leaves
  the parent's untouched, counting the same money twice. Treating the children as
  free puts the whole cost on the parent. Do NOT extend this to SGBs, bonds or merger
  remnants: those were bought with real money that simply is not in the equity tradebook.
- **Freshness is three questions, not one.** `analytics.health()` reports
  `fetch_days_stale` (when holdings and prices were last pulled — the only one a sync
  can change), `days_stale` (how long since the newest trade, which is portfolio
  activity, not data staleness) and `history_needs_file` (brokers whose trade history
  no sync can backfill). The "run a sync" banner fires on the first only. A market
  nobody has traded in for three weeks is in a normal state, and telling its owner to
  sync sends them somewhere that cannot help: Kite serves the current day's orders
  only, and Paytm has no API, so for those two the history moves when a file lands in
  `sync/inbox` and not before. `markets.HISTORY_SOURCE` holds which broker is which.
- **The generic way in is `kind: "transactions"`**, which is shaped like the table
  rather than like one provider's API response, and must carry `broker` on the
  envelope. `kind: "positions"` must too — it deletes that broker's whole snapshot
  first, so one that cannot say whose it is wipes someone else's holdings. Every other
  handler in `ingest.py` is provider-shaped and exists only because an integration
  needed it; new sources should use the generic kinds.
- **Currency comes from the broker's market via the registry**, never from the broker's
  name. `ingest.currency_of()` is the one place that decides it.
- **India spans two brokers.** `markets.brokers_of()` returns them; reads use
  `broker IN (...)`. `broker_of()` is still the primary, for sync prompts.
- **Zerodha mutual funds need `get_mf_holdings`.** They sit outside the demat, so
  `get_holdings()` does not return them and the tradebook does not contain them — they
  were invisible until that call was added. Keyed on the ISIN Kite reports as
  `tradingsymbol`, with the fund name stored as a `name` metric. Holdings only, so no
  XIRR. Kite has no MF order history endpoint.
- **The Zerodha tradebook is the EQ segment only.** Bonds and SGBs bought in the primary
  market, and shares received from a demerger, have no purchase row and never will. They
  fall back to the broker's average cost for a basis and honestly report no XIRR. This is
  correct, not a gap to fill.
- Only rows with empty `axises` in SEC facts are consolidated totals; the rest are
  segment breakdowns.
- `pricing.json` starts unverified — do not present its dollar figures as authoritative.
- **Intrinsic value is four numbers, not one.** Buffett published a *definition* (owner
  earnings, 1986 letter), never a formula, and `app/valuation.py` computes the four
  calculations people build on it — owner-earnings DCF, Gordon growth, Graham's
  `EPS x (8.5 + 2g)` (Graham's, not Buffett's, however often it is posted as his), and
  ten-cap. They disagree by multiples on the same company; never quote one as "the"
  intrinsic value. **Maintenance capex is the one term in the definition nobody
  reports**, so total capex stands in — conservative for a company spending to grow,
  roughly right for a steady one, and it is why a company mid-buildout looks thin.
  The dials live in `config.json` under `valuation`; the figures are only as good as
  they are, so present them as the user's own assumptions made arithmetic.
- **Neff's screen is six steps and three outcomes per rule.** `app/neff.py` computes
  P/E, relative P/E, yield, growth, the total return ratio `(growth% + yield%) / P/E`
  and that ratio against the market's. A rule is pass, fail, or *could not be judged* —
  the third is not a soft fail, and collapsing it would mark every company with no
  dividend figure as a Neff reject on a rule nobody ran. Only `rel_pe` and `trr` are
  `core`: a clean sweep means both of those ran and passed, not merely that nothing
  failed. **Step 4 is a forecast.** Neff's rule is about expected growth; where the user
  has typed no estimate the screen falls back to a trailing EPS CAGR, caps it at
  `growth_cap` and says on the row that it is looking backwards. A rate the user typed
  is never capped.
- **An index has no P/E; the ETF that tracks it does.** Yahoo returns `^GSPC`, `^NSEI`
  and `^NSEBANK` a price and nothing else, so a benchmark is read off a proxy fund
  (one tracking the S&P 500 or the Nifty 50, say, or a sector fund). Yahoo is also inconsistent about whether
  `yield` and `dividendYield` are fractions or percentages for the same fund, so
  anything above 0.5 is treated as a percentage.
- **Benchmark readiness is three gates, not one.** `ready` (a P/E) runs the relative
  P/E test, `yield_ready` runs the yield test, `trr_ready` needs all three and runs
  step 6. Gating all of them on the full set made a benchmark pulled from an ETF —
  real P/E, real yield, no growth — useless for two rules it could answer.
- **`scope` picks what a stock is measured against**, `market` (Neff's own, the
  default) or `sector`. Neff compared to the whole market *on purpose*: he bought
  out-of-favour industries, and a sector-relative screen prices that away. Sector scope
  is there because a single multiple marks every bank a buy and no software company
  ever. Cohorts are stored under `ticker = '@SECTOR'` in `screen_inputs`; `unknown` is
  not a peer group, and a sector with no benchmark falls back to the market with
  `benchmark_fallback` set so the row can say so.
- **A missing dividend yield is read as zero only for a company the quote source
  otherwise covers.** That source omits the field for a non-payer rather than writing a
  zero, so `market_cap` or `pe` present with no `dividend_yield` is an answer; nothing
  on file at all is not, and the yield stays unknown.
- **`screen_inputs` holds what the user typed**, keyed `(screen, market, ticker, field)`
  with `ticker = ''` for the market's own row. It is in `db.ADDED_TABLES`, so it is
  created on connect for a database that predates it.
- **The Research checklist has no score, and must not grow one.** `app/checklist.py`
  returns buying checks and selling checks, each with its own state. `unjudged` (a figure
  is missing) and `unset` (the user set no limit) are not fails, and no default is
  invented for a size limit or a fall that matters. The TradingAgents report is shown
  below the checks and is never an input to them.
- **A thesis, its price levels and the decision log belong to the user** (`app/thesis.py`;
  levels in `screen_inputs` under `'thesis'`, the log in `decisions`). Never fill in,
  suggest or reword one. Both survive selling or unfollowing. A level set before a
  recorded split is not judged, and a backdated decision gets that day's close but no
  checklist snapshot, because today's checks are not what was known then.
- **Cheapest days of the month are measured against the 15 days either side**
  (`app/invest.py`), never against the calendar month: in anything that rises, early days
  look cheap only for being early. `clear` means it beat a 28-way chance test and held in
  both halves of the history. Never drop the "could be chance" label or present a best
  day as a prediction. The growth rate on that tab is the user's assumption; never
  replace it with a ticker's own past growth.
- **Fitting a plan to fewer trading days never moves it unasked** (`invest.fit`). The limit
  shows a proposal; only the button saves it, as a `mask` beside the row's own `times` and
  `day`, so "No limit" restores what the user chose. Newer prices alone never reopen it.
- **A results date is usually Yahoo's guess.** `next_earnings_est` says so and the screen
  must too. Many smaller companies have none; that is not the same as none due.
- **The watchlist is shared** (`app/watch.py`, screen `'watch'` in `screen_inputs`) by
  Research, Neff and Lynch. Figures and prices are keyed on the bare symbol, so a symbol
  used in one market is refused in the other; otherwise one company's prices would
  overwrite another's.
- **`figures.py` fills gaps by default, and refreshes ratios only when asked.** Filling
  never replaces a holding's figure, which may come from a filing. Refreshing adds a new
  dated row, never touches yearly statements, and replaces debt like for like: a
  long-term-debt figure is followed by one read from the quarterly balance sheet
  (`yahoo_lt`), never by Yahoo's all-borrowing ratio, which would read as a jump in debt. Yahoo's debt to equity counts all borrowing while the SEC route's is
  long-term debt only, so the two are not interchangeable; `debt_source` says which.
- **`maintenance_capex` is the dial that matters.** Buffett subtracts only the capex
  needed to hold position, and no filing splits it out, so the basis is a choice:
  `total` (all capex, the default and the conservative read), `depreciation`
  (depreciation stands in, so capex above it counts as growth investment) or `lesser`
  (the smaller of the two). It moves figures by multiples, not percentages — on `total`
  a large company mid-buildout can land 85% under its price, and on `depreciation` the
  same filings can land 5% under it. Always say which basis produced a figure, and never change the
  basis to make a number look better.
- **Valuation inputs carry their source, and the two sources are not equal.**
  `fundamentals.source` is `sec` (read off the filing as the company tagged it) or
  `yahoo` (`app/yahoo_valuations.py`, yfinance's normalised statements — a step further
  from source, and for an Indian name the consolidated-vs-standalone choice is Yahoo's).
  Every Indian figure is `yahoo`; US figures are `sec` except the handful the SEC index
  cannot serve. The Intrinsic value tab badges the Yahoo ones and leaves filings
  unbadged. A row stored before provenance was recorded reads `unrecorded` — never let a
  missing label default to `sec`. Say which source produced a figure when quoting one.
  yfinance is not a dependency of this repo; it lives in the TradingAgents venv and the
  fetch shells out to it, so a clone without that venv gets a message, not an ImportError.
- **The SEC index is missing more than you would expect.** A company that reorganised
  under a new CIK has no recent 10-K under the old one (it happens to large asset managers too), a foreign private
  issuer's 20-F may simply not be indexed (some large foreign companies), and some indexed filings arrive with
  an empty XBRL facts catalog. Check `get_sec_filing_index` unfiltered and
  `get_sec_filing_facts_catalog` before concluding a concept is untagged — an empty
  catalog is a different problem from a missing concept, and only the second is worth
  trying synonyms for.
- **A company that reports in one currency and trades in another is refused, not
  converted.** One company reported in TWD while its ADR traded in USD at five ordinary shares
  each; dividing TWD owner earnings by ordinary shares and comparing to a USD ADR price
  put its DCF at twenty times the price. Yahoo publishes neither a year-end rate nor the
  ADR ratio, so `yahoo_valuations.py` compares `financialCurrency` to the market's
  currency and skips with a reason. Do not "fix" this with a spot rate.
- **Schema changes are additive and go in `db.ADDED_COLUMNS`.** `CREATE TABLE IF NOT
  EXISTS` does nothing to a table that already exists, so a new column in `SCHEMA`
  reaches a fresh clone and nobody else. `db.migrate()` runs on every connect and adds
  what is missing. Columns only — never a drop or a rewrite.
