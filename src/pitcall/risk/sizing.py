"""Position sizing. Arithmetic only; a model never produces these numbers.

Risk-based size: you say how much of the account you are willing to lose if
the stop is hit, and the quantity follows:

    quantity = equity * risk_pct / 100 / |entry - stop|

Then the caps: the size is cut to fit `max_position_pct`, and halved when
the weekly loss limit has been reached (`multiplier` from the loss ladder).
Every step is written to `log` so the cockpit can show the working.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .limits import Limits


class SizingError(ValueError):
    pass


@dataclass
class Sizing:
    qty: float
    notional: float
    risk_usd: float  # loss if the stop fills at its price, before fees and slippage
    risk_pct: float  # the same as a share of equity
    stop_distance: float
    capped_by: str = ""  # "" or the name of the limit that cut the size
    log: list[str] = field(default_factory=list)


def round_qty(qty: float, price: float) -> float:
    """Round down to a sensible number of decimals for the price, so a
    quantity reads well aloud: more decimals for expensive coins."""
    if qty <= 0:
        return 0.0
    if price >= 10000:
        places = 5
    elif price >= 100:
        places = 4
    elif price >= 1:
        places = 2
    else:
        places = 0
    factor = 10**places
    return math.floor(qty * factor + 1e-9) / factor


def size_trade(
    equity: float,
    entry: float,
    stop: float,
    limits: Limits,
    *,
    risk_pct: float | None = None,
    qty: float | None = None,
    notional: float | None = None,
    multiplier: float = 1.0,
) -> Sizing:
    """Size a trade from, in order of preference: an explicit `qty`, an
    explicit `notional` in USD, or a `risk_pct` (default from the limits)."""
    if not (equity > 0):
        raise SizingError("the account has no equity left")
    if not (entry > 0) or not (stop > 0):
        raise SizingError("entry and stop must be positive prices")
    distance = abs(entry - stop)
    if distance <= 0:
        raise SizingError("the stop is at the entry price")
    log: list[str] = []
    capped = ""
    if qty is not None:
        q = qty
        log.append(f"quantity as asked: {q:g}")
    elif notional is not None:
        q = notional / entry
        log.append(f"${notional:,.2f} / {entry:,.6g} = {q:.6g}")
    else:
        pct = limits.risk_per_trade_pct if risk_pct is None else risk_pct
        budget = equity * pct / 100.0
        q = budget / distance
        log.append(f"risk {pct:g}% of ${equity:,.2f} = ${budget:,.2f}")
        log.append(f"${budget:,.2f} / stop distance {distance:,.6g} = {q:.6g}")
        if multiplier != 1.0:
            q *= multiplier
            log.append(f"weekly loss limit reached: size x {multiplier:g} = {q:.6g}")
            capped = "weekly_loss_limit_pct"
        cap_qty = equity * limits.max_position_pct / 100.0 / entry
        if q > cap_qty:
            q = cap_qty
            capped = "max_position_pct"
            log.append(f"cut to max_position_pct {limits.max_position_pct:g}% of equity = {q:.6g}")
    q = round_qty(q, entry)
    if q <= 0:
        raise SizingError("the size rounds to zero; the stop is too far away for this risk")
    risk_usd = q * distance
    return Sizing(
        qty=q,
        notional=q * entry,
        risk_usd=risk_usd,
        risk_pct=risk_usd / equity * 100.0,
        stop_distance=distance,
        capped_by=capped,
        log=log,
    )
