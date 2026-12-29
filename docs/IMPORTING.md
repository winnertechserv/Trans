# Importing your data

Trans is broker-neutral. It ships integrations for a few brokers because somebody had to
be first, but **the main road in is a CSV**, and a broker nobody has written an
integration for is a first-class case rather than an unsupported one.

Three routes, in the order most people will use them:

| Route | Needs | What you get |
|---|---|---|
| **CSV import** | a transaction export from your broker — any broker | Cost basis, realised profit, dividends, XIRR |
| **JSON envelope** | anything that can write a file | The same, plus current holdings and prices |
| **Broker integration** | an MCP connection for that specific broker | The same, fetched automatically, no files |

Everything lands in the same two tables — `transactions` and `positions` — so once
imported there is no difference in how it is analysed, and no difference on screen.

Integrations that ship today:

| Broker | Market | Route | What it gives | What it cannot give |
|---|---|---|---|---|
| **Robinhood** | US | MCP (live) | Full order history, positions, fundamentals | Cash dividends taken as cash |
| **Zerodha (Kite)** | India | MCP (live) + file | Holdings, mutual funds, today's trades — plus full history from a tradebook export | Dividends; order history older than today |
| **Paytm Money** | India | file only | Mutual fund transactions, full history | Current NAV; anything about stocks |

---

## Any broker: import a CSV

Download your transaction history from your broker and run:

```bash
python3 app/import_csv.py ~/Downloads/trades.csv --broker fidelity
```

The broker name is yours to pick. It does not have to be one this app has heard of, and
nothing needs registering first.

Columns are matched against the spellings exports actually use (`Trade Date`, `Run Date`,
`Symbol`, `Instrument`, `Action`, `Side`, `Qty`, `Avg Price`, and so on), and **the match
is always printed before anything is written**:

```
  columns: date <- Run Date, ticker <- Symbol, type <- Action, quantity <- Quantity, price <- Price
  dates: mdy · decimal mark: '.'
```

Check that line. If a column was matched wrongly, state it instead:

```bash
python3 app/import_csv.py trades.csv --broker ibkr \
    --map date=TradeDate --map ticker=Symbol --map type=Action --map quantity=Qty
```

`--dry-run` parses and reports without writing anything, which is worth doing first.

### What it refuses to guess

Two things in a CSV are ambiguous in a way that produces plausible, wrong numbers rather
than an error, so both are decided from the whole file and refused when the file does not
settle them:

- **`01/02/2024`** is 1 February or 2 January depending on the broker. If any date in the
  file has a day above 12 that settles it for every row. If none does, the import stops
  and asks for `--date-format dmy` (or `mdy`) rather than silently moving trades between
  months.
- **`45,50`** is forty-five and a half in much of Europe and would become 4550 if the
  comma were simply stripped — a hundredfold error in a price. The decimal mark is worked
  out per file, and a file that uses both conventions is refused outright.

Rows that cannot be read are reported with their line number and skipped; the rest still
import.

### What a CSV cannot give you

Trades give cost basis, realised profit, dividends and XIRR. They say nothing about what
you hold **now** or what it is worth, so unrealised gain and current value need a
positions snapshot — see the next section. Without one the dashboard shows the history
honestly and leaves the valuation blank rather than inventing a mark.

---

## Any source: write a JSON envelope

If you can produce JSON, you do not need the CSV importer. Drop a file in `sync/inbox/`
and run `python3 app/ingest.py inbox`.

```json
{"kind": "transactions", "broker": "fidelity", "currency": "USD",
 "data": [
   {"date": "2024-01-15", "ticker": "ACME", "type": "buy",  "quantity": 10, "price": 150.25},
   {"date": "2024-03-22", "ticker": "ACME", "type": "sell", "quantity": 4,  "price": 180.00, "fees": 0.65},
   {"date": "2024-06-01", "ticker": "ACME", "type": "dividend", "amount": 12.40}
 ]}
```

```json
{"kind": "positions", "broker": "fidelity",
 "data": [{"ticker": "ACME", "quantity": 6, "price": 190.00}]}
```

`type` is `buy`, `sell` or `dividend`. `amount` is optional and derived from quantity,
price and fees when absent; money leaving the account is negative. `id` is optional and
becomes the dedupe key — without one, a key is derived from the row's own contents, so
re-importing an overlapping export adds only what is new.

A **positions** envelope replaces that broker's entire snapshot, which is why it must name
its broker: one that could not would wipe another broker's holdings. Send it whenever your
holdings change; the dashboard marks everything at the last snapshot it has and says how
old that is.

Other kinds: `quotes` (`{ticker, price, prev_close}`) and `fundamentals`
(`{ticker, asof, metric, value}` with a `source` on the envelope).

---

## Telling Trans about your broker

Optional, and only cosmetic plus market placement. In `config.json`:

```json
"brokers": {
  "fidelity": {"label": "Fidelity", "market": "us", "history": "file"}
}
```

- `market` — which market tab its holdings appear under (`us` or `in` as shipped). Without
  this the data imports fine but sits in no market.
