"""The risk gate: allow, confirm or deny every order before it reaches the
paper account. Plain code, read from RISK_LIMITS.yaml. The model has no say.

Order of checks for an order that opens or adds to a position:

1. Deny rules. Any one refuses the order:
   halted, limits file invalid, symbol restricted or not allowed, stale
   price, stop on the wrong side or at an absurd distance, risk per trade,
   position size, gross and net exposure, number of positions, total open
   risk, and the daily loss limit.
2. Confirm rules. The order waits for the trader to say "confirm":
   a model wrote it (the trader's own words never needed a model), its size
   was given outright and is above `confirm_above_position_pct`, it repeats an order from the
   last few seconds, or the co-pilot raised `confirm_when_warnings` warnings.
3. Otherwise it is allowed.

Orders that only reduce risk (close, flatten, the kill switch) always pass:
a gate that can stop you getting out is worse than no gate.

Every check is returned, passed or not, so the cockpit shows the whole list.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .limits import Limits


@dataclass
class OrderIntent:
    """An order as proposed, before the gate has seen it."""

    id: str
    symbol: str
    side: str  # "buy" or "sell"
    qty: float
    price: float  # the reference price it was sized at
    stop: float | None = None
    target: float | None = None
    reduce_only: bool = False
    origin: str = "user"  # "user": the trader's own words; "model": a model wrote the line
    sized_by: str = "qty"  # "risk": sized from the risk budget; "qty" or "usd": the size was given
    rationale: str = ""


@dataclass
class AccountView:
    """What the gate needs to know about the account, as plain numbers."""

    equity: float
    gross_exposure: float
    net_exposure: float
    open_risk: float
    open_positions: int
    position_qty: float = 0.0  # signed size already held in this symbol
    position_avg: float = 0.0
    day_pnl_pct: float = 0.0
    week_pnl_pct: float = 0.0
    drawdown_pct: float = 0.0
    halted: bool = False
    halt_reason: str = ""


@dataclass
class Check:
    name: str
    ok: bool
    level: str  # "deny" or "confirm": what a failure means
    detail: str


@dataclass
class Verdict:
    action: str  # "allow", "confirm" or "deny"
    checks: list[Check] = field(default_factory=list)

    @property
    def reasons(self) -> list[str]:
        level = "deny" if self.action == "deny" else "confirm"
        return [c.detail for c in self.checks if not c.ok and c.level == level]


def _pct(part: float, whole: float) -> float:
    return part / whole * 100.0 if whole > 0 else float("inf")


def check_order(
    intent: OrderIntent,
    account: AccountView,
    limits: Limits | None,
    *,
    quote_age: float,
    warnings: int = 0,
    recent: list[tuple[float, str, str, float]] | None = None,
    now: float = 0.0,
    limits_error: str = "",
) -> Verdict:
    """`recent` is the (time, symbol, side, qty) of orders already accepted,
    for the duplicate check. `limits` is None when the limits file is broken
    (`limits_error` says why)."""
    checks: list[Check] = []

    def add(name: str, ok: bool, detail: str, level: str = "deny") -> None:
        checks.append(Check(name, bool(ok), level, detail))

    if intent.reduce_only:
        add("reduce_only", True, "reduces risk: always allowed")
        return Verdict("allow", checks)

    if limits is None:
        add("limits_file", False, f"the risk limits cannot be read, so nothing new trades: {limits_error}")
        return Verdict("deny", checks)

    sign = 1 if intent.side == "buy" else -1
    notional = intent.qty * intent.price
    eq = account.equity

    add(
        "halted",
        not account.halted,
        f"trading is halted ({account.halt_reason or 'kill switch'}); say resume to restart",
    )
    add("equity", eq > 0, "the account has no equity left")
    add(
        "restricted_symbols",
        intent.symbol not in limits.restricted_symbols,
        f"{intent.symbol} is on your restricted list",
    )
    add(
        "allowed_symbols",
        not limits.allowed_symbols or intent.symbol in limits.allowed_symbols,
        f"{intent.symbol} is not on your allowed list",
    )
    add(
        "stale_data_seconds",
        0 <= quote_age <= limits.stale_data_seconds,
        f"the price is {quote_age:.0f} seconds old (limit {limits.stale_data_seconds:g})",
    )
    add(
        "same_direction",
        account.position_qty == 0 or (account.position_qty > 0) == (sign > 0),
        f"you hold the opposite {intent.symbol} position; close it first",
    )

    # Stop sanity and risk per trade.
    if intent.stop is None:
        add("stop", False, "every new trade needs a stop")
    else:
        right_side = (intent.price - intent.stop) * sign > 0
        add("stop_side", right_side, "the stop is on the wrong side of the price")
        dist_pct = abs(intent.price - intent.stop) / intent.price * 100.0 if intent.price > 0 else 0.0
        add(
            "min_stop_distance_pct",
            dist_pct >= limits.min_stop_distance_pct,
            f"the stop is {dist_pct:.3g}% away, closer than the {limits.min_stop_distance_pct:g}% minimum",
        )
        add(
            "max_stop_distance_pct",
            dist_pct <= limits.max_stop_distance_pct,
            f"the stop is {dist_pct:.3g}% away, farther than the {limits.max_stop_distance_pct:g}% maximum",
        )
        risk = intent.qty * abs(intent.price - intent.stop)
        risk_pct = _pct(risk, eq)
        add(
            "max_risk_per_trade_pct",
            risk_pct <= limits.max_risk_per_trade_pct + 1e-9,
            f"this risks {risk_pct:.2f}% of the account (limit {limits.max_risk_per_trade_pct:g}%)",
        )
        total_risk_pct = _pct(account.open_risk + risk, eq)
        add(
            "max_open_risk_pct",
            total_risk_pct <= limits.max_open_risk_pct + 1e-9,
            f"open risk would be {total_risk_pct:.2f}% of the account (limit {limits.max_open_risk_pct:g}%)",
        )

    # Size and exposure.
    held = abs(account.position_qty) * intent.price
    pos_pct = _pct(held + notional, eq)
    add(
        "max_position_pct",
        pos_pct <= limits.max_position_pct + 1e-9,
        f"the position would be {pos_pct:.1f}% of the account (limit {limits.max_position_pct:g}%)",
    )
    gross_pct = _pct(account.gross_exposure + notional, eq)
    add(
        "max_gross_exposure_pct",
        gross_pct <= limits.max_gross_exposure_pct + 1e-9,
        f"total exposure would be {gross_pct:.1f}% of the account (limit {limits.max_gross_exposure_pct:g}%)",
    )
    net_pct = _pct(abs(account.net_exposure + sign * notional), eq)
    add(
        "max_net_exposure_pct",
        net_pct <= limits.max_net_exposure_pct + 1e-9,
        f"net exposure would be {net_pct:.1f}% of the account (limit {limits.max_net_exposure_pct:g}%)",
    )
    positions_after = account.open_positions + (1 if account.position_qty == 0 else 0)
    add(
        "max_open_positions",
        positions_after <= limits.max_open_positions,
        f"that would be {positions_after} open positions (limit {limits.max_open_positions})",
    )

    # The loss ladder.
    add(
        "daily_loss_limit_pct",
        account.day_pnl_pct > -limits.daily_loss_limit_pct,
        f"you are down {-account.day_pnl_pct:.2f}% today (limit {limits.daily_loss_limit_pct:g}%): "
        "no new entries until tomorrow",
    )
    add(
        "hard_drawdown_pct",
        account.drawdown_pct < limits.hard_drawdown_pct,
        f"the account is {account.drawdown_pct:.1f}% below its peak (limit {limits.hard_drawdown_pct:g}%)",
    )

    # Confirm rules.
    add(
        "origin",
        intent.origin == "user",
        "a model wrote this order from your words; say confirm to place it",
        level="confirm",
    )
    # A size worked out from the risk budget is already inside the limits; a
    # size someone typed or said may be a slip, so a big one asks first.
    add(
        "confirm_above_position_pct",
        intent.sized_by == "risk" or pos_pct <= limits.confirm_above_position_pct + 1e-9,
        f"this is a large order: {pos_pct:.1f}% of the account",
        level="confirm",
    )
    window = limits.duplicate_window_seconds
    repeat = any(
        now - t <= window and s == intent.symbol and side == intent.side and abs(q - intent.qty) <= 1e-9 * max(1.0, q)
        for t, s, side, q in (recent or [])
    )
    add(
        "duplicate_window_seconds",
        not repeat,
        f"the same order was placed less than {window:g} seconds ago",
        level="confirm",
    )
    add(
        "confirm_when_warnings",
        warnings < limits.confirm_when_warnings,
        f"the co-pilot raised {warnings} warnings on this trade",
        level="confirm",
    )

    if any(not c.ok and c.level == "deny" for c in checks):
        return Verdict("deny", checks)
    if any(not c.ok and c.level == "confirm" for c in checks):
        return Verdict("confirm", checks)
    return Verdict("allow", checks)


def size_multiplier(account: AccountView, limits: Limits) -> float:
    """The loss ladder's middle rung: after the weekly loss limit, new trades
    are sized at half."""
    return 0.5 if account.week_pnl_pct <= -limits.weekly_loss_limit_pct else 1.0


def must_kill(account: AccountView, limits: Limits) -> bool:
    """The top rung: the hard drawdown trips the kill switch."""
    return not account.halted and account.drawdown_pct >= limits.hard_drawdown_pct
