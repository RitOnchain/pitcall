"""Notes about your own trading, from your own journal.

Counted facts, not judgments: how many trades this hour, how long since the
last loss, how many losses in a row, and your record on this setup. They
come from the `fill` and `trade` lines of journal.jsonl on this computer and
go nowhere else.

Times are on the feed's clock, so on the simulator at 60x "an hour" is a
minute of real time.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .. import words

HOUR = 3600.0
TRADES_PER_HOUR = 3  # the next one would be the fourth
AFTER_LOSS_SECONDS = 900.0
AFTER_LOSS_WINDOW = 1800.0  # an entry this soon after a loss counts as "right after a loss"
STREAK = 3
MIN_OWN_RECORD = 3


@dataclass
class Flag:
    code: str
    text: str


@dataclass
class OwnRecord:
    setup: str
    n: int
    wins: int
    total_r: float


def after_loss_record(trades: list[dict[str, Any]]) -> tuple[int, float]:
    """(count, total R) of trades opened within AFTER_LOSS_WINDOW of a losing
    trade's close."""
    losses = [t["closed_t"] for t in trades if t.get("pnl", 0.0) < 0]
    n, total = 0, 0.0
    for t in trades:
        opened = t.get("opened_t", 0.0)
        if any(0 <= opened - closed <= AFTER_LOSS_WINDOW for closed in losses) and t.get("r") is not None:
            n += 1
            total += t["r"]
    return n, total


def behaviour_flags(
    entries: list[dict[str, Any]], trades: list[dict[str, Any]], now: float, setup: str = ""
) -> tuple[list[Flag], OwnRecord | None]:
    flags: list[Flag] = []
    recent = sum(1 for e in entries if 0 <= now - e.get("t", 0.0) <= HOUR)
    if recent >= TRADES_PER_HOUR:
        flags.append(Flag("overtrading", f"this would be your {words.ordinal(recent + 1)} trade in an hour"))
    if trades:
        last = trades[-1]
        since = now - last.get("closed_t", 0.0)
        if last.get("pnl", 0.0) < 0 and 0 <= since <= AFTER_LOSS_SECONDS:
            text = f"you took a loss {max(1, round(since / 60))} minutes ago"
            n, total = after_loss_record(trades)
            if n >= MIN_OWN_RECORD:
                text += f", and your {n} trades right after a loss made {words.r(total)} in total"
            flags.append(Flag("after_loss", text))
        streak = 0
        for t in reversed(trades):
            if t.get("pnl", 0.0) < 0:
                streak += 1
            else:
                break
        if streak >= STREAK:
            flags.append(Flag("losing_streak", f"that is {streak} losses in a row"))
    own = None
    if setup:
        mine = [t for t in trades if t.get("setup") == setup]
        if len(mine) >= MIN_OWN_RECORD:
            own = OwnRecord(
                setup=setup,
                n=len(mine),
                wins=sum(1 for t in mine if t.get("pnl", 0.0) > 0),
                total_r=sum(t["r"] for t in mine if t.get("r") is not None),
            )
    return flags, own
