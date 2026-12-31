"""SQLite schema + connection. Local file DB, no server process."""
import contextvars, sqlite3, os, threading, datetime as dt
import public as PUB

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "portfolio.db")

# Another database for the request being answered. Set only by demo.session().
OVERRIDE = contextvars.ContextVar("db_path", default=None)

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
  id INTEGER PRIMARY KEY,
  order_id   TEXT UNIQUE,          -- broker order id; dedupe key for delta sync
  date       TEXT NOT NULL,        -- YYYY-MM-DD (fill date)
  ticker     TEXT NOT NULL,
  type       TEXT NOT NULL,        -- buy | sell | dividend
  quantity   REAL,
  price      REAL,
  amount     REAL,                 -- dividends: cash amount
  fees       REAL DEFAULT 0,
  asset      TEXT DEFAULT 'equity',-- equity | crypto | bond | sgb
  agent      TEXT,                 -- user | recurring | drip
  account    TEXT,
  broker     TEXT DEFAULT 'robinhood',
  currency   TEXT DEFAULT 'USD'
);
CREATE INDEX IF NOT EXISTS ix_tx_ticker ON transactions(ticker);
CREATE INDEX IF NOT EXISTS ix_tx_date   ON transactions(date);
CREATE INDEX IF NOT EXISTS ix_tx_type   ON transactions(type);
CREATE INDEX IF NOT EXISTS ix_tx_broker ON transactions(broker);

-- Keyed on (broker, ticker): the same symbol can exist on two brokers, and markets are
-- never blended, so each broker's rows stand alone.
CREATE TABLE IF NOT EXISTS positions (
  ticker   TEXT NOT NULL,
  quantity REAL NOT NULL,
  price    REAL NOT NULL,          -- current mark, in the position's own currency
  asset    TEXT DEFAULT 'equity',
  asof     TEXT NOT NULL,
  broker   TEXT NOT NULL DEFAULT 'robinhood',
  currency TEXT NOT NULL DEFAULT 'USD',
  exchange TEXT,
  avg_cost REAL,                   -- broker-reported average cost, when available
  PRIMARY KEY (broker, ticker)
);

-- long/EAV format: sector-specific metric sets vary per ticker, so no fixed columns
CREATE TABLE IF NOT EXISTS fundamentals (
  ticker TEXT NOT NULL,
  asof   TEXT NOT NULL,
  metric TEXT NOT NULL,
  value  REAL,
  text_value TEXT,
  source TEXT,                     -- where the figure came from: 'sec', 'yahoo', ...
  PRIMARY KEY (ticker, asof, metric)
);

CREATE TABLE IF NOT EXISTS quotes (
  ticker TEXT NOT NULL, date TEXT NOT NULL,
  price REAL, prev_close REAL,
  PRIMARY KEY (ticker, date)
);

