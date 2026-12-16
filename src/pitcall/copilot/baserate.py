"""Base rates: how did this setup do before, on this market, after costs?

An event study, not a forecast. For every past bar where the same setup had
the same name in the same direction, a trade is replayed with the same plan
you are about to use:

    enter at the OPEN of the next bar (never the bar that gave the signal)
    stop     `stop_atr` average true ranges away
    target   `target_r` times the stop distance
    exit     at the stop, at the target, or at the close after `horizon` bars

Rules that keep the number honest:

- No look-ahead. The setup at bar i is named from bars 0..i, and the entry
  is the next bar's open. tests/test_copilot.py changes the future and
  checks that no past result moves.
- Pessimistic bars. If one bar touches both the stop and the target, it
  counts as the stop. A bar that opens beyond the stop fills at the open.
- Costs. Fees and slippage for the entry and the exit are subtracted.
- No overlap. After a trade starts, the next one can only start once it has
  exited, so one long move is not counted many times.
- Small samples are labelled, not hidden: fewer than `MIN_SAMPLE` cases is
  reported as too few to mean anything.

The result describes the past on the bars the feed returned. It is not a
prediction, and on the simulated feed it describes made-up prices.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..market.base import Bar
from .setup import WARMUP, Features, classify_at, features

MIN_SAMPLE = 20
HORIZON = 72  # bars a replayed trade may stay open


@dataclass
class BaseRate:
    setup: str
    direction: str
    n: int  # past cases
    wins: int  # reached the target before the stop
    losses: int  # hit the stop first
    timeouts: int  # neither within the horizon; closed at the market
    avg_r: float  # average result in R, after costs
    target_r: float
    stop_atr: float
    bars: int  # bars scanned
    enough: bool
    tally: str = ""  # one letter per case in order: T target, S stop, O timed out

    @property
    def win_rate(self) -> float:
        return self.wins / self.n if self.n else 0.0

    @property
    def stop_rate(self) -> float:
        return self.losses / self.n if self.n else 0.0


def replay_trade(
    bars: list[Bar], i: int, direction: str, stop_dist: float, target_r: float, cost_rate: float, horizon: int
) -> tuple[float, str, int] | None:
    """Replay one trade whose signal was bar i. Returns (R after costs,
    outcome, index of the exit bar), or None when there is no next bar."""
    if i + 1 >= len(bars) or stop_dist <= 0:
        return None
    sign = 1 if direction == "long" else -1
    entry = bars[i + 1].o
    stop = entry - sign * stop_dist
    target = entry + sign * stop_dist * target_r
    cost_r = 2 * cost_rate * entry / stop_dist  # entry and exit, in R
    last = min(len(bars) - 1, i + horizon)
    for j in range(i + 1, last + 1):
        b = bars[j]
        if sign > 0:
            if b.o <= stop:  # opened beyond the stop
                return (b.o - entry) / stop_dist - cost_r, "stop", j
            if b.l <= stop:  # stop first, even if the target was touched too
                return -1.0 - cost_r, "stop", j
            if b.h >= target:
                return target_r - cost_r, "target", j
        else:
            if b.o >= stop:
                return (entry - b.o) / stop_dist - cost_r, "stop", j
            if b.h >= stop:
                return -1.0 - cost_r, "stop", j
            if b.l <= target:
                return target_r - cost_r, "target", j
    return (bars[last].c - entry) * sign / stop_dist - cost_r, "timeout", last


def cases(
    bars: list[Bar],
    setup_name: str,
    direction: str,
    *,
    stop_atr: float = 2.0,
    target_r: float = 2.0,
    fee_bps: float = 10.0,
    slippage_bps: float = 5.0,
    horizon: int = HORIZON,
    feats: Features | None = None,
) -> list[tuple[int, float, str]]:
    """Every past case as (signal bar index, R after costs, outcome).

    Only signals with `horizon` later bars are counted: a case in the last
    few bars has no outcome yet, and counting just the ones that resolved
    early would tilt the result."""
    f = feats or features(bars)
    cost_rate = (fee_bps + slippage_bps) / 10000.0
    out: list[tuple[int, float, str]] = []
    i = WARMUP
    while i + horizon < len(bars):
        s = classify_at(f, i, direction)
        a = f.atr14[i]
        if s is None or s.name != setup_name or not a or a <= 0:
            i += 1
            continue
        got = replay_trade(bars, i, direction, stop_atr * a, target_r, cost_rate, horizon)
        if got is None:
            break
        r, outcome, exit_i = got
        out.append((i, r, outcome))
        i = exit_i + 1  # no overlapping trades
    return out


def base_rate(
    bars: list[Bar],
    setup_name: str,
    direction: str,
    *,
    stop_atr: float = 2.0,
    target_r: float = 2.0,
    fee_bps: float = 10.0,
    slippage_bps: float = 5.0,
    horizon: int = HORIZON,
    feats: Features | None = None,
) -> BaseRate:
    """Count every past case of `setup_name` in `bars` and summarise it."""
    found = cases(
        bars,
        setup_name,
        direction,
        stop_atr=stop_atr,
        target_r=target_r,
        fee_bps=fee_bps,
        slippage_bps=slippage_bps,
        horizon=horizon,
        feats=feats,
    )
    n = len(found)
    return BaseRate(
        setup=setup_name,
        direction=direction,
        n=n,
        wins=sum(1 for _, _, o in found if o == "target"),
        losses=sum(1 for _, _, o in found if o == "stop"),
        timeouts=sum(1 for _, _, o in found if o == "timeout"),
        avg_r=sum(r for _, r, _ in found) / n if n else 0.0,
        target_r=target_r,
        stop_atr=stop_atr,
        bars=len(bars),
        enough=n >= MIN_SAMPLE,
        tally="".join({"target": "T", "stop": "S", "timeout": "O"}[o] for _, _, o in found),
    )
