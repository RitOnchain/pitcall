"""The desk: the loop that ties everything together.

    you speak or type
        -> hear.py turns it into a command line (no model),
           or the model writes lines for looser speech (brain/planner.py)
        -> the co-pilot builds the brief (copilot/brief.py)
        -> the risk gate answers allow, confirm or deny (risk/gate.py)
        -> the paper account fills it (broker/paper.py)
        -> the journal records it, and the reply is spoken

    every price tick
        -> stops and targets fill
        -> the co-pilot speaks up on its own (copilot/watch.py)
        -> the loss ladder is checked; the hard drawdown trips the kill switch

Everything the desk does is reported as an event (a dict with a `type`), in
the order it happened. The cockpit, the command line and the tests all read
the same events:

    heard, command, brief, verdict, confirm, fill, trade, say, nudge,
    chart, state, error

A `say` or `nudge` event carries the text that is spoken aloud.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import words
from .brain.planner import plan_lines
from .broker.paper import Fill, OrderError, PaperBroker, Trade
from .commands import PERSON_ONLY, Command, CommandError, format_line, parse_line
from .copilot import narrate
from .copilot.brief import Brief, BriefError, TradeAsk, build_brief
from .copilot.watch import position_nudges
from .hear import Context, understand
from .journal import FILENAME as JOURNAL_FILE
from .journal import Journal, stats_by_setup
from .market.base import Feed, FeedError, Quote
from .market.symbols import base_of, spoken
from .llm.base import Model, ModelError
from .risk.gate import AccountView, OrderIntent, check_order, must_kill, size_multiplier
from .risk.limits import FILENAME as LIMITS_FILE
from .risk.limits import Limits, LimitsError, load_limits

ACCOUNT_FILE = "account.json"
CONFIRM_SECONDS = 90.0  # how long a held order waits for "confirm" (wall clock)
HISTORY_BARS = 3000  # about four months of hourly bars for the co-pilot's history
CHANGES_ACCOUNT = {"buy", "short", "close", "stop", "target", "flatten", "halt"}

HELP = (
    "Say things like: buy bitcoin. Short ether, one percent risk. Close half my bitcoin. "
    "Move the stop to breakeven. What do you think about solana. How am I doing. Stop everything."
)


class Desk:
    def __init__(
        self,
        feed: Feed,
        home: str | Path | None = None,
        *,
        model: Model | None = None,
        limits: Limits | None = None,
        timeframe: str = "1h",
        wall: Any = time.monotonic,
    ):
        """`home` None keeps the account and journal in memory (tests, the demo).
        `limits` overrides the limits file (tests)."""
        self.feed = feed
        self.home = Path(home) if home else None
        self.model = model
        self.timeframe = timeframe
        self._wall = wall
        self._fixed_limits = limits
        self._limits_cache: tuple[float, Limits] | None = None
        self.limits_error = ""
        first = self._load_limits() or Limits()
        self.broker = PaperBroker(
            self.home / ACCOUNT_FILE if self.home else None,
            starting_equity=first.starting_equity,
            fee_bps=first.fee_bps,
            slippage_bps=first.slippage_bps,
        )
        self.journal = Journal(self.home / JOURNAL_FILE if self.home else None)
        known = feed.symbols()
        self.chart_symbol = known[0] if known else "BTC/USDT"
        self.pending: dict[str, Any] | None = None
        self._recent: list[tuple[float, str, str, float]] = []
        self._quotes: dict[str, Quote] = {}
        self._daily_limit_said = ""
        self.last_brief: Brief | None = None

    # ------------------------------------------------------------------ limits
    def _load_limits(self) -> Limits | None:
        """The current limits, re-read when the file changes. None when the
        file is broken (`limits_error` says why): nothing new trades then."""
        if self._fixed_limits is not None:
            return self._fixed_limits
        if self.home is None:
            return Limits()
        path = self.home / LIMITS_FILE
        try:
            mtime = path.stat().st_mtime if path.exists() else -1.0
            if self._limits_cache and self._limits_cache[0] == mtime and mtime >= 0:
                return self._limits_cache[1]
            limits = load_limits(self.home)
            self._limits_cache = (path.stat().st_mtime, limits)
            self.limits_error = ""
            return limits
        except (LimitsError, OSError) as exc:
            self.limits_error = str(exc)
            self._limits_cache = None
            return None

    # ------------------------------------------------------------------ prices
    async def _quote(self, symbol: str) -> Quote:
        q = await self.feed.quote(symbol)
        self._quotes[symbol] = q
        return q

    async def _prices(self) -> dict[str, float]:
        """A fresh price for every open position (the last known one if the
        feed fails, so the account can always be valued)."""
        prices: dict[str, float] = {}
        for sym, pos in self.broker.account.positions.items():
            try:
                prices[sym] = (await self._quote(sym)).price
            except FeedError:
                prices[sym] = self._quotes[sym].price if sym in self._quotes else pos.avg_price
        return prices

    def _view(self, symbol: str, prices: dict[str, float], equity: float) -> AccountView:
        a = self.broker.account
        pos = a.positions.get(symbol)

        def change(start: float) -> float:
            return (equity - start) / start * 100.0 if start > 0 else 0.0

        return AccountView(
            equity=equity,
            gross_exposure=self.broker.gross_exposure(prices),
            net_exposure=self.broker.net_exposure(prices),
            open_risk=self.broker.open_risk(),
            open_positions=len(a.positions),
            position_qty=pos.qty if pos else 0.0,
            position_avg=pos.avg_price if pos else 0.0,
            day_pnl_pct=change(a.day_start_equity),
            week_pnl_pct=change(a.week_start_equity),
            drawdown_pct=max(0.0, (a.peak_equity - equity) / a.peak_equity * 100.0) if a.peak_equity > 0 else 0.0,
            halted=a.halted,
            halt_reason=a.halt_reason,
        )

    async def _account(self, symbol: str = "") -> tuple[AccountView, dict[str, float], float]:
        prices = await self._prices()
        equity = self.broker.equity(prices)
        self.broker.roll_marks(self.feed.now(), equity)
        return self._view(symbol, prices, equity), prices, equity

    # ------------------------------------------------------------------ events
    def _ev(self, type_: str, **fields: Any) -> dict[str, Any]:
        return {"type": type_, "t": round(self.feed.now(), 3), **fields}

    def _say(self, text: str, **fields: Any) -> dict[str, Any]:
        return self._ev("say", text=text, **fields)

    def _log(self, type_: str, **fields: Any) -> None:
        fields.pop("t", None)  # a fill carries its own time; the journal line has one already
        self.journal.write(type_, self.feed.now(), **fields)

    # ------------------------------------------------------------------ input
    def context(self) -> Context:
        return Context(
            chart_symbol=self.chart_symbol,
            positions={s: p.qty for s, p in self.broker.account.positions.items()},
            known=self.feed.symbols(),
        )

    async def hear(self, text: str, source: str = "text") -> list[dict[str, Any]]:
        """Everything that happened because of `text`, as a list of events."""
        return [ev async for ev in self.stream(text, source)]

    async def stream(self, text: str, source: str = "text") -> AsyncIterator[dict[str, Any]]:
        text = " ".join(str(text).split())[:500]
        if not text:
            return
        yield self._ev("heard", text=text, source=source)
        self._log("heard", text=text, source=source)
        heard = understand(text, self.context())
        try:
            if heard.reply:
                yield self._say(heard.reply)
            elif heard.line:
                async for ev in self.run_line(heard.line, origin="user"):
                    yield ev
            elif self.model is not None:
                async for ev in self._plan(text):
                    yield ev
            else:
                yield self._say(
                    "I did not catch a command. Try: buy bitcoin, half a percent risk. "
                    "For free-form speech, start Pitcall with a model."
                )
        except FeedError as exc:
            yield self._ev("error", text=f"Price feed: {exc}")
            yield self._say(f"I could not get a price: {exc}.")
        yield self._ev("state", **(await self.snapshot()))

    async def _plan(self, text: str) -> AsyncIterator[dict[str, Any]]:
        """Free-form speech: a model writes command lines, handled as they arrive."""
        state = await self.state_text()
        changed = False
        try:
            async for line in plan_lines(self.model, text, state):
                try:
                    cmd = parse_line(line)
                except CommandError as exc:
                    yield self._ev("error", text=f"The model wrote a line I do not run: {line!r} ({exc})")
                    continue
                if cmd.verb == "done":
                    break
                if cmd.verb in PERSON_ONLY or cmd.verb == "cancel":
                    yield self._ev("error", text=f"A model cannot {cmd.verb}; only you can.")
                    continue
                if cmd.verb in CHANGES_ACCOUNT:
                    if changed:
                        yield self._ev("error", text=f"Skipped a second order from the model: {line!r}")
                        continue
                    changed = True
                async for ev in self.run_line(format_line(cmd), origin="model"):
                    yield ev
        except ModelError as exc:
            yield self._ev("error", text=f"Model: {exc}")
            yield self._say("The model did not answer. Plain orders still work: buy bitcoin, close ether, flatten.")

    # ------------------------------------------------------------------ commands
    async def run_line(self, line: str, origin: str = "user") -> AsyncIterator[dict[str, Any]]:
        """Run one command line. `origin` is "user" (your own words) or
        "model" (a model wrote it: anything that changes the account waits
        for your confirm)."""
        try:
            cmd = parse_line(line)
        except CommandError as exc:
            yield self._ev("error", text=str(exc))
            yield self._say(f"I did not run that: {exc}.")
            return
        yield self._ev("command", line=format_line(cmd), origin=origin)
        self._log("command", line=format_line(cmd), origin=origin)
        verb = cmd.verb
        if origin == "model" and verb in CHANGES_ACCOUNT and verb not in ("buy", "short"):
            # Orders are held by the gate; every other change a model writes is held here.
            self.pending = {"kind": "line", "line": format_line(cmd), "at": self._wall()}
            prompt = f"The model wants to run: {format_line(cmd)}. Say confirm, or cancel."
            yield self._ev("confirm", prompt=prompt, line=format_line(cmd))
            yield self._say(prompt)
            return
        try:
            handler = getattr(self, f"_do_{verb}")
            async for ev in handler(cmd, origin):
                yield ev
        except OrderError as exc:
            yield self._ev("error", text=str(exc))
            yield self._say(f"I could not do that: {exc}.")

    async def _do_say(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        yield self._say(cmd.text, origin=origin)

    async def _do_done(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        return
        yield  # pragma: no cover

    async def _do_help(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        yield self._say(HELP)

    async def _do_show(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        await self._quote(cmd.symbol)  # raises FeedError for a symbol the feed does not carry
        self.chart_symbol = cmd.symbol
        yield self._ev("chart", symbol=cmd.symbol)

    async def _do_quote(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        q = await self._quote(cmd.symbol)
        self.chart_symbol = cmd.symbol
        yield self._ev("chart", symbol=cmd.symbol)
        yield self._say(f"{spoken(cmd.symbol).capitalize()} is at {words.price(q.price)}.")

    async def _do_buy(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        async for ev in self._open(cmd, "long", origin):
            yield ev

    async def _do_short(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        async for ev in self._open(cmd, "short", origin):
            yield ev

    async def _brief_for(self, cmd: Command, direction: str, limits: Limits, view: AccountView, equity: float) -> Brief:
        quote = await self._quote(cmd.symbol)
        bars = await self.feed.bars(cmd.symbol, self.timeframe, HISTORY_BARS)
        positions = self.broker.account.positions
        peers = {}
        for sym in positions:
            if sym != cmd.symbol:
                try:
                    peers[sym] = await self.feed.bars(sym, self.timeframe, 250)
                except FeedError:
                    continue
        ask = TradeAsk(
            symbol=cmd.symbol,
            direction=direction,
            risk_pct=cmd.risk_pct,
            qty=cmd.qty,
            notional=cmd.notional,
            stop=cmd.stop,
            target=cmd.target,
        )
        return build_brief(
            ask,
            quote=quote,
            bars=bars,
            limits=limits,
            equity=equity,
            positions=positions,
            peers=peers,
            entries=self.journal.entries(),
            trades=self.journal.trades(),
            now=self.feed.now(),
            multiplier=size_multiplier(view, limits),
            timeframe=self.timeframe,
        )

    async def _open(self, cmd: Command, direction: str, origin: str) -> AsyncIterator[dict[str, Any]]:
        limits = self._load_limits()
        view, prices, equity = await self._account(cmd.symbol)
        if limits is None:
            verdict = check_order(
                OrderIntent("", cmd.symbol, "buy", 0.0, 0.0), view, None, quote_age=0.0, limits_error=self.limits_error
            )
            yield self._ev(
                "verdict", action=verdict.action, checks=[asdict(c) for c in verdict.checks], reasons=verdict.reasons
            )
            yield self._say(narrate.say_deny(verdict))
            return
        if must_kill(view, limits):
            async for ev in self._halt(f"the account is {view.drawdown_pct:.1f}% below its peak"):
                yield ev
            return
        self.chart_symbol = cmd.symbol
        yield self._ev("chart", symbol=cmd.symbol)
        try:
            brief = await self._brief_for(cmd, direction, limits, view, equity)
        except BriefError as exc:
            yield self._ev("error", text=str(exc))
            yield self._say(f"I cannot plan that trade: {exc}.")
            return
        self.last_brief = brief
        quote = self._quotes[cmd.symbol]
        intent = OrderIntent(
            id=uuid.uuid4().hex,
            symbol=cmd.symbol,
            side="buy" if direction == "long" else "sell",
            qty=brief.sizing.qty,
            price=quote.price,
            stop=brief.stop,
            target=brief.target,
            origin=origin,
            sized_by="qty" if cmd.qty is not None else ("usd" if cmd.notional is not None else "risk"),
        )
        now = self.feed.now()
        verdict = check_order(
            intent, view, limits, quote_age=now - quote.t, warnings=len(brief.warnings), recent=self._recent, now=now
        )
        yield self._ev("brief", **brief.to_dict())
        yield self._ev(
            "verdict", action=verdict.action, checks=[asdict(c) for c in verdict.checks], reasons=verdict.reasons
        )
        self._log("brief", brief=brief.to_dict())
        self._log("verdict", action=verdict.action, reasons=verdict.reasons, order=asdict(intent))
        if verdict.action == "deny":
            yield self._say(narrate.say_deny(verdict))
            return
        if verdict.action == "confirm":
            self.pending = {"kind": "order", "intent": intent, "brief": brief, "at": self._wall()}
            text = narrate.say_confirm(brief, verdict)
            yield self._ev("confirm", prompt=text, line=format_line(cmd))
            yield self._say(text)
            return
        async for ev in self._fill_entry(intent, brief):
            yield ev

    async def _fill_entry(self, intent: OrderIntent, brief: Brief) -> AsyncIterator[dict[str, Any]]:
        now = self.feed.now()
        fill, _ = self.broker.market(
            intent.symbol,
            intent.side,
            intent.qty,
            intent.price,
            now,
            client_id=intent.id,
            stop=intent.stop,
            target=intent.target,
            setup=brief.setup.name if brief.setup else "",
        )
        self._recent.append((now, intent.symbol, intent.side, intent.qty))
        del self._recent[:-50]
        self._log("fill", **asdict(fill), opens=True, setup=brief.setup.name if brief.setup else "")
        yield self._ev("fill", **asdict(fill), opens=True)
        yield self._say(narrate.say_fill(brief, fill))

    async def _do_confirm(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        pending, self.pending = self.pending, None
        if pending is None:
            yield self._say("Nothing is waiting for a confirm.")
            return
        if self._wall() - pending["at"] > CONFIRM_SECONDS:
            yield self._say("That one expired. Say it again if you still want it.")
            return
        if pending["kind"] == "resume":
            _, _, equity = await self._account()
            self.broker.resume(equity)
            self._log("resume")
            yield self._say("Trading is on again. The drawdown peak restarts from today's equity.")
            return
        if pending["kind"] == "line":
            async for ev in self.run_line(pending["line"], origin="user"):
                yield ev
            return
        # An order: you confirmed, so only the deny rules are checked again, at the fresh price.
        intent: OrderIntent = pending["intent"]
        brief: Brief = pending["brief"]
        limits = self._load_limits()
        quote = await self._quote(intent.symbol)
        view, _, _ = await self._account(intent.symbol)
        intent.price = quote.price
        verdict = check_order(intent, view, limits, quote_age=self.feed.now() - quote.t, limits_error=self.limits_error)
        if verdict.action == "deny":
            yield self._ev(
                "verdict", action="deny", checks=[asdict(c) for c in verdict.checks], reasons=verdict.reasons
            )
            yield self._say(narrate.say_deny(verdict))
            return
        self._log("verdict", action="confirmed", reasons=[], order=asdict(intent))
        async for ev in self._fill_entry(intent, brief):
            yield ev

    async def _do_cancel(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        had, self.pending = self.pending is not None, None
        yield self._say("Cancelled." if had else "Nothing to cancel.")

    def _exit_events(self, fill: Fill, trade: Trade | None) -> list[dict[str, Any]]:
        pos = self.broker.position(fill.symbol)
        self._log("fill", **asdict(fill), opens=False)
        events = [self._ev("fill", **asdict(fill), opens=False)]
        if trade:
            self._log("trade", **asdict(trade))
            events.append(self._ev("trade", **asdict(trade)))
        events.append(self._say(narrate.say_exit(fill, trade, pos.qty if pos else 0.0)))
        return events

    async def _do_close(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        if self.broker.position(cmd.symbol) is None:
            yield self._say(f"You have no open {spoken(cmd.symbol)} position.")
            return
        q = await self._quote(cmd.symbol)
        fill, trade = self.broker.close(cmd.symbol, q.price, self.feed.now(), fraction=cmd.fraction)
        for ev in self._exit_events(fill, trade):
            yield ev

    async def _close_all(self, reason: str) -> tuple[list[dict[str, Any]], float]:
        events: list[dict[str, Any]] = []
        total = 0.0
        prices = await self._prices()
        for sym in list(self.broker.account.positions):
            fill, trade = self.broker.close(sym, prices[sym], self.feed.now(), reason=reason)
            self._log("fill", **asdict(fill), opens=False)
            events.append(self._ev("fill", **asdict(fill), opens=False))
            if trade:
                total += trade.pnl
                self._log("trade", **asdict(trade))
                events.append(self._ev("trade", **asdict(trade)))
        return events, total

    async def _do_flatten(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        n = len(self.broker.account.positions)
        if not n:
            yield self._say("You are already flat.")
            return
        events, total = await self._close_all("flatten")
        for ev in events:
            yield ev
        yield self._say(f"Flat. Closed {words.plural(n, 'position')} for {words.usd(total)} after fees.")

    async def _halt(self, reason: str) -> AsyncIterator[dict[str, Any]]:
        n = len(self.broker.account.positions)
        events, total = await self._close_all("halt")
        for ev in events:
            yield ev
        self.pending = None
        self.broker.halt(reason, self.feed.now())
        self._log("halt", reason=reason, closed=n)
        closed = f"Closed {words.plural(n, 'position')} for {words.usd(total)}. " if n else ""
        yield self._say(f"Kill switch: {reason}. {closed}Trading is halted until you say resume.")

    async def _do_halt(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        if self.broker.account.halted and not self.broker.account.positions:
            yield self._say("Trading is already halted. Say resume to trade again.")
            return
        async for ev in self._halt("you said stop"):
            yield ev

    async def _do_resume(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        a = self.broker.account
        if not a.halted:
            yield self._say("Trading is not halted.")
            return
        self.pending = {"kind": "resume", "at": self._wall()}
        prompt = f"Trading was halted because {a.halt_reason}. Say confirm to trade again."
        yield self._ev("confirm", prompt=prompt, line="resume")
        yield self._say(prompt)

    async def _do_stop(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        pos = self.broker.position(cmd.symbol)
        coin = spoken(cmd.symbol)
        if pos is None:
            yield self._say(f"You have no open {coin} position.")
            return
        price = (await self._quote(cmd.symbol)).price
        kind, value = cmd.stop or ("price", 0.0)
        new = pos.avg_price if kind == "breakeven" else value
        if (price - new) * pos.sign <= 0:
            if kind == "breakeven":
                yield self._say(f"{coin.capitalize()} is not in profit, so a breakeven stop would close it now.")
            else:
                side = "below" if pos.sign > 0 else "above"
                yield self._say(f"A stop on this {pos.side} has to be {side} the price, {words.price(price)}.")
            return
        self.broker.set_stop(cmd.symbol, new)
        self._log("stop", symbol=cmd.symbol, stop=new)
        locked = (new - pos.avg_price) * pos.qty
        tail = (
            "That is breakeven before fees."
            if abs(locked) < 1e-9
            else (f"That locks in {words.usd(locked)}." if locked > 0 else f"That risks {words.usd(-locked)}.")
        )
        yield self._say(f"Stop on {coin} moved to {words.price(new)}. {tail}")

    async def _do_target(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        pos = self.broker.position(cmd.symbol)
        coin = spoken(cmd.symbol)
        if pos is None:
            yield self._say(f"You have no open {coin} position.")
            return
        price = (await self._quote(cmd.symbol)).price
        kind, value = cmd.target or ("price", 0.0)
        if kind == "r":
            if pos.r_basis <= 0:
                yield self._say("That position has no stop to measure R from. Say a target price.")
                return
            new = pos.avg_price + pos.sign * value * pos.r_basis
        else:
            new = value
        if (new - price) * pos.sign <= 0:
            side = "above" if pos.sign > 0 else "below"
            yield self._say(f"A target on this {pos.side} has to be {side} the price, {words.price(price)}.")
            return
        self.broker.set_target(cmd.symbol, new)
        self._log("target", symbol=cmd.symbol, target=new)
        yield self._say(f"Target on {coin} set at {words.price(new)}.")

    async def _do_brief(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        limits = self._load_limits() or Limits()
        view, _, equity = await self._account(cmd.symbol)
        self.chart_symbol = cmd.symbol
        yield self._ev("chart", symbol=cmd.symbol)
        try:
            brief = await self._brief_for(cmd, cmd.direction or "long", limits, view, equity)
        except BriefError as exc:
            yield self._say(f"I cannot plan that trade: {exc}.")
            return
        self.last_brief = brief
        yield self._ev("brief", **brief.to_dict(), preview=True)
        yield self._say(narrate.say_brief(brief))

    async def _do_positions(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        positions = self.broker.account.positions
        if not positions:
            yield self._say("You are flat.")
            return
        prices = await self._prices()
        parts = []
        for sym, pos in positions.items():
            pnl = pos.unrealized(prices[sym])
            r_now = pos.r_now(prices[sym])
            tail = f", {words.r(r_now)}" if r_now is not None else ""
            parts.append(f"{pos.side} {words.qty(abs(pos.qty))} {spoken(sym)}, {words.usd(pnl)}{tail}")
        yield self._say("You hold " + "; ".join(parts) + ".")

    async def _do_pnl(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        view, prices, equity = await self._account()
        a = self.broker.account
        open_pnl = sum(p.unrealized(prices[s]) for s, p in a.positions.items())
        yield self._say(
            f"Equity {words.usd(equity)}. Today {view.day_pnl_pct:+.2f}%, this week {view.week_pnl_pct:+.2f}%. "
            f"Open profit {words.usd(open_pnl)} on {words.plural(len(a.positions), 'position')}. "
            f"{view.drawdown_pct:.1f}% below the peak."
        )

    async def _do_stats(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        rows = stats_by_setup(self.journal.trades())
        if not rows:
            yield self._say("No finished trades yet.")
            return
        head = rows[0]
        text = f"{words.plural(head.n, 'trade')}, {head.win_rate:.0%} winners, {words.usd(head.pnl)}"
        if head.r_count:
            text += f", {words.r(head.total_r)} in total"
        best = [f"{s.setup} {words.r(s.total_r)} over {s.n}" for s in rows[1:4] if s.r_count]
        yield self._say(text + ". " + ("By setup: " + "; ".join(best) + "." if best else ""))

    async def _do_limits(self, cmd: Command, origin: str) -> AsyncIterator[dict[str, Any]]:
        limits = self._load_limits()
        if limits is None:
            yield self._say(f"Your limits file has a problem, so nothing new trades: {self.limits_error}")
            return
        yield self._say(
            f"Risk per trade {words.pct(limits.risk_per_trade_pct)}, at most {words.pct(limits.max_risk_per_trade_pct)}. "
            f"One position up to {words.pct(limits.max_position_pct)} of the account. "
            f"Daily loss limit {words.pct(limits.daily_loss_limit_pct)}, kill switch at "
            f"{words.pct(limits.hard_drawdown_pct)} below the peak."
        )

    # ------------------------------------------------------------------ the tick
    async def tick(self) -> list[dict[str, Any]]:
        """One pass of the feedback loop: fresh prices in, fills and nudges out."""
        events: list[dict[str, Any]] = []
        prices: dict[str, float] = {}
        for sym in {*self.broker.account.positions, self.chart_symbol}:
            try:
                prices[sym] = (await self._quote(sym)).price
            except FeedError:
                continue
        now = self.feed.now()
        for sym in list(self.broker.account.positions):
            if sym not in prices:
                continue
            for fill, trade in self.broker.on_price(sym, prices[sym], now):
                events.extend(self._exit_events(fill, trade))
            pos = self.broker.position(sym)
            if pos:
                new = position_nudges(pos, prices[sym])
                if new:
                    self.broker.save()
                for n in new:
                    self._log("nudge", code=n.code, symbol=n.symbol, text=n.text)
                    events.append(self._ev("nudge", code=n.code, symbol=n.symbol, text=n.text))
        view, _, _ = await self._account()
        limits = self._load_limits()
        a = self.broker.account
        if limits and must_kill(view, limits):
            events.extend([ev async for ev in self._halt(f"the account is {view.drawdown_pct:.1f}% below its peak")])
        elif limits and view.day_pnl_pct <= -limits.daily_loss_limit_pct and self._daily_limit_said != a.day:
            self._daily_limit_said = a.day
            text = f"Daily loss limit reached: down {-view.day_pnl_pct:.2f}% today. No new entries until tomorrow."
            self._log("nudge", code="daily_limit", symbol="", text=text)
            events.append(self._ev("nudge", code="daily_limit", symbol="", text=text))
        if events:
            events.append(self._ev("state", **(await self.snapshot())))
        events.append(self._ev("tick", prices=prices, chart_symbol=self.chart_symbol))
        return events

    # ------------------------------------------------------------------ views
    async def snapshot(self) -> dict[str, Any]:
        """Account, positions and limits as plain data, for the cockpit."""
        view, prices, equity = await self._account()
        a = self.broker.account
        limits = self._load_limits()
        positions = []
        for sym, pos in a.positions.items():
            price = prices[sym]
            positions.append(
                {
                    "symbol": sym,
                    "side": pos.side,
                    "qty": abs(pos.qty),
                    "avg_price": pos.avg_price,
                    "price": price,
                    "stop": pos.stop,
                    "target": pos.target,
                    "pnl": pos.unrealized(price),
                    "r": pos.r_now(price),
                    "setup": pos.setup,
                    "r_basis": pos.r_basis,
                    "risk": pos.risk_at_stop(),
                }
            )
        pending = None
        if self.pending and self._wall() - self.pending["at"] <= CONFIRM_SECONDS:
            pending = {"kind": self.pending["kind"]}
        return {
            "equity": equity,
            "cash": a.cash,
            "starting_equity": a.starting_equity,
            "day_pnl_pct": view.day_pnl_pct,
            "week_pnl_pct": view.week_pnl_pct,
            "drawdown_pct": view.drawdown_pct,
            "open_risk_pct": view.open_risk / equity * 100.0 if equity > 0 else 0.0,
            "gross_pct": view.gross_exposure / equity * 100.0 if equity > 0 else 0.0,
            "halted": a.halted,
            "halt_reason": a.halt_reason,
            "positions": positions,
            "chart_symbol": self.chart_symbol,
            "symbols": self.feed.symbols(),
            "feed": {
                "name": self.feed.name,
                "simulated": self.feed.simulated,
                "speed": getattr(self.feed, "speed", 1.0),
            },
            "model": getattr(self.model, "name", "") if self.model else "",
            "limits": asdict(limits) if limits else None,
            "limits_error": self.limits_error,
            "pending": pending,
            "timeframe": self.timeframe,
        }

    async def chart(self, symbol: str = "", limit: int = 240) -> dict[str, Any]:
        """Closed bars and the forming price for the cockpit's chart."""
        symbol = symbol or self.chart_symbol
        bars = await self.feed.bars(symbol, self.timeframe, limit)
        q = await self._quote(symbol)
        pos = self.broker.position(symbol)
        return {
            "symbol": symbol,
            "timeframe": self.timeframe,
            "bars": [[b.t, b.o, b.h, b.l, b.c] for b in bars],
            "price": q.price,
            "simulated": q.simulated,
            "entry": pos.avg_price if pos else None,
            "stop": pos.stop if pos else None,
            "target": pos.target if pos else None,
            "side": pos.side if pos else None,
        }

    async def state_text(self) -> str:
        """The account as a few plain lines, for the model. Numbers only from here."""
        snap = await self.snapshot()
        lines = [
            f"prices: {'SIMULATED' if snap['feed']['simulated'] else 'live'}; account: PAPER",
            f"equity {snap['equity']:.2f} USD; today {snap['day_pnl_pct']:+.2f}%; week {snap['week_pnl_pct']:+.2f}%; "
            f"drawdown {snap['drawdown_pct']:.1f}%; halted {snap['halted']}",
            f"coin on the chart: {base_of(snap['chart_symbol'])}; symbols: {', '.join(base_of(s) for s in snap['symbols'])}",
        ]
        if not snap["positions"]:
            lines.append("positions: none")
        for p in snap["positions"]:
            r_now = f"{p['r']:+.2f}R" if p["r"] is not None else "no R"
            lines.append(
                f"position: {p['side']} {p['qty']:g} {base_of(p['symbol'])} entry {p['avg_price']:.6g} "
                f"price {p['price']:.6g} stop {p['stop']} target {p['target']} pnl {p['pnl']:+.2f} USD ({r_now})"
            )
        limits = snap["limits"]
        if limits:
            lines.append(
                f"limits: risk per trade {limits['risk_per_trade_pct']}% (max {limits['max_risk_per_trade_pct']}%), "
                f"max position {limits['max_position_pct']}%, daily loss {limits['daily_loss_limit_pct']}%"
            )
        b = self.last_brief
        if b and b.setup:
            base = b.base
            history = (
                f"{base.n} past cases, {base.win_rate:.0%} reached {base.target_r:g}R first, avg {base.avg_r:+.2f}R"
                if base and base.enough
                else "too few past cases"
            )
            lines.append(
                f"last brief: {b.direction} {base_of(b.symbol)}, {b.setup.description}; {history}; against: {b.against}"
            )
        return "\n".join(lines)