- `history` — `live` if a sync fetches its trades, `file` if they arrive as an export,
  `none` if there are none. It decides whether the dashboard ever suggests running a sync
  for it.
- `label` — how it is named on screen.

Run `python3 app/brokers.py` to see the registry as it stands.

---

## The inbox

Every file import works the same way: **drop the file in `sync/inbox/` and run**

```bash
python3 app/ingest.py inbox
```

Ingest picks files up by name, loads them, and moves them to `sync/archive/`. Both folders
are gitignored, because the files carry account codes and, in Paytm's case, your PAN and
address.

**Re-importing is always safe.** Every importer deduplicates, so overlapping exports, the
same file twice, or a full re-export after a gap all add only what is genuinely new. When
something looks wrong, re-running the import is the correct fix — never edit the database
by hand.

---

## Robinhood (US) — live, no files

Connect the MCP once, then say `sync` in Claude Code. There is nothing to download.

```
claude mcp add --transport http robinhood https://agent.robinhood.com/mcp/trading
```

Restart Claude Code afterwards and run `/mcp` to authenticate. The tool list is fetched
when the session starts, so a session opened before the handshake will not see the tools
however many times you retry.

**Dividends are reconstructed from DRIP orders.** There is no dividend endpoint, so a
reinvestment is recorded as a dividend inflow plus the reinvestment buy. Dividends you
took as cash are invisible — not missing from the sync, but never visible to it.

---

## Zerodha (India)

### Live: holdings and mutual funds

```
claude mcp add --transport http kite https://mcp.kite.trade/mcp
```

Then `sync`. This fetches demat holdings, **mutual fund holdings**, today's trades and any
intraday positions. Mutual funds sit outside the demat and are returned by a separate call
(`get_mf_holdings`), so a sync that skips it loses them entirely.

Kite serves **one day** of order history. Everything before today has to come from a file.

### File: equity tradebook

Console → Reports → Tradebook → download as CSV, one file per financial year.

```
sync/inbox/tradebook-XXXXXX-EQ.csv
sync/inbox/tradebook-XXXXXX-EQ (1).csv     ← as many years as you have
```

This is the **EQ segment only**. Bonds and Sovereign Gold Bonds bought in the primary
market never appear in it, and neither do shares received from a demerger. Those fall back
to the broker's average cost and honestly report no XIRR — correct, not a gap to fill.

### File: mutual fund tradebook

Console → Reports → Tradebook → **Mutual funds** → CSV. Same shape as the equity export,
with `segment` set to `MF` and the ISIN in its own column.

```
sync/inbox/tradebook-XXXXXX-MF.csv
```

Import these even though the MCP already reports your fund holdings: the API gives units
and average cost, the tradebook gives dated cash flows, and only the second produces an
XIRR or shows funds you have fully exited.

---

## Paytm Money (India) — mutual funds, files only

Paytm has no API we can use. The route is the per-financial-year transaction statement.

1. Paytm Money → Reports → Transactions → pick a financial year → download.
2. Repeat for every year you have.
3. Drop them all in `sync/inbox/`.
4. Export the PDF password to the environment and import:

```bash
export PAYTM_PDF_PASSWORD='<your PDF password>'
python3 app/ingest.py inbox
```

The statements are AES-256 encrypted and usually open with your PAN. The password is read
from the environment and never written to `config.json`, for the same reason the Anthropic
key is not: a secret in a JSON file gets copied, backed up and pasted into chats.

**Prerequisite:** `pdftotext`, from poppler. It is a system tool, not a pip package, which
is how Trans stays installable with nothing but Python.

```bash
brew install poppler          # macOS
sudo apt install poppler-utils  # Debian/Ubuntu
```

If it is missing, the import says so and skips the file rather than failing silently. You
can also convert the statements yourself and drop the `.txt` files in instead.

**Every statement is checked against its own totals.** Each carries a Fresh Purchase and a
Withdrawal figure, and a file whose parsed rows do not reconcile is skipped whole rather
than imported partially — a missing purchase silently inflates realised profit, which is
worse than a missing year you can see.

**What Paytm cannot give you:** there is no current NAV anywhere in the statement, so fund
positions are marked at the NAV of their most recent transaction, with the date shown. For
anything on a monthly SIP that is days old. For a fund left alone for years, the staleness
is visible rather than hidden.

---

## Indian data: five things that are genuinely different

These are not quirks of Trans. They are properties of Indian brokerage data that any
honest tool has to deal with, and each one produced a wrong number before it was handled.

### 1. Symbols need normalising on both sides

Holdings carry the NSE series code and the tradebook does not — `SOMECO-BE` against
`SOMECO` — so the two never met and a holding with plenty of trades showed no history.
Everything now goes through `markets.canonical_symbol()`.

### 2. Renamed companies keep the old symbol on old trades

When OLDCO becomes NEWCO, the buys sit under `OLDCO` and the sells under `NEWCO`: one
position split in two, each half with an incomplete cost basis. No renames ship with the
code, because a list of them would be a list of someone's holdings. Add yours to
`config.json`:

```json
"ticker_aliases": { "OLDCO": "NEWCO" }
```

