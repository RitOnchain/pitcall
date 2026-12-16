"""The brief: everything the co-pilot knows about a trade, built without
being asked.

You say "buy bitcoin". Before anything fills, the brief works out:

    size      from your risk budget and the stop distance (risk/sizing.py)
    stop      where you said, or `default_stop_atr` ATRs away
    setup     what kind of trade this is (copilot/setup.py)
    history   how that setup did before on this market, after costs
              (copilot/baserate.py)
    warnings  counter-trend, a setup that lost in the past sample, high
              volatility, a stretched price, overlap with what you already
              hold, and notes from your own journal (copilot/behavior.py)
    against   the single strongest reason not to take it

Every number here is computed from prices and your journal. A model never
writes one. The count of warnings goes to the risk gate, which asks you to
confirm when there are `confirm_when_warnings` or more.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .. import words
from ..broker.paper import Position
from ..market.base import Bar, Quote
from ..market.symbols import base_of
from ..risk.limits import Limits
from ..risk.sizing import Sizing, SizingError, size_trade
from .baserate import BaseRate, base_rate
from .behavior import OwnRecord, behaviour_flags
from .indicators import correlation, percentile_rank, returns
from .setup import WARMUP, Setup, classify_at, features

# A plan with a 2R target and a 1R stop on a market with no edge averages a
# little below zero after costs, so "lost in the past" means clearly below.
WEAK_HISTORY_R = -0.2
HIGH_VOL_RANK = 90.0
STRETCH_ATR = 3.0
OVERLAP_CORR = 0.7
VOL_HISTORY = 500
CORR_BARS = 200


class BriefError(ValueError):
    """The trade cannot be planned as asked (said plainly to the trader)."""


@dataclass
class TradeAsk:
    symbol: str
    direction: str  # long or short
    risk_pct: float | None = None
    qty: float | None = None
    notional: float | None = None
    stop: tuple[str, float] | None = None  # ("price", x), ("atr", n) or ("pct", p)
    target: tuple[str, float] | None = None  # ("price", x) or ("r", n)


@dataclass
class Warning:
    code: str
    text: str


@dataclass
class Overlap:
    symbol: str
    side: str
    corr: float


@dataclass
class Brief:
    symbol: str
    direction: str
    price: float
    simulated: bool
    timeframe: str
    stop: float
    stop_note: str
    target: float | None  # attached to the order, when you asked for one
    target_ref: float  # the reference level at default_target_r
    target_r: float
    sizing: Sizing
    notional_pct: float
    atr: float | None
    atr_pct: float | None
    setup: Setup | None
    base: BaseRate | None
    vol_rank: float | None
    stretch_atr: float | None
    overlaps: list[Overlap] = field(default_factory=list)
    own: OwnRecord | None = None
    warnings: list[Warning] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # shown, not counted as warnings
    against: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _resolve_stop(ask: TradeAsk, price: float, atr_now: float | None, limits: Limits) -> tuple[float, str]:
    sign = 1 if ask.direction == "long" else -1
    where = "below" if sign > 0 else "above"
    kind, value = ask.stop or ("atr", limits.default_stop_atr)
    if kind == "price":
        return value, "your level"
    if kind == "pct":
        return price * (1 - sign * value / 100.0), f"{words.pct(value)} {where}"
    if kind == "atr":
        if not atr_now or atr_now <= 0:
            raise BriefError("there is not enough price history for an ATR stop yet; say a stop price")
        return price - sign * value * atr_now, f"{value:g} ATR {where}"
    raise BriefError(f"unknown stop kind {kind!r}")


def build_brief(
    ask: TradeAsk,
    *,
    quote: Quote,
    bars: list[Bar],
    limits: Limits,
    equity: float,
    positions: dict[str, Position] | None = None,
    peers: dict[str, list[Bar]] | None = None,
    entries: list[dict[str, Any]] | None = None,
    trades: list[dict[str, Any]] | None = None,
    now: float = 0.0,
    multiplier: float = 1.0,
    timeframe: str = "1h",
) -> Brief:
    """`bars` are closed bars for the symbol; `peers` holds closed bars for
    the symbols of open positions (for the overlap check)."""
    if ask.direction not in ("long", "short"):
        raise BriefError("direction must be long or short")
    sign = 1 if ask.direction == "long" else -1
    price = quote.price
    f = features(bars) if bars else None
    i = len(bars) - 1
    atr_now = f.atr14[i] if f and i >= 0 else None

    stop, stop_note = _resolve_stop(ask, price, atr_now, limits)
    if stop <= 0:
        raise BriefError("that stop is at or below zero")
    if (price - stop) * sign <= 0:
        side = "below" if sign > 0 else "above"
        raise BriefError(f"a {ask.direction} needs its stop {side} the price ({words.price(price)})")
    try:
        sizing = size_trade(
            equity,
            price,
            stop,
            limits,
            risk_pct=ask.risk_pct,
            qty=ask.qty,
            notional=ask.notional,
            multiplier=multiplier,
        )
    except SizingError as exc:
        raise BriefError(str(exc)) from None
    dist = sizing.stop_distance

    target: float | None = None
    target_r = limits.default_target_r
    if ask.target:
        kind, value = ask.target
        if kind == "price":
            target = value
            if (target - price) * sign <= 0:
                side = "above" if sign > 0 else "below"
                raise BriefError(f"a {ask.direction} needs its target {side} the price ({words.price(price)})")
            target_r = abs(target - price) / dist
        else:
            target_r = value
            target = price + sign * value * dist
    target_ref = price + sign * limits.default_target_r * dist

    notes: list[str] = []
    warnings: list[Warning] = []
    if sizing.capped_by == "max_position_pct":
        notes.append(f"size cut to fit your {limits.max_position_pct:g}% position limit")
    elif sizing.capped_by == "weekly_loss_limit_pct":
        notes.append("size halved: the weekly loss limit has been reached")

    # Setup and its history.
    setup: Setup | None = None
    base: BaseRate | None = None
    if f and len(bars) >= WARMUP + 1:
        setup = classify_at(f, i, ask.direction)
    if setup and atr_now and atr_now > 0:
        stop_atr = min(10.0, max(0.5, dist / atr_now))
        base = base_rate(
            bars,
            setup.name,
            ask.direction,
            stop_atr=stop_atr,
            target_r=min(10.0, max(0.5, target_r)),
            fee_bps=limits.fee_bps,
            slippage_bps=limits.slippage_bps,
            feats=f,
        )
    if setup is None:
        notes.append("not enough price history to name the setup")
    elif setup.name == "counter-trend":
        warnings.append(Warning("counter_trend", f"it goes against the trend, which is {setup.trend}"))
    if base and base.enough and base.avg_r <= WEAK_HISTORY_R:
        warnings.append(
            Warning(
                "weak_history",
                f"this setup lost in the past sample: {base.avg_r:+.2f}R on average over {base.n} cases",
            )
        )

    # Volatility and stretch.
    vol_rank: float | None = None
    stretch: float | None = None
    atr_pct = atr_now / price * 100.0 if atr_now and price > 0 else None
    if f and atr_now:
        history = [a / c for a, c in zip(f.atr14[-VOL_HISTORY:], f.close[-VOL_HISTORY:]) if a and c > 0]
        vol_rank = percentile_rank(history, atr_now / f.close[i]) if f.close[i] > 0 else None
        if vol_rank is not None and vol_rank >= HIGH_VOL_RANK:
            warnings.append(
                Warning(
                    "high_vol",
                    f"volatility is in the top {max(1, round(100 - vol_rank))}% of the last {len(history)} bars",
                )
            )
        s20 = f.sma20[i]
        if s20:
            stretch = (price - s20) / atr_now * sign
            if stretch >= STRETCH_ATR:
                where = "above" if sign > 0 else "below"
                warnings.append(Warning("stretched", f"price is {stretch:.1f} ATR {where} its 20-bar average"))

    # Overlap with what is already held.
    overlaps: list[Overlap] = []
    mine = returns([b.c for b in bars[-CORR_BARS:]]) if bars else []
    for sym, pos in (positions or {}).items():
        if sym == ask.symbol or not peers or sym not in peers:
            continue
        corr = correlation(mine, returns([b.c for b in peers[sym][-CORR_BARS:]]))
        if corr is not None and corr * pos.sign * sign >= OVERLAP_CORR:
            overlaps.append(Overlap(sym, pos.side, corr))
    if overlaps:
        o = max(overlaps, key=lambda x: abs(x.corr))
        warnings.append(
            Warning(
                "overlap",
                f"it moves with your {base_of(o.symbol)} {o.side} (correlation {o.corr:.2f}), so this adds to the same bet",
            )
        )

    # Your own record.
    flags, own = behaviour_flags(entries or [], trades or [], now, setup.name if setup else "")
    warnings.extend(Warning(fl.code, fl.text) for fl in flags)

    brief = Brief(
        symbol=ask.symbol,
        direction=ask.direction,
        price=price,
        simulated=quote.simulated,
        timeframe=timeframe,
        stop=stop,
        stop_note=stop_note,
        target=target,
        target_ref=target_ref,
        target_r=target_r,
        sizing=sizing,
        notional_pct=sizing.notional / equity * 100.0,
        atr=atr_now,
        atr_pct=atr_pct,
        setup=setup,
        base=base,
        vol_rank=vol_rank,
        stretch_atr=stretch,
        overlaps=overlaps,
        own=own,
        warnings=warnings,
        notes=notes,
    )
    brief.against = case_against(brief)
    return brief


# Strongest first: what you are doing to yourself, then what the chart says.
_AGAINST_ORDER = (
    "after_loss",
    "losing_streak",
    "overtrading",
    "counter_trend",
    "weak_history",
    "overlap",
    "high_vol",
    "stretched",
)


def case_against(brief: Brief) -> str:
    """One line: the strongest reason not to take the trade."""
    by_code = {w.code: w.text for w in brief.warnings}
    for code in _AGAINST_ORDER:
        if code in by_code:
            return by_code[code]
    base = brief.base
    if base and base.enough:
        return f"{base.stop_rate:.0%} of past cases hit the stop first"
    return "nothing stands out; the stop is the plan"
