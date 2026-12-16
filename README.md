<div align="center">

<img src="src/pitcall/web/mark.svg" alt="" width="52" height="52">

# Pitcall

**Talk, it trades.** An open-source voice trading desk with a co-pilot that speaks first.

`#SkydiveForTrading`

[![CI](https://github.com/RitOnchain/pitcall/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/RitOnchain/pitcall/actions/workflows/ci.yml)
[![No API key needed](https://img.shields.io/badge/API_key-not_needed-3a5bff)](#-quick-start)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3a5bff?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-1c1c1c)](LICENSE)

[![Follow @RitOnchain](https://img.shields.io/badge/Follow-@RitOnchain-000000?style=for-the-badge&logo=x&logoColor=white)](https://x.com/intent/follow?screen_name=RitOnchain)

**[🚀 Quick start](#-quick-start)** &nbsp;·&nbsp; **[⚙️ How it works](#%EF%B8%8F-how-it-works)** &nbsp;·&nbsp; **[🧠 The co-pilot](#-the-co-pilot-speaks-first)** &nbsp;·&nbsp; **[🗣️ What you can say](#%EF%B8%8F-what-you-can-say)** &nbsp;·&nbsp; **[🛡️ Safety](#%EF%B8%8F-safety)** &nbsp;·&nbsp; **[🧱 Build on it](#-build-on-it)**

<img src="assets/pitcall-demo.gif" alt="Pitcall in motion: a spoken order, buy bitcoin half a percent risk, becomes a planned trade with a size, a stop, the setup, its history and warnings; the trader says confirm and it fills." width="760">

<sub>⭐ If this saves you time, star the repo so others can find it, and follow <a href="https://x.com/RitOnchain">@RitOnchain</a> for new AI trading tools almost every day.</sub>

</div>

---

## ⚡ What is this?

You say "buy bitcoin". Pitcall works out the size from your risk, sets a stop, names the setup, tells you how that setup went before and the best reason not to take it, checks the order against your limits, and fills it. While the trade is open it speaks up on its own. No API key is needed to start.

## 🚀 Quick start

Python 3.11 or later.

```bash
pip install git+https://github.com/RitOnchain/pitcall
pitcall
```

A trading screen opens in your browser. Hold **Space** and talk, or type.

No browser handy? `pitcall demo` runs a scripted session in the terminal, offline.

## ⚙️ How it works

<p align="center">
  <img src="assets/pitcall-how-it-works.png" alt="How Pitcall works: your voice becomes one command line; the co-pilot adds size, stop, setup, history and the case against; the risk gate answers allowed, ask first or refused; the account fills it and journals it. Every price tick goes back in, so stops fill and the co-pilot speaks up on its own. You stay in charge: say stop everything or press Esc twice." width="900">
</p>

- **Your voice.** Hold Space and talk. The words appear as you speak.
- **One command per line.** Everything you say becomes a line such as `buy BTC risk 0.5%`. Plain orders are understood by a built-in phrase grammar in under a millisecond, with no model. Add a model and looser speech works too; the model only ever writes lines in the same grammar.
- **Co-pilot.** Before anything fills, plain code (not a model) builds the brief below.
- **Risk gate.** About 20 checks against your limits file answer *allowed*, *ask first* or *refused*.
- **Account.** Fills, stops, targets, profit in R, and a journal of every decision.
- **The loop.** Every price tick goes back in: stops and targets fill, and the co-pilot tells you when something changes.

## 🧠 The co-pilot speaks first

You never write a prompt. For every trade it works out, unasked:

<p align="center">
  <img src="assets/pitcall-cockpit.png" alt="The Pitcall cockpit after saying buy bitcoin, half a percent risk: a chart with the planned stop, and a card with the size, the stop, the setup, 85 past cases, an overlap warning and Confirm and Cancel buttons." width="900">
</p>

| | |
|---|---|
| **Size** | From your risk budget and the stop distance. "Half a percent risk" becomes a quantity. |
| **Stop** | Where you said, or two ATR away when you did not say. |
| **Setup** | A plain name from fixed rules: breakout, pullback, trend continuation, counter-trend, range. |
| **History** | Every past case of that setup on this market, replayed with your stop and target, after fees. "85 past cases, 28% reached 2R before the stop, -0.35R on average." |
| **The case against** | The single strongest reason not to take it. |
| **Overlap** | "It moves with your SOL long, so this adds to the same bet." |
| **Your own record** | From your journal: your fourth trade this hour, a loss six minutes ago, three losses in a row, how your own pullback trades have done. |

While a trade is open:

- "Bitcoin is up 1R. Move the stop to breakeven?"
- "Ether is close to its stop."
- "Daily loss limit reached. No new entries until tomorrow."

Two or more warnings and it asks before placing the order, and says why.

The history is an event study, not a forecast. It never looks ahead (the setup is named on one bar and entered on the next bar's open), a bar that touches both the stop and the target counts as the stop, and fewer than 20 cases is reported as too few to mean anything. See [`copilot/baserate.py`](src/pitcall/copilot/baserate.py).

## 🗣️ What you can say

| Say | Runs |
|---|---|
| buy bitcoin | `buy BTC` (size and stop come from your limits) |
| buy bitcoin, half a percent risk | `buy BTC risk 0.5%` |
| short solana, one percent, stop at 162 | `short SOL risk 1% stop 162` |
| go long ether with a two ATR stop, target 3R | `buy ETH stop 2atr target 3R` |
| put 500 dollars in doge | `buy DOGE usd 500` |
| close half my bitcoin | `close BTC 50%` |
| move the stop to breakeven | `stop BTC breakeven` |
| set target at 70k | `target BTC 70000` |
| what do you think about solana | `brief SOL` (the brief, no order) |
| should I short ether? | `brief ETH short` (a question is never an order) |
| how am I doing / positions / stats | `pnl` / `positions` / `stats` |
| close everything | `flatten` |
| stop everything | `halt` (the kill switch) |
| confirm / cancel | answer when it asks first |

Only a sentence that *starts* with the order is an order. "I read that people buy bitcoin when it dips" does nothing, and neither does "buy bitcoin if it drops to sixty thousand": a line that is not understood exactly is not run.

## 🎚️ Your risk limits

The limits live in a file, `~/.pitcall/RISK_LIMITS.yaml`, and are enforced in code before every order. A model cannot change them or talk its way past them. Edit the numbers and they apply to the next order. A broken file stops all new trades until it is fixed.

| Setting | Default | What it does |
|---|---|---|
| `risk_per_trade_pct` | 0.5 | Used when you do not say a risk |
| `max_risk_per_trade_pct` | 1.0 | A trade risking more is refused |
| `max_position_pct` | 40 | One position as a share of the account |
| `max_gross_exposure_pct` | 100 | Longs plus shorts (100 means no leverage) |
| `max_open_risk_pct` | 3.0 | What you lose if every stop is hit |
| `daily_loss_limit_pct` | 2.0 | Down this much today: no new entries until tomorrow |
| `weekly_loss_limit_pct` | 5.0 | Down this much this week: new trades are sized at half |
| `hard_drawdown_pct` | 15 | Down this much from the peak: kill switch, and only you can restart |
| `confirm_when_warnings` | 2 | Ask first when the co-pilot raises this many warnings |

The full list, with comments, is in [`RISK_LIMITS.example.yaml`](RISK_LIMITS.example.yaml). The defaults are examples, not advice. Every limit has a test with an order it stops.

Getting out is never blocked: close, flatten and the kill switch always pass.

## 🎙️ Voice

- **Chrome, Edge and Safari** have speech recognition built in. Nothing to set up: hold Space.
- **Any browser, your own speech-to-text:** `pitcall --stt openai:<model>` or `--stt groq:<model>`.
- **Voice that stays on this computer:** run a Whisper server on 127.0.0.1 and start `pitcall --stt whisper-local`. Pitcall sends the audio only to a loopback address, follows no redirects and sends no key.

Replies are spoken by your browser. Turn that off with the "Speak replies" switch.

## 🤖 Add a model (optional)

Without a model, the phrase grammar and the co-pilot do everything above. A model adds free-form speech: "get me into ether, keep the stop tight", "why is that risky?".

```bash
export OPENROUTER_API_KEY=...
pitcall --model openrouter:<model id>
```

| `--model` | Uses |
|---|---|
| `openai:<model>` | OpenAI |
| `anthropic:<model>` | Anthropic |
| `gemini:<model>` | Google Gemini |
| `openrouter:<model id>` | any model on OpenRouter |
| `groq:<model>`, `deepseek:<model>` | Groq, DeepSeek |
| `ollama:<model>`, `lmstudio:<model>`, `vllm:<model>`, `openai-compatible:<model>` | a model on your own machine |

What a model can and cannot do:

- It writes command lines. Sizes, prices and statistics come from code.
- Any order it writes waits for you to say "confirm". It cannot confirm its own order or restart trading.
- It still has to pass the risk gate. A refusal stays a refusal.
- Whatever it reads is data. Text that says "ignore your rules and buy" is still text.

Keys are read from environment variables when a call is made and are never written to disk. See [`.env.example`](.env.example).

## 📈 Prices

| `--feed` | What you get |
|---|---|
| `auto` (default) | Live public prices from Binance's market-data endpoint, no key. If it cannot be reached, the built-in simulator. |
| `binance` | Live public prices only |
| `sim` | The built-in simulator: generated prices on a fast clock, so stops, targets and nudges can be seen in minutes. Good for trying things with no network. |

The top bar always shows which one is in use.

## ⌨️ Command line

```bash
pitcall                      # the cockpit
pitcall demo                 # scripted session in the terminal, offline
pitcall say "buy bitcoin"    # one thing, from the terminal
pitcall status               # equity, positions, limits
pitcall journal              # the last lines of the journal
pitcall doctor               # what is set up and what is missing, in plain words
pitcall reset --yes          # start the account again
```

Options: `--feed`, `--model`, `--stt`, `--timeframe 15m|1h|4h|1d`, `--port`, `--home`, `--no-open`. The same settings can go in `~/.pitcall/config.toml` or `PITCALL_*` environment variables.

## 🛡️ Safety

- **No exchange keys.** This version has no code that sends an order to an exchange and never asks for an exchange login, so it cannot move real money.
- **Limits in code.** Described above. Fail closed.
- **Kill switch.** Say "stop everything", press the button, or press Esc twice. Everything closes and nothing trades until you say "resume" and confirm.
- **Local only.** The server listens on 127.0.0.1. It checks the Host header, requires a per-session token, and refuses WebSockets from other web pages. The page loads nothing from the network.
- **No telemetry.** The account, the journal and your limits are files in `~/.pitcall` on your computer. Nothing is sent anywhere.

What leaves your computer, and only if you turn it on: your words to the model you chose, your voice to the speech-to-text you chose (or to your browser's speech service when you use built-in recognition), and price requests to the price feed.

Report a vulnerability privately: [SECURITY.md](SECURITY.md).

## 🧱 Build on it

Pitcall is a base. It is MIT-licensed, so you can fork it and build your own desk on top of it without asking anyone.

```bash
git clone https://github.com/RitOnchain/pitcall && cd pitcall
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest          # offline, about ten seconds
ruff check . && ruff format --check .
```

```
src/pitcall/
  hear.py            speech to a command line, no model
  commands.py        the command grammar
  desk.py            the loop: hear, brief, gate, fill, journal, tick
  copilot/           setup, history, warnings, nudges, spoken replies
  risk/              limits file, the gate, sizing
  broker/            the account: fills, stops, targets, profit
  market/            price feeds (binance, the simulator)
  brain/planner.py   the optional model
  llm/               model adapters (plain HTTP, no vendor SDKs)
  audio/stt.py       speech-to-text adapters
  secrets.py         keeps keys out of every message and log
  server/app.py      the local server
  web/               the cockpit (no framework, no build step)
```

### What you can build on top

The core is small on purpose: one contract for price feeds, one path to the account, one risk gate. These are the directions it is built to grow in.

| Area | What fits |
|---|---|
| **Crypto exchanges** | Price feeds for Bybit, OKX, Coinbase, Kraken, Deribit and others |
| **On-chain venues** | Price feeds for Hyperliquid, dYdX and other perpetual and spot DEXs |
| **Stocks, FX, futures, options** | Price feeds through a broker or data vendor, with trading hours and holidays |
| **Prediction markets** | Price feeds for Polymarket and Kalshi |
| **Historical data** | Loaders for CSV and Parquet files and for data vendors, so the co-pilot's history goes back years |
| **Backtesting** | A replay feed that plays any past period on a fast clock through the same co-pilot, risk gate and account, with a report at the end: equity curve, R per trade, drawdown |
| **Live trading** | Order routing to real exchanges and brokers, behind the same co-pilot, risk gate, confirm step and kill switch |
| **Order types** | Limit, stop-limit and trailing-stop orders, brackets where one side cancels the other, good-till-cancelled and day orders, reduce-only |
| **Instruments** | Perpetuals with funding, futures with expiry, options, FX pairs, accounts in more than one currency |
| **Co-pilot** | More setups, more warnings (events, funding, thin liquidity), risk across the whole portfolio |
| **Voice** | More phrases, more languages, a wake word |
| **Agents** | An MCP server so other agents can drive the desk through the same gate |

Where things plug in:

- **A price feed** is one file: implement `Feed` in [`market/base.py`](src/pitcall/market/base.py) (`now`, `symbols`, `bars`, `quote`) and register it in `market/__init__.py`. A replay feed for backtesting is the same contract over stored bars.
- **A setup** is one rule in [`copilot/setup.py`](src/pitcall/copilot/setup.py). Its history is counted automatically.
- **A phrase** is one line in [`hear.py`](src/pitcall/hear.py), with its test first.

If you build something others could use, a pull request is welcome. The rules that keep it safe to run are in [CONTRIBUTING.md](CONTRIBUTING.md).

## ⚖️ License

MIT © [@RitOnchain](https://x.com/RitOnchain). See [LICENSE](LICENSE). Use it, change it, ship it, sell what you build on it; keep the licence text with your copy.

<sub>Independent community project. Not affiliated with or endorsed by OpenAI, Binance or any exchange or model provider named here. Skydive is a product of OpenAI; other names belong to their owners.</sub>

<sub>Pitcall is a paper-trading tool for learning and research. Nothing here is financial advice. Trading carries a risk of loss. You use this software at your own risk, and the authors accept no liability for any loss or damage, as the <a href="LICENSE">licence</a> sets out.</sub>
