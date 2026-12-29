# Trans — research analysis (optional)

Trans can run **[TradingAgents](https://github.com/TauricResearch/TradingAgents)** over a
holding and store the report: five analysts (fundamentals, market, news, sentiment,
social), a bull/bear research debate, a trader, and a risk panel.

This is **entirely optional**. Trans works exactly the same without it, and installs
nothing on your behalf.

> **What this is not.** TradingAgents ends with a BUY/SELL/HOLD line. Trans displays it
> as third-party model output, attributed to the model that produced it. It is generated
> research, not a recommendation, and Trans does not check its conclusions. Treat it as
> one more opinion to read, not a signal to act on.

## Why it is not bundled

**22 pip dependencies** — langchain, langgraph, pandas, yfinance, backtrader, redis,
typer, rich. Trans is standard-library only, and that is deliberate: `./run.sh` works on
any machine with `python3` and nothing else. Vendoring TradingAgents would end that
property permanently, for a feature most users will never switch on.

TradingAgents is **Apache 2.0** licensed, so bundling it would have been legally fine
(with attribution and a NOTICE file). The dependency argument is the real reason, and it
is sufficient on its own.

So the integration is a **subprocess boundary**: `app/analysis.py` runs
`tools/ta_runner.py` (our code) using *their* virtualenv's Python, and reads back a tree
of markdown files. Trans never imports TradingAgents.

## Install

```bash
git clone --branch v0.7.1 https://github.com/TauricResearch/TradingAgents ~/src/TradingAgents
cd ~/src/TradingAgents
python3 -m venv .venv && .venv/bin/pip install .
```

**Keep the `v0.7.1`.** It is the last Python release and needs Python 3.11 or newer.
Version 1.0 is a TypeScript rewrite with no Python package in it, so Trans cannot call it.

Then pick a backend.

## Backends

|  | Local (Ollama) | Anthropic API |
|---|---|---|
| Cost | free | real money per run |
| Privacy | nothing leaves your machine | ticker and fetched market/news data go to the API |
| Quality | materially weaker at multi-step reasoning | substantially better |
| Speed | tens of minutes to over an hour | faster |
| Consent | not needed | **required before every run** |

### Local — Ollama

```bash
ollama serve &
ollama pull qwen3:14b
```

Ollama's own context window is too short for these prompts, and it drops what does not
fit without saying so. Give the model a longer one and put the new name in `config.json`:

```bash
printf 'FROM qwen3:14b\nPARAMETER num_ctx 40960\n' > Modelfile
ollama create qwen3-14b-40k -f Modelfile
```

With about 24 GB of memory or less, `qwen3:8b` built the same way is the safer choice.

Be realistic: a 14B model is a long way below frontier models at this kind of layered
reasoning, and a full debate can take over an hour per ticker. Start with `max_debate_rounds: 1`
and treat the output as a rough second opinion.

### Anthropic API

```bash
export ANTHROPIC_API_KEY=...      # then restart ./run.sh
```

The **Model** dropdown in the Research tab picks the model per run without touching your
config. The default is **Haiku 4.5** — cheapest, and the sensible choice while you are
still finding out whether the output is useful to you.

The dropdown sets the **reasoning model** only. TradingAgents runs most of its calls on
the cheaper `quick_think_llm`, which stays on Haiku. Only
a few calls use the reasoning model.

| Reasoning model | Estimated per run (1 debate round) |
|---|---|
| Haiku 4.5 *(default)* | $0.24–$1.29 |
| Sonnet 5 | $0.29–$1.60 |
| Opus 5 | $0.63–$3.42 |

These allow for how many calls a run makes and how much text each one carries. Expect the
middle of the range rather than the bottom.

Opus's high end exceeds the default `max_cost_usd: 2.00` ceiling and may be refused;
raise the cap if you want it. Only models with a rate in `pricing.json` are offered —
nothing is shown with a guessed price.

**The key is never stored in `config.json`.** It is read from the environment and passed
to the subprocess. `config.json` is gitignored, but keys in config files get copied into
backups, pasted into chats, and shared by accident — an environment variable does not.

Before every paid run Trans shows the estimated cost and requires explicit confirmation.
After the run it logs the **actual** token usage and cost to the ledger you can see in the
Sync & cost tab.

## Configure

In `config.json`:

```json
"tradingagents": {
  "enabled": true,
  "repo_path": "~/src/TradingAgents",
  "venv_python": "~/src/TradingAgents/.venv/bin/python",
  "backend": "ollama",
  "max_debate_rounds": 1,
  "max_risk_rounds": 1,
  "results_dir": "analysis",
  "ollama":    { "backend_url": "http://localhost:11434/v1",
                 "deep_think_llm": "qwen3:14b", "quick_think_llm": "qwen3:8b" },
  "anthropic": { "deep_think_llm": "claude-sonnet-5",
                 "quick_think_llm": "claude-haiku-4-5-20251001",
                 "require_consent": true, "max_cost_usd": 2.00 }
}
```

`max_cost_usd` is a hard ceiling — a run whose estimate exceeds it is refused, not
started. `max_debate_rounds` is the main cost and time multiplier.

## Use it

Open the **Research** tab, scroll to **AI report on a company**, pick a holding and press
**Run research**. The checklist above it needs none of this setup. On a paid backend you
get a confirmation dialog with the estimated range first.

Or in Claude Code: `analyse CHIPCO`.

Runs happen in the background — the dashboard stays usable, and the tab refreshes itself
while a run is in flight.

Reports land in `analysis/<TICKER>/<DATE>/` as markdown and are stored in the `ai_notes`
table. Both the directory and any vendored clone are gitignored, so generated research is
never committed.

## Per-agent cost logging

The ledger records **one row per agent**, not one total, so you can see which analyst
spent what:

```
analysis:CLOUDCO/market_analyst          1,240 in    380 out   $0.0031
analysis:CLOUDCO/fundamentals_analyst    2,910 in    720 out   $0.0065
analysis:CLOUDCO/bull_researcher         ...
```

Rows sum to the run total; there is no separate summary row, which would double-count.

Attribution comes from the LangGraph node name, captured when each model call starts and
settled when it ends. If a provider reports no usage, the run is logged as
"no per-agent usage reported" rather than showing an invented number.

## Live progress

While a run is in flight the Research tab refreshes every 5 seconds and shows the
**whole pipeline up front** — all twelve agents, grouped by stage, each marked waiting,
running, done or not used:

| Stage | Agents |
|---|---|
| Analysts | Market, Sentiment, News, Fundamentals |
| Research debate | Bull researcher, Bear researcher, Research manager |
| Trading | Trader |
| Risk debate | Aggressive, Conservative, Neutral |
| Decision | Portfolio manager |

Names come from the graph definition in the installed clone, so the roster matches what
TradingAgents actually registers. A progress bar tracks agents completed, and each row
fills in its calls, tokens and cost as it finishes. Analysts are selectable in
TradingAgents, so any that never run are marked "not used" at the end rather than left
waiting forever.

Before the first model call the tab says it is gathering market data — that phase takes a
minute or two and costs nothing.

## Reading a report

A report opens with, in order:

1. **Verdict strip** — rating (green for buy, amber for hold, red for sell), price
   target, confidence and horizon, extracted from the decision text.
2. **Summary** — the decision's own executive summary, surfaced rather than generated.
3. **Against your actual position** — see below.
4. **Sections** grouped by stage, decision expanded, the rest collapsed.

Markdown tables render as real tables (a single report can carry 30+ of them), and
judgement words are tinted so a long section can be skimmed:

| Green | Amber | Red |
|---|---|---|
| Buy, Strong Buy, Overweight, Outperform, Accumulate, bullish | Hold, Neutral, Maintain, Market Perform | Sell, Underweight, Underperform, Trim, Reduce, Avoid, Exit, bearish |

Confidence and Score render as coloured pills (high green, medium amber, low red).

Matching is case-sensitive for verdict words, because the reports capitalise them as
verdicts ("shift toward Overweight") but use the same words lowercase in ordinary prose
("investors hold", "add capacity"), where colour would be noise. Bullish and bearish are
matched either way — they are always a judgement.

Paragraphs that hide a list — "**Strategic Actions**: 1) … 2) … 3) …" — are broken out
into numbered lists. Only "N)" markers count; "N." appears too often mid-sentence
("scenario 1 or 2. The Conservative Analyst…") to be safe to split on.

Every section collapses; click the heading (with the ▸ chevron) to open or close it.

**Copy** on any section copies that section; **Copy whole report** copies everything as
markdown. **Close** dismisses it.

## Where report data lives

Two places, both local:

| What | Where |
|---|---|
| Rendered sections, what the app reads | `ai_notes` table in `portfolio.db` |
| Original markdown from TradingAgents | `analysis/<TICKER>/<DATE>/` |
| Token counts per agent from the run | `analysis/<TICKER>/<DATE>/usage.json` |
| Live progress during a run | `analysis/<TICKER>/<DATE>/progress.json` |
| Cost of every run | `token_ledger` table in `portfolio.db` |

`ai_notes` rows are keyed `ta:<section>` (plus `ta:plain` for the rewrite) with the model
that produced them. The `analysis/` directory is gitignored and **not** included in Drive
backups — only `portfolio.db` is backed up, so the rendered report survives a restore
while the raw markdown does not.

## Non-US markets, including NSE and BSE

TradingAgents pulls its data from Yahoo Finance and maps index benchmarks by suffix, so
Indian listings work — `.NS` benchmarks against NIFTY 50 (`^NSEI`) and `.BO` against
SENSEX (`^BSESN`). Japan, Hong Kong, London, Toronto, Sydney, Shanghai and Shenzhen are
mapped too.

| Symbol | Result |
|---|---|
| `SYMBOL.NS` | the NSE listing, in rupees |
| `SYMBOL.BO` | the BSE listing, in rupees |
| `123456.BO` | **not found** — BSE numeric codes do not resolve |
| `OLDSYMBOL.NS` | **not found** — if the company changed its symbol |

Two rules: use the **letter symbol**, not the BSE numeric code; and check the symbol
before spending anything, because plausible-looking tickers can silently return nothing.

The Research tab's ticker list holds your own positions, but **Other…** accepts any
symbol, and **Check** resolves it for free — no model call, no cost. It runs yfinance
inside the TradingAgents venv, so it answers for exactly the data source the analysis
will use.

### What is weaker outside the US

- **Macro context comes from FRED**, which is US data. The macro backdrop in an Indian
  report is therefore American — Fed policy, US recession odds — not RBI or Indian
  conditions.
- **News and sentiment** depend on Yahoo's coverage, which is thinner for Indian
  listings than for US mega-caps.
- The "Against your actual position" panel appears only for something you hold. For any
  other symbol the report is standalone research.

## In plain English (optional, billed)

The reports are dense financial writing — thousands of words of analyst prose. The
**Explain simply** button rewrites one into short bullets, in language pitched at someone
new to investing, and explicitly framed for buying a small amount every day:

- The one-line version
- What the company is doing well
- What could go wrong
- What the analysts disagreed about
- What this means if you buy a little every day
- What to watch next

One call to Haiku, roughly **$0.02**, with the usual confirmation first and the actual
cost logged afterwards. It reads only the decision, the two managers and the bull/bear
cases — the reasoning, not every analyst table — which keeps it cheap and focused.

The rewrite is stored alongside the report and shown above it. **Redo** regenerates it.

It is still someone else's analysis being explained, not advice, and the prompt says so.

## Against your actual position

TradingAgents analyses a ticker in isolation. `propagate()` takes only a symbol, a date
and an asset type — there is **no hook for investor context**, so it cannot be told you
are dollar-cost-averaging, nor what you already hold.

Trans therefore computes that panel itself from its own database, with no model call and
no cost: your daily buy size, monthly rate, invested versus current value, average cost,
per-ticker XIRR, portfolio weight, how far price sits from your average cost, and what
the report's target implies from here.

This matters for interpretation. A rating written for a lump-sum trader answers a
different question from "should I keep buying a little at a time", where entry timing matters far
less than whether you still want to own the business. The panel says so explicitly, so
the rating is not mistaken for advice about your actual strategy.

## Cost estimates are estimates

The pre-flight number is derived from agent count × debate rounds × typical context size.
A multi-agent debate's real token use varies widely, so it is shown as a range and
labelled an estimate. The ledger records what actually happened, never the estimate.

`pricing.json` ships with `"verified": false`. Confirm the rates at
[anthropic.com/pricing](https://www.anthropic.com/pricing) and set it true before
trusting any dollar figure.

## Troubleshooting

The Research tab names whatever is missing. In probe order:

| Message | Fix |
|---|---|
| No `"tradingagents"` block | copy it from `config.example.json` |
| Analysis is off | set `enabled: true` |
| No TradingAgents interpreter at … | create the venv and `pip install .` |
| … does not look like a TradingAgents clone | check `repo_path` points at the clone, and that it is on `v0.7.1` |
| Ollama is not answering at … | `ollama serve &` and pull the model |
| `ANTHROPIC_API_KEY` is not set | export it, then restart `./run.sh` |
| `cannot import TradingAgents` in a run | the venv lacks the install — rerun `pip install .` |
