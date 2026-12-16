"""Market data contract shared by every feed.

A feed returns closed bars (oldest first) and the latest price. Feeds never
place orders and need no key: Pitcall trades on its own paper account.

Adding a feed: implement `Feed` in `market/<name>.py` with
`create(config) -> Feed`, register it in `market/__init__.py`, and test it
with `httpx.MockTransport` (tests never touch the network).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# Seconds per bar for the timeframes Pitcall understands.
TIMEFRAMES: dict[str, int] = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


class FeedError(RuntimeError):
    """The feed could not answer (network, unknown symbol, bad reply)."""


@dataclass(frozen=True)
class Bar:
    t: int  # bar open time, epoch seconds (UTC)
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0


@dataclass(frozen=True)
class Quote:
    symbol: str
    price: float
    t: float  # epoch seconds on the feed's clock
    simulated: bool = False


@runtime_checkable
class Feed(Protocol):
    name: str
    simulated: bool

    def now(self) -> float:
        """The feed's clock, epoch seconds. A simulator may run faster than
        the wall clock; everything that keeps time (stale-data checks, daily
        loss limits, the journal) uses this clock."""
        ...

    def symbols(self) -> list[str]:
        """Symbols this feed is known to carry, e.g. ["BTC/USDT", ...]."""
        ...

    async def bars(self, symbol: str, timeframe: str = "1h", limit: int = 500) -> list[Bar]:
        """The last `limit` closed bars, oldest first. Never the forming bar."""
        ...

    async def quote(self, symbol: str) -> Quote: ...


def aggregate(bars: list[Bar], factor: int, seconds: int) -> list[Bar]:
    """Group bars into bars `factor` times longer, aligned to `seconds`
    boundaries. A group that is not complete (at either end) is dropped."""
    out: list[Bar] = []
    group: list[Bar] = []
    for b in bars:
        if group and b.t // seconds != group[0].t // seconds:
            if len(group) == factor:
                out.append(_merge(group, seconds))
            group = []
        group.append(b)
    if len(group) == factor:
        out.append(_merge(group, seconds))
    return out


def _merge(group: list[Bar], seconds: int) -> Bar:
    return Bar(
        t=group[0].t // seconds * seconds,
        o=group[0].o,
        h=max(b.h for b in group),
        l=min(b.l for b in group),
        c=group[-1].c,
        v=sum(b.v for b in group),
    )
