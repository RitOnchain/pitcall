"""Indicators as plain lists, one value per bar.

Every function is causal: the value at index i uses bars 0..i only, never a
later bar. tests/test_copilot.py proves it by changing the future and
checking the past stays the same. A value that cannot be computed yet (not
enough bars) is None.
"""

from __future__ import annotations

import math

from ..market.base import Bar


def sma(values: list[float], n: int) -> list[float | None]:
    """Simple moving average of the last n values, including the current one."""
    out: list[float | None] = [None] * len(values)
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def true_range(bars: list[Bar]) -> list[float]:
    out: list[float] = []
    for i, b in enumerate(bars):
        if i == 0:
            out.append(b.h - b.l)
        else:
            pc = bars[i - 1].c
            out.append(max(b.h - b.l, abs(b.h - pc), abs(b.l - pc)))
    return out


def atr(bars: list[Bar], n: int = 14) -> list[float | None]:
    """Average true range: the simple mean of the last n true ranges."""
    return sma(true_range(bars), n)


def prior_high(bars: list[Bar], n: int) -> list[float | None]:
    """Highest high of the n bars BEFORE each bar (the bar itself excluded)."""
    out: list[float | None] = [None] * len(bars)
    for i in range(n, len(bars)):
        out[i] = max(b.h for b in bars[i - n : i])
    return out


def prior_low(bars: list[Bar], n: int) -> list[float | None]:
    """Lowest low of the n bars BEFORE each bar (the bar itself excluded)."""
    out: list[float | None] = [None] * len(bars)
    for i in range(n, len(bars)):
        out[i] = min(b.l for b in bars[i - n : i])
    return out


def returns(closes: list[float]) -> list[float]:
    return [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes)) if closes[i - 1] > 0]


def correlation(a: list[float], b: list[float]) -> float | None:
    """Pearson correlation of the last len(min) values of two return series."""
    n = min(len(a), len(b))
    if n < 20:
        return None
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def percentile_rank(history: list[float], value: float) -> float | None:
    """Share of `history` at or below `value`, 0..100."""
    if len(history) < 20:
        return None
    return 100.0 * sum(1 for h in history if h <= value) / len(history)