CREATE TABLE IF NOT EXISTS ai_notes (
  id INTEGER PRIMARY KEY,
  ticker TEXT NOT NULL, created_at TEXT NOT NULL,
  kind TEXT,                       -- 'ta:<section>' for TradingAgents reports
  content TEXT,
  source TEXT,                     -- tradingagents/<backend>/<model> | claude_code
  ledger_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_ai_notes ON ai_notes(ticker, created_at);

-- every operation that consumes tokens, whichever path it took
CREATE TABLE IF NOT EXISTS token_ledger (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  operation TEXT NOT NULL,
  source TEXT NOT NULL,            -- claude_code (free at point of use) | claude_api (billed)
  model TEXT,
  input_tokens INTEGER DEFAULT 0,
  output_tokens INTEGER DEFAULT 0,
  cost_usd REAL DEFAULT 0,
  consented INTEGER DEFAULT 0,
  note TEXT
);

CREATE TABLE IF NOT EXISTS sync_runs (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL, kind TEXT, status TEXT,
  rows_added INTEGER DEFAULT 0, detail TEXT
);

CREATE TABLE IF NOT EXISTS backups (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL, file TEXT, bytes INTEGER, sha256 TEXT,
  n_transactions INTEGER, kind TEXT, status TEXT, detail TEXT
);

-- Figures a user typed into a screen themselves, keyed by which screen asked for
-- them. Two things live here and they are deliberately the same shape: an override on
-- a holding the app already knows about, and a stock that is not in the portfolio at
-- all. `ticker` is '' for a row that belongs to the whole market rather than to one
-- company, which is how a screen stores its benchmark.
-- Daily closes for the stock page's chart, from Yahoo (stocks, ETFs, crypto) or mfapi.in
-- (Indian mutual fund NAVs). A cache: app/history.py replaces a ticker's whole series
-- when it refetches, at most once a day, and nothing else reads or writes it.
CREATE TABLE IF NOT EXISTS price_history (
  ticker TEXT NOT NULL,
  date   TEXT NOT NULL,
  close  REAL NOT NULL,
  PRIMARY KEY (ticker, date)
);

-- What a fund is, for the Plan tab: its legal type, category, expense ratio and the
-- largest holdings Yahoo publishes for it (top ten, as JSON [[symbol, name, weight]]).
-- A cache written by app/plan.py at most once a week per ticker. `legal_type` is NULL
-- for a ticker Yahoo has no fund data for, which is how a stock is told from an ETF.
CREATE TABLE IF NOT EXISTS fund_profile (
  ticker        TEXT PRIMARY KEY,
  symbol        TEXT,
  legal_type    TEXT,
  category      TEXT,
  family        TEXT,
  expense_ratio REAL,
  holdings      TEXT,
  problem       TEXT,
  fetched       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS screen_inputs (
  screen     TEXT NOT NULL,       -- 'neff'
  market     TEXT NOT NULL,
  ticker     TEXT NOT NULL,       -- '' = a market-level row, e.g. the benchmark
  field      TEXT NOT NULL,
  value      REAL,
  text_value TEXT,
  updated_at TEXT,
  PRIMARY KEY (screen, market, ticker, field)
);

-- The Research tab's decision log: what was decided about a stock, when, at what price
-- and why. `checks` is the checklist as it stood that day, as JSON.
CREATE TABLE IF NOT EXISTS decisions (
  id         INTEGER PRIMARY KEY,
  market     TEXT NOT NULL,
  ticker     TEXT NOT NULL,
  date       TEXT NOT NULL,
  action     TEXT NOT NULL,
  reason     TEXT NOT NULL,
  price      REAL,
  checks     TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

# Columns added to tables that already exist in someone's database. CREATE TABLE IF NOT
# EXISTS silently does nothing to a table that is already there, so a new column in
# SCHEMA above reaches a fresh clone and nobody else. Each entry is (table, column,
# declaration) and is applied only when the table exists and the column does not.
ADDED_COLUMNS = [
    ("fundamentals", "source", "TEXT"),
]

# Tables added after the first release. CREATE TABLE IF NOT EXISTS in SCHEMA reaches a
# fresh clone through init(), but connect() does not run the schema — so a table added
# later would be missing for every code path that connects without initialising. Listing
# it here creates it on connect, which is safe: creating an absent table cannot lose
# data, and nothing outside this list is ever touched.
ADDED_TABLES = ("screen_inputs", "price_history", "fund_profile", "decisions")

# The valuation inputs as they were named when `source` was added. Deliberately a frozen
# copy rather than an import of valuation.INPUT_METRICS: this statement runs once, over
# rows written before provenance was recorded, and a later change to that list must not
# retroactively relabel figures nobody checked.
_SOURCE_BACKFILL = """
UPDATE fundamentals SET source = CASE
    WHEN ticker IN (SELECT ticker FROM positions WHERE currency = 'INR') THEN 'yahoo'
    ELSE 'sec' END
 WHERE source IS NULL AND metric IN (
   'operating_cash_flow', 'capex', 'pretax_income',
   'depreciation_amortisation', 'eps_diluted', 'shares_diluted')
"""


def migrate(c):
    """Additive schema changes for a database that predates them.

    Columns only, never a drop or a rewrite: the database holds years of broker history
    that exists nowhere else, and a migration that can lose it is not worth the tidiness.
    Safe to call on every connect — it reads PRAGMA table_info and usually does nothing.
    """
    have = {r["name"] for r in c.execute("SELECT name FROM sqlite_master"
                                         " WHERE type='table'")}
    changed = []
    for table, col, decl in ADDED_COLUMNS:
        if table not in have:
            continue                      # fresh database: SCHEMA already has the column
        cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        if col in cols:
            continue
        c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        changed.append(f"{table}.{col}")
        # Rows written before the column existed still have a knowable origin, and
        # leaving them blank would read on screen as "source unknown" for the entire
        # portfolio. Before this column there was exactly one route per market: SEC
        # filing facts for US holdings, Yahoo statements for Indian ones.
        if (table, col) == ("fundamentals", "source") and "positions" in have:
            c.execute(_SOURCE_BACKFILL)
    for t in ADDED_TABLES:
        if t in have:
            continue
        stmt = _create_statement(t)
        if stmt:
            c.execute(stmt)
            changed.append(t)
    if changed:
        c.commit()
    return changed


def _create_statement(table):
    """The CREATE for one table, lifted out of SCHEMA so there is only ever one copy.

    A second hand-written copy of a table definition drifts from the first, and the
    drift shows up as a column that exists on new databases and not on old ones.
    """
    want = f"CREATE TABLE IF NOT EXISTS {table}"
    for block in SCHEMA.split(";"):
        # Comments sit above the statement they explain, so the block starts with them.
        body = "\n".join(ln for ln in block.splitlines()
                         if not ln.lstrip().startswith("--")).strip()
        if body.startswith(want) and body[len(want):len(want) + 2].strip() in ("", "("):
            return body
    return None


# One connection is set up at a time. Changing a database to WAL needs it to itself, and
# SQLite answers a second connection arriving in that moment with "database is locked" at
# once, without waiting. A page asks for several things together, so the first page opened
# on a new or restored database could fail. Connections run side by side once set up.
_opening = threading.Lock()


def connect():
    c = sqlite3.connect(OVERRIDE.get() or DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        with _opening:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            migrate(c)
    except BaseException:
        c.close()
        raise
    if PUB.on(): c.execute("PRAGMA query_only=ON")   # refused by SQLite, whoever asks
    return c

def init():
    # connect() has already migrated anything that was there; executescript then creates
    # whatever was not, with the current columns. New database or old, the shape matches.
    c = connect(); c.executescript(SCHEMA); c.commit(); return c

def set_meta(c, k, v):
    c.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))

def get_meta(c, k, default=None):
    r = c.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
    return r["value"] if r else default

def log_tokens(c, operation, source, model=None, input_tokens=0, output_tokens=0,
               cost_usd=0.0, consented=0, note=None):
    cur = c.execute(
        "INSERT INTO token_ledger(ts,operation,source,model,input_tokens,output_tokens,cost_usd,consented,note)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (dt.datetime.now().isoformat(timespec="seconds"), operation, source, model,
         input_tokens, output_tokens, cost_usd, consented, note))
    c.commit(); return cur.lastrowid

if __name__ == "__main__":
    init(); print("initialised", DB_PATH)
