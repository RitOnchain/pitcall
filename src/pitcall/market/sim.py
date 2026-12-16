"""A simulated market for trying Pitcall with no network and no key.

THE PRICES ARE MADE UP. They are generated from a fixed seed and are not
market data, a forecast or a backtest of anything real. The cockpit and
every spoken reply say "simulated" while this feed is in use.

How it works: every symbol follows a random walk around a slow anchor, with
trending and choppy regimes, volatility that clusters, and a shared market
factor so coins move together (as real ones do). The walk is generated from
a fixed genesis date, one step every 15 minutes, so the same moment in time
always has the same price. Four steps make one hourly bar; the live price is
read between steps.

`speed` runs the simulated clock faster than the wall clock (60 means one
hourly bar per minute), so stops, targets and the co-pilot's nudges can be
seen in minutes instead of days.
"""

from __future__ import annotations

import math
import random
import time
from typing import Callable

from .base import TIMEFRAMES, Bar, FeedError, Quote, aggregate

GENESIS = 1767225600  # 2026-01-01T00:00:00Z
STEP = 900  # seconds per simulated step
STEPS_PER_BAR = 4
BAR = STEP * STEPS_PER_BAR
MIN_HISTORY_BARS = 3000

# symbol -> (anchor price, hourly volatility, loading on the market factor)
UNIVERSE: dict[str, tuple[float, float, float]] = {
    "BTC/USDT": (64000.0, 0.0062, 0.90),
    "ETH/USDT": (3100.0, 0.0078, 0.86),
    "SOL/USDT": (148.0, 0.0105, 0.80),
    "BNB/USDT": (590.0, 0.0066, 0.72),
    "XRP/USDT": (0.62, 0.0098, 0.66),
    "DOGE/USDT": (0.155, 0.0125, 0.70),
}


class SimFeed:
    name = "sim"
    simulated = True

    def __init__(
        self,
        seed: int = 7,
        speed: float = 60.0,
        wall: Callable[[], float] = time.time,
        start: float | None = None,
    ):
        """`start` is the simulated time at construction (default: the wall
        clock). Tests pass a fixed `start` and their own `wall`."""
        if speed <= 0:
            raise ValueError("speed must be positive")
        self.seed = seed
        self.speed = float(speed)
        self._wall = wall
        self._wall0 = wall()
        self._sim0 = float(start if start is not None else self._wall0)
        self._genesis = GENESIS
        # Keep enough history even right after a new year.
        while (self._sim0 - self._genesis) / BAR < MIN_HISTORY_BARS:
            self._genesis -= 365 * 86400
        self._steps: dict[str, list[float]] = {s: [] for s in UNIVERSE}  # price after each step
        self._state: dict | None = None

    # ---- clock ----
    def now(self) -> float:
        return self._sim0 + (self._wall() - self._wall0) * self.speed

    def symbols(self) -> list[str]:
        return list(UNIVERSE)

    # ---- generation ----
    def _init_state(self) -> dict:
        rng = random.Random(self.seed)
        return {
            "rng": rng,
            "regime": 0.0,  # market drift per step
            "regime_left": 0,
            "vol": 1.0,  # volatility multiplier shared by the market
            "log": {s: 0.0 for s in UNIVERSE},  # log price minus log anchor
            "drift": {s: 0.0 for s in UNIVERSE},  # slow anchor drift (log)
            "n": 0,
        }

    def _extend(self, n_steps: int) -> None:
        """Generate steps until `n_steps` exist for every symbol."""
        if self._state is None:
            self._state = self._init_state()
        st = self._state
        rng: random.Random = st["rng"]
        while st["n"] < n_steps:
            if st["regime_left"] <= 0:
                # A new regime: up-trend, down-trend or chop, for 2 to 12 days.
                kind = rng.random()
                st["regime"] = 0.0 if kind < 0.4 else (0.00016 if kind < 0.72 else -0.00016)
                st["regime_left"] = rng.randint(2 * 96, 12 * 96)
            st["regime_left"] -= 1
            # Volatility clusters: it wanders and is pulled back to 1.
            st["vol"] = min(2.6, max(0.5, st["vol"] + 0.03 * (1.0 - st["vol"]) + 0.055 * rng.gauss(0, 1)))
            market = rng.gauss(0, 1)
            for sym, (_, hourly_vol, beta) in UNIVERSE.items():
                sigma = hourly_vol / math.sqrt(STEPS_PER_BAR) * st["vol"]
                shock = beta * market + math.sqrt(1 - beta * beta) * rng.gauss(0, 1)
                # Pull back toward the anchor so prices stay in a sane range for years.
                pull = -0.0009 * st["log"][sym]
                st["log"][sym] += st["regime"] * beta + pull + sigma * shock
                st["drift"][sym] += 0.0000015
                anchor = UNIVERSE[sym][0]
                self._steps[sym].append(anchor * math.exp(st["drift"][sym] + st["log"][sym]))
            st["n"] += 1

    def _check(self, symbol: str) -> None:
        if symbol not in UNIVERSE:
            raise FeedError(f"the simulator has no {symbol}; it carries {', '.join(s.split('/')[0] for s in UNIVERSE)}")

    def _step_index(self, t: float) -> int:
        """Number of whole steps finished at time t."""
        return int((t - self._genesis) // STEP)

    # ---- feed ----
    async def bars(self, symbol: str, timeframe: str = "1h", limit: int = 500) -> list[Bar]:
        self._check(symbol)
        if timeframe not in TIMEFRAMES or TIMEFRAMES[timeframe] < BAR:
            raise FeedError(f"the simulator has 1h, 4h and 1d bars, not {timeframe!r}")
        factor = TIMEFRAMES[timeframe] // BAR
        done_bars = self._step_index(self.now()) // STEPS_PER_BAR  # closed hourly bars since genesis
        self._extend(done_bars * STEPS_PER_BAR)
        first = max(0, done_bars - (limit + 1) * factor)
        steps = self._steps[symbol]
        hourly: list[Bar] = []
        for i in range(first, done_bars):
            lo = i * STEPS_PER_BAR
            path = steps[lo : lo + STEPS_PER_BAR]
            open_ = steps[lo - 1] if lo > 0 else UNIVERSE[symbol][0]
            hourly.append(
                Bar(
                    t=self._genesis + i * BAR,
                    o=open_,
                    h=max(open_, *path),
                    l=min(open_, *path),
                    c=path[-1],
                    v=0.0,
                )
            )
        out = hourly if factor == 1 else aggregate(hourly, factor, TIMEFRAMES[timeframe])
        return out[-limit:]

    async def quote(self, symbol: str) -> Quote:
        self._check(symbol)
        t = self.now()
        k = self._step_index(t)
        self._extend(k + 1)
        steps = self._steps[symbol]
        prev = steps[k - 1] if k > 0 else UNIVERSE[symbol][0]
        frac = ((t - self._genesis) % STEP) / STEP
        return Quote(symbol=symbol, price=prev + (steps[k] - prev) * frac, t=t, simulated=True)
