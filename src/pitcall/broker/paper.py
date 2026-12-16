"""The paper account: positions, cash, stops and targets. No real money moves.

Plain, deterministic code. Nothing here asks a model anything: sizes and
prices arrive as numbers, and profit and loss is arithmetic.

Model:
- One position per symbol, long (qty > 0) or short (qty < 0).
- Market orders fill at the given price moved against you by `slippage_bps`,
  and pay `fee_bps` of the notional.
- cash and equity: a buy takes qty * price + fee from cash, a sell adds
  qty * price - fee. Equity is cash plus the marked value of every position
  (a short has a negative value), so equity always equals starting equity
  plus realized and unrealized profit minus fees. tests/test_paper.py checks
  that identity after every step.
- A stop fills at the stop or at the price that crossed it, whichever is
  worse. A target fills at the target price.
- Every order carries a client id; the same id never fills twice.

The account is saved after every change (account.json, readable only by you).
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

EPS = 1e-12


class OrderError(ValueError):
    """The order makes no sense for this account (not a risk decision)."""


@dataclass
class Position:
    symbol: str
    qty: float  # signed: long > 0, short < 0
    avg_price: float
    stop: float | None = None
    target: float | None = None
    opened_t: float = 0.0
    trade_id: str = ""
    r_basis: float = 0.0  # entry-to-stop distance when the trade was sized (price units); 0 = no stop
    realized: float = 0.0  # profit already banked by partial closes, after fees
    fees: float = 0.0
    entry_qty: float = 0.0  # largest size held, for the trade record
    setup: str = ""
    nudged: list[str] = field(default_factory=list)  # co-pilot nudges already given

    @property
    def side(self) -> str:
        return "long" if self.qty > 0 else "short"

    @property
    def sign(self) -> int:
        return 1 if self.qty > 0 else -1

    def unrealized(self, price: float) -> float:
        return (price - self.avg_price) * self.qty

    def r_now(self, price: float) -> float | None:
        """Open profit in units of the risk taken at entry (1R = the stop distance)."""
        if self.r_basis <= 0:
            return None
        return (price - self.avg_price) * self.sign / self.r_basis

    def risk_at_stop(self) -> float:
        """What this position loses if the stop fills at its price (0 once the stop locks in a profit)."""
        if self.stop is None:
            return 0.0
        return max(0.0, (self.avg_price - self.stop) * self.qty)


@dataclass
class Fill:
    id: str
    client_id: str
    t: float
    symbol: str
    side: str  # "buy" or "sell"
    qty: float
    price: float
    fee: float
    reason: str  # market, close, stop, target, flatten, halt


@dataclass
class Trade:
    """A finished round trip, written to the journal when a position is flat again."""

    id: str
    symbol: str
    side: str  # long or short
    qty: float
    entry: float
    exit: float
    pnl: float  # after fees
    fees: float
    r: float | None  # pnl in units of the risk taken at entry
    opened_t: float
    closed_t: float
    exit_reason: str
    setup: str


@dataclass
class Account:
    starting_equity: float = 10000.0
    cash: float = 10000.0
    positions: dict[str, Position] = field(default_factory=dict)
    realized: float = 0.0  # all closed profit and loss, after fees
    fees: float = 0.0
    peak_equity: float = 10000.0
    day: str = ""  # UTC date the day marks belong to
    day_start_equity: float = 10000.0
    week: str = ""  # ISO year-week
    week_start_equity: float = 10000.0
    halted: bool = False
    halt_reason: str = ""
    halt_t: float = 0.0
    seen_client_ids: list[str] = field(default_factory=list)


class PaperBroker:
    def __init__(
        self,
        path: str | Path | None = None,
        starting_equity: float = 10000.0,
        fee_bps: float = 10.0,
        slippage_bps: float = 5.0,
    ):
        self.path = Path(path) if path else None
        self.fee_rate = fee_bps / 10000.0
        self.slip = slippage_bps / 10000.0
        self.account = self._load() or Account(
            starting_equity=starting_equity,
            cash=starting_equity,
            peak_equity=starting_equity,
            day_start_equity=starting_equity,
            week_start_equity=starting_equity,
        )

    # ---- persistence ----
    def _load(self) -> Account | None:
        if not self.path or not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            positions = {s: Position(**p) for s, p in data.pop("positions", {}).items()}
            return Account(**data, positions=positions)
        except (OSError, ValueError, TypeError) as exc:
            raise OrderError(
                f"the paper account file {self.path} cannot be read ({type(exc).__name__}). "
                "Fix or remove it, or run: pitcall reset"
            ) from None

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(asdict(self.account), fh, indent=1)
        os.replace(tmp, self.path)

    # ---- reading ----
    def position(self, symbol: str) -> Position | None:
        return self.account.positions.get(symbol)

    def equity(self, prices: dict[str, float]) -> float:
        """Cash plus the marked value of every position. A position with no
        price in `prices` is marked at its entry."""
        a = self.account
        return a.cash + sum(p.qty * prices.get(s, p.avg_price) for s, p in a.positions.items())

    def gross_exposure(self, prices: dict[str, float]) -> float:
        return sum(abs(p.qty) * prices.get(s, p.avg_price) for s, p in self.account.positions.items())

    def net_exposure(self, prices: dict[str, float]) -> float:
        return sum(p.qty * prices.get(s, p.avg_price) for s, p in self.account.positions.items())

    def open_risk(self) -> float:
        return sum(p.risk_at_stop() for p in self.account.positions.values())

    # ---- orders ----
    def market(
        self,
        symbol: str,
        side: str,
        qty: float,
        price: float,
        t: float,
        *,
        client_id: str = "",
        reason: str = "market",
        stop: float | None = None,
        target: float | None = None,
        setup: str = "",
        exact_price: bool = False,
    ) -> tuple[Fill, Trade | None]:
        """Fill a market order. Returns the fill and, when it closed the
        position, the finished trade. `exact_price` skips slippage (a target
        is a resting order that fills at its own price)."""
        if side not in ("buy", "sell"):
            raise OrderError(f"side must be buy or sell, got {side!r}")
        if not (qty > 0) or not (price > 0):
            raise OrderError("quantity and price must be positive")
        a = self.account
        client_id = client_id or uuid.uuid4().hex
        if client_id in a.seen_client_ids:
            raise OrderError(f"order {client_id} was already filled")
        sign = 1 if side == "buy" else -1
        pos = a.positions.get(symbol)
        if pos and pos.sign != sign and qty > abs(pos.qty) + EPS:
            raise OrderError(f"that would flip the {symbol} position; close it first")
        fill_price = price if exact_price else price * (1 + sign * self.slip)
        fee = qty * fill_price * self.fee_rate
        a.cash -= sign * qty * fill_price + fee
        a.fees += fee
        fill = Fill(uuid.uuid4().hex[:12], client_id, t, symbol, side, qty, fill_price, fee, reason)
        trade: Trade | None = None
        if pos is None or pos.sign == sign:
            # Open, or add to, a position.
            if pos is None:
                pos = Position(symbol=symbol, qty=0.0, avg_price=0.0, opened_t=t, trade_id=uuid.uuid4().hex[:12])
                a.positions[symbol] = pos
            total = abs(pos.qty) + qty
            pos.avg_price = (pos.avg_price * abs(pos.qty) + fill_price * qty) / total
            pos.qty = sign * total
            pos.entry_qty = max(pos.entry_qty, total)
            pos.fees += fee
            pos.realized -= fee
            if stop is not None:
                pos.stop = stop
                pos.r_basis = abs(pos.avg_price - stop)
                pos.nudged = []
            if target is not None:
                pos.target = target
            if setup:
                pos.setup = setup
        else:
            # Reduce or close.
            held = pos.sign  # read before the size changes: a flat position has no side
            banked = (fill_price - pos.avg_price) * qty * held - fee
            pos.realized += banked
            pos.fees += fee
            pos.qty -= held * qty
            if abs(pos.qty) <= EPS:
                risk = pos.r_basis * pos.entry_qty
                trade = Trade(
                    id=pos.trade_id,
                    symbol=symbol,
                    side="long" if held > 0 else "short",
                    qty=pos.entry_qty,
                    entry=pos.avg_price,
                    exit=fill_price,
                    pnl=pos.realized,
                    fees=pos.fees,
                    r=(pos.realized / risk) if risk > 0 else None,
                    opened_t=pos.opened_t,
                    closed_t=t,
                    exit_reason=reason,
                    setup=pos.setup,
                )
                a.realized += pos.realized
                del a.positions[symbol]
        a.seen_client_ids.append(client_id)
        del a.seen_client_ids[:-500]
        self.save()
        return fill, trade

    def close(
        self, symbol: str, price: float, t: float, *, fraction: float = 1.0, reason: str = "close", client_id: str = ""
    ):
        pos = self.account.positions.get(symbol)
        if pos is None:
            raise OrderError(f"no open {symbol} position")
        if not 0 < fraction <= 1:
            raise OrderError("fraction must be between 0 and 1")
        qty = abs(pos.qty) if fraction >= 1 - 1e-9 else abs(pos.qty) * fraction
        return self.market(symbol, "sell" if pos.sign > 0 else "buy", qty, price, t, client_id=client_id, reason=reason)

    def set_stop(self, symbol: str, stop: float | None) -> None:
        pos = self.account.positions.get(symbol)
        if pos is None:
            raise OrderError(f"no open {symbol} position")
        pos.stop = stop
        self.save()

    def set_target(self, symbol: str, target: float | None) -> None:
        pos = self.account.positions.get(symbol)
        if pos is None:
            raise OrderError(f"no open {symbol} position")
        pos.target = target
        self.save()

    def on_price(self, symbol: str, price: float, t: float) -> list[tuple[Fill, Trade | None]]:
        """Fill the stop or target of `symbol` if `price` reached it."""
        pos = self.account.positions.get(symbol)
        if pos is None:
            return []
        if pos.stop is not None and (price - pos.stop) * pos.sign <= 0:
            # A gap through the stop fills at the worse price.
            worse = min(price, pos.stop) if pos.sign > 0 else max(price, pos.stop)
            return [self.close(symbol, worse, t, reason="stop")]
        if pos.target is not None and (price - pos.target) * pos.sign >= 0:
            side = "sell" if pos.sign > 0 else "buy"
            return [self.market(symbol, side, abs(pos.qty), pos.target, t, reason="target", exact_price=True)]
        return []

    # ---- marks used by the loss ladder ----
    def roll_marks(self, t: float, equity: float) -> None:
        """Start a new day or week when the feed's clock crosses into one, and
        track the equity peak."""
        import datetime as dt

        now = dt.datetime.fromtimestamp(t, dt.timezone.utc)
        day = now.strftime("%Y-%m-%d")
        iso = now.isocalendar()
        week = f"{iso[0]}-W{iso[1]:02d}"
        a = self.account
        changed = False
        if a.day != day:
            a.day, a.day_start_equity, changed = day, equity, True
        if a.week != week:
            a.week, a.week_start_equity, changed = week, equity, True
        if equity > a.peak_equity:
            a.peak_equity, changed = equity, True
        if changed:
            self.save()

    def halt(self, reason: str, t: float) -> None:
        a = self.account
        a.halted, a.halt_reason, a.halt_t = True, reason, t
        self.save()

    def resume(self, equity: float) -> None:
        """Clear the halt. The drawdown peak restarts from today's equity, or
        the hard-drawdown rule would halt again at once."""
        a = self.account
        a.halted, a.halt_reason, a.halt_t = False, "", 0.0
        a.peak_equity = equity
        self.save()
