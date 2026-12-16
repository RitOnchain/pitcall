"""What the co-pilot says out loud. Short sentences built from the brief.

Templates, not a model: every number spoken is the number that was computed,
and the same brief always reads the same way. Spoken replies are capped at a
few sentences; the cockpit shows the full brief.
"""

from __future__ import annotations

from .. import words
from ..broker.paper import Fill, Trade
from ..market.symbols import spoken
from ..risk.gate import Verdict
from .brief import Brief


def _history(brief: Brief) -> str:
    base = brief.base
    if not brief.setup:
        return ""
    lead = brief.setup.description.capitalize() + "."
    if not base or base.n == 0:
        return f"{lead} No past cases to compare."
    if not base.enough:
        return f"{lead} Only {words.plural(base.n, 'past case')}, too few to mean anything."
    return (
        f"{lead} In {base.n} past cases, {base.win_rate:.0%} reached {base.target_r:g}R before the stop, "
        f"averaging {base.avg_r:+.2f}R after costs."
    )


def _plan(brief: Brief) -> str:
    s = brief.sizing
    text = (
        f"{words.qty(s.qty)} {spoken(brief.symbol)} at {words.price(brief.price)}, about {words.usd(s.notional)}. "
        f"Risk {words.pct(round(s.risk_pct, 2))} of the account, {words.usd(s.risk_usd)}, stop {words.price(brief.stop)}"
    )
    if brief.target is not None:
        text += f", target {words.price(brief.target)}"
    return text + "."


def say_brief(brief: Brief) -> str:
    """For "brief bitcoin": the plan and its context, no order."""
    verb = "Long" if brief.direction == "long" else "Short"
    parts = [f"{verb} {_plan(brief)}", _history(brief), f"Against it: {brief.against}."]
    return " ".join(p for p in parts if p)


def say_fill(brief: Brief, fill: Fill) -> str:
    verb = "Bought" if fill.side == "buy" else "Sold short"
    s = brief.sizing
    head = (
        f"{verb} {words.qty(fill.qty)} {spoken(brief.symbol)} at {words.price(fill.price)}. "
        f"Risk {words.pct(round(s.risk_pct, 2))}, {words.usd(s.risk_usd)}; stop {words.price(brief.stop)}"
    )
    head += f", target {words.price(brief.target)}." if brief.target is not None else "."
    parts = [head, _history(brief), f"Against it: {brief.against}."]
    return " ".join(p for p in parts if p)


def say_confirm(brief: Brief, verdict: Verdict) -> str:
    verb = "Buy" if brief.direction == "long" else "Short"
    reasons = []
    for check in verdict.checks:
        if check.ok or check.level != "confirm":
            continue
        # Say the warnings themselves, not that there were some.
        reasons.append(
            "; ".join(w.text for w in brief.warnings) if check.name == "confirm_when_warnings" else check.detail
        )
    why = "; ".join(reasons) or "this one needs your go-ahead"
    parts = [f"{verb} {_plan(brief)}", _history(brief), f"Before I place it: {why}.", "Say confirm, or cancel."]
    return " ".join(p for p in parts if p)


def say_deny(verdict: Verdict) -> str:
    reasons = verdict.reasons
    if not reasons:
        return "Refused by your risk limits."
    more = f" And {len(reasons) - 2} more." if len(reasons) > 2 else ""
    return "Refused: " + "; ".join(reasons[:2]) + "." + more


def say_exit(fill: Fill, trade: Trade | None, remaining: float = 0.0) -> str:
    coin = spoken(fill.symbol)
    if fill.reason == "stop":
        head = f"Stopped out of {coin} at {words.price(fill.price)}"
    elif fill.reason == "target":
        head = f"Target hit on {coin} at {words.price(fill.price)}"
    else:
        head = f"Closed {words.qty(fill.qty)} {coin} at {words.price(fill.price)}"
    if trade is None:
        return f"{head}. {words.qty(abs(remaining))} still open."
    result = words.usd(trade.pnl)
    if trade.r is not None:
        result += f", {words.r(trade.r)}"
    return f"{head}: {result} after fees."
