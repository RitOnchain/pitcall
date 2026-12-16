"""Watching open positions: the things the co-pilot says without being asked
while a trade is on.

Each nudge is given once per position (its code is remembered on the
position), so a price that hovers around a level does not repeat itself.

    one_r       up 1R and the stop still risks money: offer breakeven
    two_r       up 2R with no target set: offer to take some off
    near_stop   three quarters of the way to the stop
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import words
from ..broker.paper import Position
from ..market.symbols import spoken


@dataclass
class Nudge:
    code: str
    symbol: str
    text: str


def position_nudges(pos: Position, price: float) -> list[Nudge]:
    """New nudges for `pos` at `price`. Marks them as given on the position."""
    r_now = pos.r_now(price)
    if r_now is None:
        return []
    coin = spoken(pos.symbol).capitalize()
    out: list[Nudge] = []

    def give(code: str, text: str) -> None:
        if code not in pos.nudged:
            pos.nudged.append(code)
            out.append(Nudge(code, pos.symbol, text))

    stop_risks_money = pos.stop is not None and (pos.avg_price - pos.stop) * pos.sign > 0
    if r_now >= 1.0 and stop_risks_money:
        give("one_r", f"{coin} is up {r_now:.1f}R. Move the stop to breakeven? Say breakeven.")
    if r_now >= 2.0 and pos.target is None:
        give("two_r", f"{coin} is up {r_now:.1f}R with no target. Take some off, or trail the stop?")
    if r_now <= -0.75:
        give(
            "near_stop",
            f"{coin} is close to its stop at {words.price(pos.stop)}."
            if pos.stop
            else f"{coin} is down {-r_now:.1f}R.",
        )
    return out