then run `python3 app/ingest.py remap`. Re-importing the CSV will not do it — the dedupe
key is the raw symbol precisely so re-imports stay no-ops, which means a rename added
later never reaches rows already stored.

**How to spot one:** a holding showing sales with zero invested, or an orphan symbol whose
leftover share count exactly equals what another symbol sold without ever buying. Check
the name and the dates too. Matching on quantity alone will happily pair unrelated
companies that happen to be a few shares apart.

### 3. Splits leave pre-split quantities in the order history

Order history keeps the share counts as they were, while sales are post-split, so derived
quantities drift and some tickers appear to sell more than they ever bought. This does
**not** affect XIRR, which is cash-flow driven and takes the terminal value from the
broker's current share count. It does mean derived share counts are marked unreliable —
`Held` shows `~` and the elapsed span instead of true holding days.

### 3a. Splits can be worked out, where the evidence allows

A skipped holding is a holding missing from booked profit, so it is worth recovering the
ones that can be recovered.

```bash
python3 app/splits.py            # propose ratios, write nothing
python3 app/splits.py --write    # record the unambiguous ones in config.json
```

A split leaves fingerprints, and the tool solves for the only ratio that fits all of
them: after adjusting, FIFO never runs short; the final share count equals what the
broker reports; and the remaining shares' average cost matches the broker's own average.
That last check is what makes it trustworthy — the broker's average is computed
independently of anything here, so a wrong ratio has to agree with a number it never saw.

Ambiguous cases are listed and left alone. So are holdings that no single ratio explains,
which usually means two corporate actions or a merger with an odd conversion. Nothing is
written without `--write`, and even then only where exactly one ratio fits, because a
wrong ratio silently rewrites realised profit and — unlike a missing figure — does not
announce itself.

Confirmed splits live in `config.json` and can be edited or removed by hand:

```json
"splits": { "SOMECO": [{"date": "2025-01-15", "ratio": 2}] }
```

Removing an entry puts the holding back to being skipped, which is the safe state.

### 4. Demerged shares arrive with no cost

A demerger should split the parent's cost basis between parent and children. Zerodha
instead gives the children their own average and leaves the parent's untouched, counting
the same money twice. Trans puts the whole cost on the parent and treats the children as
free, so their entire value counts as gain. They carry a **no cost** chip saying so.

```json
"demergers": { "CHILD": "PARENT" }
```

Do **not** extend this to SGBs, bonds or merger remnants. Those were bought with real
money that simply is not in the equity tradebook.

### 5. Fund NAVs go stale, and nothing refreshes them by itself

Prices are not live. `positions.price` is whatever the broker reported at the last sync,
and there is no scheduled job. Zerodha reports a NAV for funds you still hold there;
**Paytm reports none at all**, so those are marked at the NAV of their most recent
transaction and drift a little further out of date every week.

```bash
python3 app/navs.py            # fetch AMFI's daily NAV file and mark every fund
python3 app/navs.py --dry-run  # show what would change, write nothing
```

AMFI publishes every Indian scheme's NAV as one public text file — no key, no account,
nothing personal sent. Funds carrying an ISIN match on it. Paytm funds have none, so the
scheme name must reduce to exactly one Direct/Growth scheme after filler words are
dropped; anything ambiguous is skipped and reported rather than guessed at, because a NAV
attached to the wrong fund is worse than a stale one — a stale price is visibly stale and
a wrong one is not. Resolved ISINs are stored so the match is made once and can be
audited.

The header shows how old the marks are alongside the transaction date, and warns past a
week. The two ages are unrelated: a trade this morning tells you nothing about whether
prices were refreshed.

**Equities are not covered.** AMFI is funds only; stock prices still come from the broker
at sync time.

### 6. Dividends are invisible on the India side

Indian equities pay cash into your bank account. There is no reinvestment order to infer
from, the way DRIP works on the US side, and Kite exposes no dividend endpoint. India
therefore shows **₹0 dividends** — they were never visible to the sync rather than lost by
it. Zerodha Console can export a dividend statement; there is no importer for it yet.

---

## Checking an import worked

```bash
python3 app/ingest.py inbox     # prints rows added per file
./run.sh                        # then read the header
```

The overview banners any mutual fund holding more units than its imported order history
accounts for, which is what a missing financial year looks like. Beyond that, the numbers
that should reconcile are:

- **Realized + Unrealized + Dividends = Net gain/loss**, exactly.
- **Total invested − Total sold ≈ money you actually put in**, with the difference being
  profit you re-deployed rather than withdrew.

If a fund is short units, export the missing year and drop it in. Re-importing everything
is safe.

---

## Adding a broker

`app/ingest.py` holds one function per source and a `HANDLERS` map from envelope kind to
handler. A new file-based broker needs a parser and a handler; a new market needs an entry
in `markets.MARKETS`, where `brokers` is a list because a country is not one broker —
India is Zerodha and Paytm together.

Reads span every broker in a market (`markets.brokers_of()`); sync prompts target one
(`markets.broker_of()`), since each broker is fetched its own way.
