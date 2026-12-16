"""The `pitcall` command.

    pitcall                 start the cockpit and open it in your browser
    pitcall demo            a scripted session in the terminal: no key, no network
    pitcall say "..."       one thing, said to your paper account from the terminal
    pitcall status          equity, positions, limits
    pitcall journal         the last lines of the journal
    pitcall doctor          what is set up and what is missing, in plain words
    pitcall reset --yes     start the paper account again

Everything trades on a paper account. Pitcall has no code that sends an
order to an exchange.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import webbrowser
from pathlib import Path

from . import __version__, words
from .config import SERVICES, Config, ConfigError, load_config, split_spec
from .desk import ACCOUNT_FILE, Desk
from .journal import FILENAME as JOURNAL_FILE
from .market import FEEDS, FeedError, SimFeed, make_feed
from .risk.limits import FILENAME as LIMITS_FILE
from .risk.limits import LimitsError, load_limits

DISCLAIMER = "Paper trading only. Not financial advice."


def _print_events(events: list[dict], out=None) -> None:
    out = out or sys.stdout
    for ev in events:
        kind = ev["type"]
        if kind == "heard":
            print(f"\nyou      {ev['text']}", file=out)
        elif kind == "command":
            who = "model" if ev["origin"] == "model" else "ran"
            print(f"{who:<8} {ev['line']}", file=out)
        elif kind == "verdict":
            print(f"gate     {ev['action']}" + (f": {'; '.join(ev['reasons'])}" if ev["reasons"] else ""), file=out)
        elif kind in ("say", "nudge"):
            print(f"{'pitcall' if kind == 'say' else 'nudge':<8} {ev['text']}", file=out)
        elif kind == "error":
            print(f"problem  {ev['text']}", file=out)


def _model(cfg: Config):
    if not cfg.model:
        return None
    from .llm import connect

    return connect(cfg.model, cfg)


def _stt(cfg: Config):
    if not cfg.stt:
        return None
    from .audio.stt import connect

    return connect(cfg.stt, cfg)


async def _desk(cfg: Config, args) -> tuple[Desk, str]:
    feed, note = await make_feed(cfg.feed, sim_speed=args.sim_speed)
    return Desk(feed, cfg.home_path(), model=_model(cfg), timeframe=cfg.timeframe), note


# ---- commands ----


def cmd_start(cfg: Config, args) -> int:
    import uvicorn

    from .server.app import Cockpit, create_app

    desk, note = asyncio.run(_desk(cfg, args))
    # The screen already shows which market this is; only a fallback needs a banner.
    cockpit = Cockpit(desk, port=cfg.port, stt=_stt(cfg), note=note if "not reachable" in note else "")
    url = f"http://{cfg.host}:{cfg.port}/"
    print(f"Pitcall {__version__}. {DISCLAIMER}")
    print(note)
    print(f"Account and journal: {cfg.home_path()}")
    print(f"Model: {cfg.model or 'none (plain orders and the co-pilot work without one)'}")
    print(f"Cockpit: {url}   (Ctrl+C to stop)")
    if not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    uvicorn.run(create_app(cockpit), host=cfg.host, port=cfg.port, log_level="warning")
    return 0


DEMO_LINES = [
    "buy bitcoin, half a percent risk",
    "what do you think about solana",
    "short ether, one percent risk, stop two percent",
    "buy 3 bitcoin",
    "how am I doing",
    "stop everything",
]


def cmd_demo(cfg: Config, args) -> int:
    """A fixed session on the simulator, in memory: nothing is saved."""

    class Clock:
        t = 0.0

        def __call__(self) -> float:
            return self.t

    async def run() -> None:
        clock = Clock()
        feed = SimFeed(speed=60.0, start=1797400000.0, wall=clock)
        desk = Desk(feed, None, wall=clock)
        print(f"Pitcall {__version__} demo. Simulated market: the prices are made up. {DISCLAIMER}")
        for line in DEMO_LINES:
            clock.t += 20.0
            _print_events(await desk.hear(line))
            for _ in range(3):
                clock.t += 5.0
                _print_events(await desk.tick())
        print("\nThat was the scripted demo. Run `pitcall` for the cockpit, and hold Space to talk.")

    asyncio.run(run())
    return 0


def cmd_say(cfg: Config, args) -> int:
    async def run() -> int:
        desk, note = await _desk(cfg, args)
        print(note)
        events = await desk.hear(" ".join(args.text))
        _print_events(events)
        _print_events(await desk.tick())
        return 0

    return asyncio.run(run())


def cmd_status(cfg: Config, args) -> int:
    async def run() -> int:
        desk, note = await _desk(cfg, args)
        snap = await desk.snapshot()
        print(note)
        print(f"Equity     {words.usd(snap['equity'])}  (started at {words.usd(snap['starting_equity'])})")
        print(
            f"Today      {snap['day_pnl_pct']:+.2f}%   this week {snap['week_pnl_pct']:+.2f}%   below peak {snap['drawdown_pct']:.1f}%"
        )
        print(f"Open risk  {snap['open_risk_pct']:.2f}% of the account   exposure {snap['gross_pct']:.1f}%")
        if snap["halted"]:
            print(f"HALTED     {snap['halt_reason']}. Say resume in the cockpit, or: pitcall say resume")
        if snap["limits_error"]:
            print(f"LIMITS     {snap['limits_error']}")
        if not snap["positions"]:
            print("Positions  none")
        for p in snap["positions"]:
            r_now = f"  {p['r']:+.1f}R" if p["r"] is not None else ""
            print(
                f"  {p['side']:<5} {words.qty(p['qty'])} {p['symbol']}  entry {words.price(p['avg_price'])}  "
                f"now {words.price(p['price'])}  stop {words.price(p['stop']) if p['stop'] else 'none'}  "
                f"{words.usd(p['pnl'])}{r_now}"
            )
        return 0

    return asyncio.run(run())


def cmd_journal(cfg: Config, args) -> int:
    from .journal import Journal

    journal = Journal(cfg.home_path() / JOURNAL_FILE)
    rows = journal.tail(args.n, types=("heard", "command", "verdict", "fill", "trade", "nudge", "halt", "resume"))
    if not rows:
        print("The journal is empty.")
        return 0
    import datetime as dt

    for r in rows:
        when = dt.datetime.fromtimestamp(r["t"], dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
        kind = r["type"]
        if kind == "heard":
            text = r["text"]
        elif kind == "command":
            text = f"{r['line']} ({r['origin']})"
        elif kind == "verdict":
            text = r["action"] + (": " + "; ".join(r["reasons"]) if r.get("reasons") else "")
        elif kind == "fill":
            text = f"{r['side']} {words.qty(r['qty'])} {r['symbol']} at {words.price(r['price'])} ({r['reason']})"
        elif kind == "trade":
            r_text = f", {r['r']:+.1f}R" if r.get("r") is not None else ""
            text = f"{r['side']} {r['symbol']} closed: {words.usd(r['pnl'])}{r_text} ({r['exit_reason']})"
        else:
            text = r.get("text") or r.get("reason") or ""
        print(f"{when}  {kind:<8} {text}")
    return 0


def cmd_doctor(cfg: Config, args) -> int:
    home = cfg.home_path()
    problems = 0

    def line(ok: bool | None, text: str) -> None:
        nonlocal problems
        problems += ok is False
        print(f"  {'ok ' if ok else ('-- ' if ok is None else 'FIX')} {text}")

    print(f"Pitcall {__version__} on Python {sys.version.split()[0]}")
    print(f"Home: {home}")
    try:
        limits = load_limits(home)
        line(
            True,
            f"risk limits: {home / LIMITS_FILE} (risk per trade {limits.risk_per_trade_pct:g}%, kill switch at {limits.hard_drawdown_pct:g}%)",
        )
    except LimitsError as exc:
        line(False, f"risk limits: {exc}")
    account = home / ACCOUNT_FILE
    line(
        None,
        f"paper account: {'saved at ' + str(account) if account.exists() else 'not created yet (it is made on first use)'}",
    )

    async def feed_check() -> None:
        feed, note = await make_feed(cfg.feed, sim_speed=args.sim_speed)
        if feed.simulated and cfg.feed == "auto":
            line(None, f"prices: {note}")
            return
        try:
            q = await feed.quote("BTC/USDT")
            line(
                True, f"prices: {feed.name} answers (BTC {words.price(q.price)}{', simulated' if q.simulated else ''})"
            )
        except FeedError as exc:
            line(False, f"prices: {feed.name} does not answer: {exc}")

    asyncio.run(feed_check())
    if cfg.model:
        service, _ = split_spec(cfg.model)
        info = SERVICES.get(service)
        if service == "fake" or (info and not info.key_required):
            line(None, f"model: {cfg.model} (no key needed)")
        elif info is None:
            line(False, f"model: unknown service {service!r}")
        else:
            source = cfg.key_variable(service)
            names = " or ".join(info.key_vars)
            line(
                bool(source),
                f"model: {cfg.model}, key from {source}" if source else f"model: {cfg.model} has no key; set {names}",
            )
    else:
        line(None, "model: none. Plain orders and the co-pilot work; add --model for free-form speech")
    if cfg.stt:
        try:
            stt = _stt(cfg)
            missing = getattr(stt, "key_missing", False)
            line(not missing, f"speech-to-text: {cfg.stt}" + (" has no key" if missing else ""))
        except ConfigError as exc:
            line(False, f"speech-to-text: {exc}")
    else:
        line(
            None,
            "speech-to-text: the browser's own (Chrome, Edge, Safari). Use --stt for others or to keep audio local",
        )
    print("Nothing to fix." if not problems else f"{problems} thing(s) to fix above.")
    return 1 if problems else 0


def cmd_reset(cfg: Config, args) -> int:
    home = cfg.home_path()
    if not args.yes:
        print(f"This deletes the paper account and journal in {home}. Your risk limits stay. Run again with --yes.")
        return 1
    for name in (ACCOUNT_FILE, JOURNAL_FILE):
        path = home / name
        if path.exists():
            path.unlink()
            print(f"removed {path}")
    print("The paper account will start again from your starting_equity.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pitcall", description="Talk, it trades. A voice trading desk on a paper account.")
    p.add_argument("--version", action="version", version=f"pitcall {__version__}")
    p.add_argument("--feed", choices=FEEDS, help="price feed (default: auto = live public prices, else the simulator)")
    p.add_argument("--sim-speed", type=float, default=60.0, help="how fast the simulated clock runs (default 60)")
    p.add_argument(
        "--model", help="model for free-form speech, e.g. openrouter:<model>, anthropic:<model>, ollama:<model>"
    )
    p.add_argument("--stt", help="speech-to-text, e.g. openai:<model>, groq:<model>, whisper-local")
    p.add_argument(
        "--timeframe", choices=["15m", "1h", "4h", "1d"], help="bar size for the chart and the co-pilot (default 1h)"
    )
    p.add_argument("--home", help="folder for the paper account, journal and limits (default ~/.pitcall)")
    p.add_argument("--port", type=int, help="port for the cockpit (default 8787)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("start", help="start the cockpit (the default)")
    sub.add_parser("demo", help="a scripted session in the terminal, offline")
    say = sub.add_parser("say", help='say one thing: pitcall say "buy bitcoin"')
    say.add_argument("text", nargs="+")
    sub.add_parser("status", help="equity, positions and limits")
    journal = sub.add_parser("journal", help="the last lines of the journal")
    journal.add_argument("-n", type=int, default=30)
    sub.add_parser("doctor", help="what is set up and what is missing")
    reset = sub.add_parser("reset", help="start the paper account again")
    reset.add_argument("--yes", action="store_true")
    return p


COMMANDS = {
    None: cmd_start,
    "start": cmd_start,
    "demo": cmd_demo,
    "say": cmd_say,
    "status": cmd_status,
    "journal": cmd_journal,
    "doctor": cmd_doctor,
    "reset": cmd_reset,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.home:
        os.environ["PITCALL_HOME"] = str(Path(args.home).expanduser())
    try:
        cfg = load_config(
            overrides={
                "feed": args.feed,
                "model": args.model,
                "stt": args.stt,
                "timeframe": args.timeframe,
                "port": args.port,
                "home": args.home,
            }
        )
        if args.sim_speed <= 0:
            raise ConfigError("--sim-speed must be more than zero")
        return COMMANDS[args.command](cfg, args)
    except (ConfigError, ValueError, FeedError) as exc:
        print(f"pitcall: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
