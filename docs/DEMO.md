# The demo portfolio

There are three ways to see it: **demo mode**, a button that works beside your own data;
installing it as your database when you have no data yet; and the **public demo**, for
putting it on the internet.

## Demo mode

Press **Demo mode** at the top of any page to show Trans to someone. Every screen changes to
the sample portfolio below. **Show my real data** brings yours back.

- **It turns on by itself after 30 minutes** without a mouse, key or touch in Trans. For the
  last 2 minutes a countdown shows beside the button, and any movement stops it.
- **It stays on until someone presses the button**, in every tab of that browser, through
  reloads and restarts.
- **Your data is not opened.** The server answers from a separate copy of the sample, with
  the example config, so your figures, tickers and account number are not in the page at all.
- **You can edit things** in the demo, such as targets or a thesis. Edits stay in the copy,
  which is made fresh each day.
- Syncing, backups, restores and paid research are off while it is on.

It is a privacy screen, not a lock: anyone at your computer can press the button. Lock the
computer itself if that matters.

## Installing it as your database

A small, entirely invented portfolio you can install in one command, so the app has
something to show before you connect a broker.

```bash
./run.sh --demo          # install it
./run.sh                 # then open http://127.0.0.1:8787
./run.sh --clear-demo    # remove it and start empty
```

Or directly:

```bash
python3 app/samples.py load     # install
python3 app/samples.py status   # is the demo installed, or your own data?
python3 app/samples.py clear    # remove, leaving an empty database
```

## The public demo

```bash
./run.sh --public        # then open http://127.0.0.1:8787
```

This is the form meant for other people to see. It is always the sample, there is no button to
leave it, and nothing a visitor types is saved, because everyone shares one copy. Working
things out still works, such as splitting an amount on the Plan tab. It listens on every
network interface, so it refuses to start in a folder that holds a `portfolio.db` or a
`config.json`: run it from a separate clone. The copy that goes online is
[saved from it as plain files](#the-demo-as-plain-files), with no server behind it.

| Setting | Meaning |
|---|---|
| `TRANS_PUBLIC_DEMO=1` | turns it on; `--public` sets this for you |
| `PORT` | the port to listen on, 8787 if not set |
| `TRANS_VERSION` | the commit being served, reported by `/api/version` |

## What is in it

159 transactions and 21 positions across both markets, one followed stock in each, and one
sample research report.

| Market | Holdings |
|---|---|
| **US** | PHONECO, CLOUDCO, CHIPCO, BIGFUND, SHOPCO, BANKCO and GOLDCO up; OLDCHIP and RENTCO held at a loss; DEMOCOIN and TESTCOIN; PILLCO sold at a loss |
| **India** | CEMENTCO, CODECO, LENDCO, TEACO, FOODNEW and GRIDCO up; PAINTCO at a loss; two mutual funds at two brokers; HOTELCO from a demerger; GOLDETF sold at a loss |

Every company and ticker is invented, and so is every figure, company results included. The
tickers say what each one is (`BANKCO`, `CHIPCO`, `GOLDCO`), and none is a real security.

The figures are round on purpose: the US side is worth exactly $1,000,000 and the India side
exactly ₹5,00,00,000, in lots like 500 shares at $200. Anyone looking at your screen can tell
it is a sample, and because everyone gets the same one, it says nothing about what you own.

Every tab has something to show:

| Tab | In the demo |
|---|---|
| **Daily buys**, **Dividends** | a weekly BIGFUND purchase, and dividends over three years |
| **Plan** | targets for most holdings |
| **Regular investing** | monthly plans in both markets, one with a clear cheapest day (invented); set a limit to share trading days |
| **Research** | limits, theses with price levels, one review that is due, decisions, results dates |
| **Intrinsic value**, **Neff**, **Lynch** | four years of invented company figures and a benchmark |
| **Followed, not owned** | SODACO and TRUSTCO |

Price history is invented too, so the demo never asks Yahoo for prices.

**The Research tab carries a sample report on `GRIDCO`** — eight sections, written by
hand for a company that does not exist. It exercises the same renderer a real run does
(verdict strip, tables, numbered points, the plain-English rewrite), so you can see the
shape of the output without spending anything to generate one.

It is fabricated on purpose. Shipping a real model's rating on a real company would put a
dated opinion about an actual security into every clone of this repo, and it would go
stale the week after it was written.

## It is deliberately not tidy

A demo where every number behaves would teach the wrong lesson. This one carries the
cases that make the app's numbers worth reading in the first place:

| What you will see | Why it is there |
|---|---|
| **CHIPCO marked `re-entered`** | sold out completely, bought back later. XIRR is set mostly by the first episode, which is why Simple sits next to it |
| **FOODOLD with buys, FOODNEW with sells** | a renamed company. The two halves do not meet, so FOODNEW shows sales against zero cost — see below |
| **OLDCHIP with no P/E** | it is losing money, so most screening rules cannot be judged |
| **HOTELCO marked `no cost`** | shares from a demerger. Nothing was paid for them here, so their whole value counts as gain |
| **A fund with no XIRR** | holdings but no order history, exactly like a Zerodha mutual fund before its tradebook is imported |
| **`XIRR 1Y` populated** | installing the demo moves every date forward to today, so it never goes stale |

### Fixing the rename, as an exercise

`FOODNEW` shows a sale with nothing invested, because its purchases sit under `FOODOLD`.
That is the single most common problem with Indian brokerage data, and the fix is two
steps. In `config.json`:

```json
"ticker_aliases": { "FOODOLD": "FOODNEW" }
```

then

```bash
python3 app/ingest.py remap
```

Reload and `FOODNEW` has a cost basis and an XIRR. Re-importing a file would **not** have
fixed it — the dedupe key is the raw symbol, so re-imports stay no-ops and a rename added
later never reaches rows already stored. [docs/IMPORTING.md](IMPORTING.md) explains why.

## Switching between the demo and your own data

`load` refuses to overwrite a database that holds real data, and tells you to take a
backup first. `clear` refuses to delete anything that is not the demo — the demo is
stamped in the database itself, not guessed from its contents, so pointing `clear` at your
own portfolio does nothing.

If you do load the demo over real data with `--force`, the previous database is kept as
`portfolio.db.pre-demo`.

## Rebuilding it

`samples/demo.db` is generated, not hand-made:

```bash
python3 samples/build_demo.py
```

The script is short and readable, which is the point — a checked-in binary nobody can
audit is a poor thing to ship in a repo about transparency. Rebuild after a schema change.

## The CSV samples

`samples/*.csv` are for the standalone library, not the app — they show the input schema
`portfolio.py` accepts:

```bash
python3 cli.py -t samples/all.csv -p samples/positions.csv
```

See the Library section of the [README](../README.md).

## The demo as plain files

`python3 tools/site/build.py` runs the public demo, saves every answer the page can ask for
and writes the result to `site/`, for a host that runs no code. Add `--serve 8896` to look at
it on your own computer. The figures stay as they were on the day it was built, which the page
says, and anything that needs the app, such as splitting an amount on Plan, is turned off.

A new `get('/api/...')` in the page needs a line in that script. `tests/test_saved_demo.py`
fails until it has one. [Deploying the public demo](DEPLOYING.md) is how the files get online.
