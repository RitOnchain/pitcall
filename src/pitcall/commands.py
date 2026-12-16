"""The command line grammar: the one language every order is written in.

Speech, typing and a model all end up as lines in this grammar before
anything happens, so there is a single path to the risk gate.

    buy SYMBOL   [risk N%] [qty N] [usd N] [stop N | stop Natr | stop N%] [target N | target NR]
    short SYMBOL (same options)
    close SYMBOL [N%]
    stop SYMBOL N | stop SYMBOL breakeven          move the stop of an open position
    target SYMBOL N | target SYMBOL NR             set its target
    brief SYMBOL [long|short]                      the co-pilot's context, no order
    quote SYMBOL        show SYMBOL
    flatten             close every position
    halt                the kill switch: close everything and stop trading
    resume              trade again after a halt
    positions   pnl   stats   limits   help
    confirm     cancel
    say "text"          (model only) a short reply to the trader
    done "summary"      (model only) end of the reply

SYMBOL is a ticker or a name: BTC, btc/usdt, bitcoin. Numbers may carry
commas and a k (95,000 or 95k). Unknown words are an error, never ignored:
a line that is not understood exactly does nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .market.symbols import base_of, canonical

MAX_TEXT = 400
BARE = {"flatten", "halt", "resume", "positions", "pnl", "stats", "limits", "help", "confirm", "cancel"}
VERBS = BARE | {"buy", "short", "close", "stop", "target", "brief", "quote", "show", "say", "done"}
# Verbs that only a person may give. A model can propose trades and talk; it
# can never confirm its own order, restart trading or switch the halt.
PERSON_ONLY = {"confirm", "resume"}


class CommandError(ValueError):
    pass


@dataclass
class Command:
    verb: str
    symbol: str = ""
    risk_pct: float | None = None
    qty: float | None = None
    notional: float | None = None
    stop: tuple[str, float] | None = None  # ("price", x), ("atr", n), ("pct", p), ("breakeven", 0)
    target: tuple[str, float] | None = None  # ("price", x), ("r", n)
    fraction: float = 1.0
    direction: str = ""
    text: str = ""


_NUM = r"\$?\d[\d,]*(?:\.\d+)?k?"


def number(text: str) -> float:
    """ "95,000" -> 95000.0, "95k" -> 95000.0, "$1,200.5" -> 1200.5"""
    raw = text.strip().lower().replace(",", "").lstrip("$")
    mult = 1.0
    if raw.endswith("k"):
        raw, mult = raw[:-1], 1000.0
    try:
        value = float(raw) * mult
    except ValueError:
        raise CommandError(f"not a number: {text!r}") from None
    if not value == value or value in (float("inf"), float("-inf")):
        raise CommandError(f"not a number: {text!r}")
    return value


def _positive(value: float, what: str) -> float:
    if not value > 0:
        raise CommandError(f"{what} must be more than zero")
    return value


def _symbol(token: str) -> str:
    try:
        return canonical(token)
    except ValueError:
        raise CommandError(f"not a symbol: {token!r}") from None


def _quoted(rest: str) -> str:
    rest = rest.strip()
    if len(rest) >= 2 and rest[0] == rest[-1] == '"':
        rest = rest[1:-1]
    text = rest.replace('\\"', '"').replace("\\n", " ").strip()
    if not text:
        raise CommandError("empty text")
    return text[:MAX_TEXT]


_STOP = re.compile(rf"^({_NUM})(atr|%)?$", re.I)
_TARGET = re.compile(rf"^({_NUM})(r)?$", re.I)


def parse_line(line: str) -> Command:
    """One command line -> Command. Raises CommandError with a plain reason."""
    line = line.strip()
    if not line:
        raise CommandError("empty line")
    verb, _, rest = line.partition(" ")
    verb = verb.lower()
    if verb not in VERBS:
        raise CommandError(f"unknown command {verb!r}")
    if verb in ("say", "done"):
        return Command(verb, text=_quoted(rest))
    tokens = rest.split()
    if verb in BARE:
        if tokens:
            raise CommandError(f"{verb} takes nothing after it")
        return Command(verb)
    if not tokens:
        raise CommandError(f"{verb} needs a symbol")
    cmd = Command(verb, symbol=_symbol(tokens[0]))
    args = tokens[1:]

    if verb in ("quote", "show"):
        if args:
            raise CommandError(f"{verb} takes only a symbol")
        return cmd
    if verb == "brief":
        if args and args[0].lower() in ("long", "short"):
            cmd.direction = args.pop(0).lower()
        if args:
            raise CommandError("brief takes a symbol and long or short")
        return cmd
    if verb == "close":
        if args:
            tok = args.pop(0)
            if not tok.endswith("%"):
                raise CommandError("close takes a share such as 50%")
            share = number(tok[:-1])
            if not 0 < share <= 100:
                raise CommandError("the share to close must be between 0 and 100%")
            cmd.fraction = share / 100.0
        if args:
            raise CommandError("close takes a symbol and a share")
        return cmd
    if verb == "stop":
        if len(args) != 1:
            raise CommandError("stop takes a symbol and a price, or breakeven")
        if args[0].lower() in ("breakeven", "be"):
            cmd.stop = ("breakeven", 0.0)
        else:
            cmd.stop = ("price", _positive(number(args[0]), "the stop"))
        return cmd
    if verb == "target":
        m = _TARGET.match(args[0]) if len(args) == 1 else None
        if not m:
            raise CommandError("target takes a symbol and a price, or a multiple such as 2R")
        cmd.target = ("r" if m.group(2) else "price", _positive(number(m.group(1)), "the target"))
        return cmd

    # buy / short
    i = 0
    seen: set[str] = set()
    while i < len(args):
        key = args[i].lower()
        if key not in ("risk", "qty", "usd", "stop", "target"):
            raise CommandError(f"unknown word {args[i]!r} in a {verb} order")
        if key in seen:
            raise CommandError(f"{key} is given twice")
        seen.add(key)
        if i + 1 >= len(args):
            raise CommandError(f"{key} needs a value")
        val = args[i + 1]
        if key == "risk":
            if not val.endswith("%"):
                raise CommandError("risk is a share of the account, such as 0.5%")
            cmd.risk_pct = _positive(number(val[:-1]), "risk")
        elif key == "qty":
            cmd.qty = _positive(number(val), "the quantity")
        elif key == "usd":
            cmd.notional = _positive(number(val), "the amount")
        elif key == "stop":
            m = _STOP.match(val)
            if not m:
                raise CommandError("stop is a price, a number of ATR (2atr) or a share (1.5%)")
            kind = {"atr": "atr", "%": "pct"}.get((m.group(2) or "").lower(), "price")
            cmd.stop = (kind, _positive(number(m.group(1)), "the stop"))
        else:
            m = _TARGET.match(val)
            if not m:
                raise CommandError("target is a price or a multiple of the risk (2R)")
            cmd.target = ("r" if m.group(2) else "price", _positive(number(m.group(1)), "the target"))
        i += 2
    if sum(x is not None for x in (cmd.risk_pct, cmd.qty, cmd.notional)) > 1:
        raise CommandError("give one of risk, qty or usd, not several")
    return cmd


def _n(x: float) -> str:
    return f"{x:.8f}".rstrip("0").rstrip(".")


def format_line(cmd: Command) -> str:
    """The canonical line for a Command (parse_line reads it back the same)."""
    if cmd.verb in ("say", "done"):
        text = cmd.text.replace('"', '\\"')
        return f'{cmd.verb} "{text}"'
    if cmd.verb in BARE:
        return cmd.verb
    parts = [cmd.verb, base_of(cmd.symbol)]
    if cmd.verb == "brief" and cmd.direction:
        parts.append(cmd.direction)
    if cmd.verb == "close" and cmd.fraction < 1.0:
        parts.append(f"{_n(cmd.fraction * 100)}%")
    if cmd.verb in ("buy", "short"):
        if cmd.risk_pct is not None:
            parts += ["risk", f"{_n(cmd.risk_pct)}%"]
        if cmd.qty is not None:
            parts += ["qty", _n(cmd.qty)]
        if cmd.notional is not None:
            parts += ["usd", _n(cmd.notional)]
    if cmd.stop is not None:
        kind, value = cmd.stop
        word = {"price": _n(value), "atr": f"{_n(value)}atr", "pct": f"{_n(value)}%", "breakeven": "breakeven"}[kind]
        parts += [word] if cmd.verb == "stop" else ["stop", word]
    if cmd.target is not None:
        kind, value = cmd.target
        word = f"{_n(value)}R" if kind == "r" else _n(value)
        parts += [word] if cmd.verb == "target" else ["target", word]
    return " ".join(parts)


class LineParser:
    """Cuts streamed text into complete lines while a model is still writing.

    feed() returns the lines finished by this chunk; flush() returns a last
    line that had no newline. Blank lines, code fences and list markers a
    model may add are dropped."""

    def __init__(self) -> None:
        self._buf = ""

    @staticmethod
    def _clean(line: str) -> str:
        line = line.strip()
        if line.startswith("```"):
            return ""
        return re.sub(r"^(?:[-*]\s+|\d+[.)]\s+)", "", line).strip()

    def feed(self, chunk: str) -> list[str]:
        self._buf += chunk
        *done, self._buf = self._buf.split("\n")
        return [c for c in (self._clean(line) for line in done) if c]

    def flush(self) -> list[str]:
        rest, self._buf = self._clean(self._buf), ""
        return [rest] if rest else []
