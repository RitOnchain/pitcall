# Contributing

Pitcall is a base to build on. If you send a pull request, a few rules keep
it safe to run on people's machines.

The README lists [where it is built to grow](README.md#what-you-can-build-on-top):
price feeds for more exchanges and markets, historical data, backtesting,
live trading, order types, instruments, more for the co-pilot, and more
languages.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check .
```

CI runs the same on Linux and Windows for Python 3.11 to 3.13.

## Rules

1. **Tests stay offline.** No network, no microphone. Use the simulator with
   a fixed start and a clock the test moves (`tests/test_desk.py`), the scripted
   model (`llm/fake.py`) and `httpx.MockTransport`.
2. **Money maths is code, never a model.** Sizes, prices, profit and
   statistics come from `risk/`, `broker/` and `copilot/`. A model may only
   write lines in the command grammar.
3. **Every order goes through the gate.** There is one path:
   `Desk.run_line` to `check_order` to the broker. Do not add another.
4. **A new limit needs an order it stops.** `tests/test_risk.py` fails when a
   field of `Limits` has no test.
5. **The co-pilot never looks ahead.** A value for bar `i` uses bars `0..i`
   only. `tests/test_copilot.py` changes the future and checks the past.
6. **A model's order always waits for the trader.** Do not add a setting that
   turns this off.
7. **No vendor SDKs, no telemetry.** Adapters use `httpx` directly. Nothing is
   sent anywhere the trader did not choose.
8. **Pin new dependencies exactly** and say why each is needed. Keep licences
   permissive (MIT, BSD, Apache-2.0).
9. **No secrets** in code, tests, fixtures or git history.
10. **Say where prices come from.** The cockpit's top bar must always show
    which price feed and account are in use.

## Adding a price feed

1. Implement `Feed` (`market/base.py`) in `market/<name>.py`: `now()`,
   `symbols()`, `bars()` (closed bars only, oldest first) and `quote()`.
2. Register it in `market/__init__.py`.
3. Test it with `httpx.MockTransport` against the service's documented reply
   shapes (`tests/test_market.py` shows how).

## Adding backtesting or historical data

A replay feed is a `Feed` over stored bars with a clock that the feed moves
itself: `now()` returns the replayed time, `bars()` returns only bars closed
before it, and `quote()` the price at it. Everything downstream (the
co-pilot, the gate, the account, the journal) then runs unchanged, which is
the point: a backtest must go through the same checks as a live session.
Never let `bars()` return a bar that has not closed at `now()`.

## Working on live trading

Live trading is not in this version. If you add it, in a fork or in a pull
request, hold it to this bar:

- Off by default. Turning it on is a deliberate step by the trader.
- One path only: `Desk.run_line` to `check_order` to the broker. A live
  broker implements the same interface as the simulated one; nothing else
  may talk to an exchange.
- The kill switch must close real positions and cancel real orders, with a
  test against the exchange's test environment.
- Keys come from the environment, are never written to disk, and must be
  trade-only. Refuse a key that can withdraw.
- The top bar must say plainly when real money is in use.

## Adding a setup

Add a rule to `classify_at` in `copilot/setup.py` and its description to
`DESCRIPTIONS`. History for it is counted automatically. Add a built chart
for it to `test_setup_names_on_built_charts`.

## Adding phrases

`hear.py` turns speech into a command line. Add the phrase to the table in
`tests/test_hear.py` first. An order must start the sentence, and anything
not understood exactly must return nothing: never guess a trade.

## Adding a model or speech-to-text adapter

A model is a class with `name` and `stream` (`llm/base.py`). Put it in
`llm/<name>.py`, add the service to `SERVICES` in `config.py` and to
`connect` in `llm/__init__.py`. Raise `ModelError` for every failure: it
scrubs keys from its own message. Speech-to-text works the same way in
`audio/stt.py`. Add a mocked test (`tests/test_llm.py`, `tests/test_stt.py`).

## Style

Python 3.11+, type hints, small modules, docstrings that say why. Words on
screen and in replies are plain and short.
