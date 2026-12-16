"""Name the setup: what kind of trade is this, in plain words?

Rules, not a model, so the same chart always gets the same name and the
name can be counted in history (copilot/baserate.py). For a bar i, using
bars 0..i only:

    trend     up   when close > SMA200 and SMA50 > SMA200
              down when close < SMA200 and SMA50 < SMA200
              else sideways

    for a LONG                                for a SHORT
    breakout       close above the highest    breakdown      close below the lowest
                   high of the prior 20 bars                 low of the prior 20 bars
    pullback       trend up, close at or      rally          trend down, close at or
                   below SMA20                               above SMA20
    trend          trend up, close above      trend          trend down, close below
                   SMA20                                     SMA20
    counter-trend  trend down                 counter-trend  trend up
    range          sideways                   range          sideways

The first rule that matches wins, top to bottom. These are deliberately
simple and well known. A contributor adding a setup adds a rule here and it
is counted in history automatically.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..market.base import Bar
from .indicators import atr, prior_high, prior_low, sma

WARMUP = 200  # bars needed before a setup can be named (SMA200)
LOOKBACK = 20

DESCRIPTIONS = {
    ("long", "breakout"): "breakout above the 20-bar high",
    ("long", "pullback"): "pullback in an uptrend",
    ("long", "trend"): "trend continuation in an uptrend",
    ("long", "counter-trend"): "buying into a downtrend",
    ("long", "range"): "no clear trend",
    ("short", "breakdown"): "breakdown below the 20-bar low",
    ("short", "rally"): "rally in a downtrend",
    ("short", "trend"): "trend continuation in a downtrend",
    ("short", "counter-trend"): "shorting an uptrend",
    ("short", "range"): "no clear trend",
}


@dataclass
class Features:
    """Indicator columns, one value per bar, computed once."""

    close: list[float]
    sma20: list[float | None]
    sma50: list[float | None]
    sma200: list[float | None]
    atr14: list[float | None]
    hi20: list[float | None]
    lo20: list[float | None]


@dataclass(frozen=True)
class Setup:
    name: str
    direction: str  # long or short
    trend: str  # up, down or sideways
    with_trend: bool
    description: str


def features(bars: list[Bar]) -> Features:
    close = [b.c for b in bars]
    return Features(
        close=close,
        sma20=sma(close, 20),
        sma50=sma(close, 50),
        sma200=sma(close, 200),
        atr14=atr(bars, 14),
        hi20=prior_high(bars, LOOKBACK),
        lo20=prior_low(bars, LOOKBACK),
    )


def trend_at(f: Features, i: int) -> str | None:
    c, s50, s200 = f.close[i], f.sma50[i], f.sma200[i]
    if s50 is None or s200 is None:
        return None
    if c > s200 and s50 > s200:
        return "up"
    if c < s200 and s50 < s200:
        return "down"
    return "sideways"


def classify_at(f: Features, i: int, direction: str) -> Setup | None:
    """The setup at bar i for a trade in `direction`, or None during warm-up."""
    if direction not in ("long", "short"):
        raise ValueError("direction must be long or short")
    trend = trend_at(f, i)
    s20, hi, lo = f.sma20[i], f.hi20[i], f.lo20[i]
    if trend is None or s20 is None or hi is None or lo is None:
        return None
    c = f.close[i]
    if direction == "long":
        if c > hi:
            name = "breakout"
        elif trend == "up":
            name = "pullback" if c <= s20 else "trend"
        elif trend == "down":
            name = "counter-trend"
        else:
            name = "range"
        with_trend = trend == "up"
    else:
        if c < lo:
            name = "breakdown"
        elif trend == "down":
            name = "rally" if c >= s20 else "trend"
        elif trend == "up":
            name = "counter-trend"
        else:
            name = "range"
        with_trend = trend == "down"
    return Setup(name, direction, trend, with_trend, DESCRIPTIONS[(direction, name)])


def classify(bars: list[Bar], direction: str) -> Setup | None:
    """The setup on the last closed bar."""
    if len(bars) < WARMUP + 1:
        return None
    return classify_at(features(bars), len(bars) - 1, direction)
