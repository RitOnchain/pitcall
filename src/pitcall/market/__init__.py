"""Feed registry: "sim", "binance" or "auto"."""

from __future__ import annotations

from .base import TIMEFRAMES, Bar, Feed, FeedError, Quote
from .binance import BinanceFeed
from .sim import SimFeed

__all__ = ["Bar", "Feed", "FeedError", "Quote", "TIMEFRAMES", "SimFeed", "BinanceFeed", "make_feed", "FEEDS"]

FEEDS = ("auto", "sim", "binance")


async def make_feed(name: str = "auto", sim_speed: float = 60.0) -> tuple[Feed, str]:
    """The feed and a plain-words note about what was chosen.

    "auto" tries live public prices once and falls back to the simulator, so
    the first run works with no network."""
    name = (name or "auto").strip().lower()
    if name == "sim":
        return SimFeed(speed=sim_speed), f"Simulated market, {sim_speed:g}x speed. Prices are made up."
    if name == "binance":
        return BinanceFeed(), "Live public prices from Binance. Trades are on paper."
    if name != "auto":
        raise ValueError(f"unknown feed {name!r}; use one of {', '.join(FEEDS)}")
    live = BinanceFeed()
    try:
        await live.quote("BTC/USDT")
    except FeedError as exc:
        return (
            SimFeed(speed=sim_speed),
            f"Live prices are not reachable ({exc}), so this is the simulated market at {sim_speed:g}x speed. "
            "Prices are made up.",
        )
    return live, "Live public prices from Binance. Trades are on paper."
