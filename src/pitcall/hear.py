"""From what you said to a command line, with no model.

A small English grammar for the things traders actually say. It runs in
well under a millisecond, needs no key and no network, and turns

    "Buy bitcoin, half a percent risk."         -> buy BTC risk 0.5%
    "go long ether with a two ATR stop"         -> buy ETH stop 2atr
    "short solana, one percent, stop at 162"    -> short SOL risk 1% stop 162
    "buy 0.1 bitcoin stop 61,500 target 3R"     -> buy BTC qty 0.1 stop 61500 target 3R
    "put 500 dollars in doge"                   -> buy DOGE usd 500
    "close half my bitcoin"                     -> close BTC 50%
    "move the stop to breakeven"                -> stop BTC breakeven
    "flatten" / "close everything"              -> flatten
    "stop everything" / "kill switch"           -> halt
    "what do you think about solana"            -> brief SOL
    "how am I doing"                            -> pnl

Anything it does not recognise returns None and goes to the model, when one
is configured. A phrase is only matched when its meaning is plain; a trade
is never guessed. "sell bitcoin" closes a bitcoin long if you hold one, and
otherwise asks what you meant instead of opening a short.

`Context` carries what "it" means: the coin on the chart and your open
positions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .commands import Command, format_line
from .market.symbols import base_of, find_symbol, spoken

UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}  # fmt: skip
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
FRACTIONS = {"half": 0.5, "quarter": 0.25, "third": 1 / 3}
_NUM = r"\d+(?:\.\d+)?"


@dataclass
class Context:
    chart_symbol: str = ""  # the coin on screen
    positions: dict[str, float] = field(default_factory=dict)  # symbol -> signed quantity
    known: list[str] = field(default_factory=list)  # symbols the feed carries


@dataclass
class Heard:
    line: str | None = None  # the command line, when understood
    reply: str | None = None  # something to say back instead (a question)


def _fmt(x: float) -> str:
    return f"{x:.6f}".rstrip("0").rstrip(".")


def words_to_numbers(text: str) -> str:
    """ "two and a half percent" -> "2.5 percent", "point five" -> "0.5",
    "half a percent" -> "0.5 percent", "sixty one thousand five hundred" -> "61500"."""
    tokens = text.split()
    out: list[str] = []
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in FRACTIONS:  # "half a percent", "half", "a quarter"
            out.append(_fmt(FRACTIONS[tok]))
            i += 1
            if i + 1 < n and tokens[i] in ("a", "an") and tokens[i + 1] in ("percent", "r", "atr"):
                i += 1  # the "a" of "half a percent"
            continue
        if tok in ("a", "an") and i + 1 < n and tokens[i + 1] in FRACTIONS:
            i += 1  # the "a" of "a quarter"
            continue
        total = current = 0.0
        last = ""  # kind of the previous number word
        j = i
        while j < n:
            w = tokens[j]
            if w in UNITS:
                v = UNITS[w]
                if last == "tens" and 0 < v < 10:
                    current += v
                elif last in ("", "hundred", "thousand"):
                    current += v
                else:
                    break  # "nine five" is two numbers
                last = "unit"
            elif w in TENS:
                if last not in ("", "hundred", "thousand"):
                    break
                current += TENS[w]
                last = "tens"
            elif w == "hundred" and last in ("unit", "tens"):
                current *= 100
                last = "hundred"
            elif w == "thousand" and last in ("unit", "tens", "hundred"):
                total += current * 1000
                current = 0.0
                last = "thousand"
            elif w == "point" and j + 1 < n and tokens[j + 1] in UNITS and UNITS[tokens[j + 1]] < 10:
                digits = ""
                j += 1
                while j < n and tokens[j] in UNITS and UNITS[tokens[j]] < 10:
                    digits += str(UNITS[tokens[j]])
                    j += 1
                current += float("0." + digits)
                last = "point"
                break
            elif w == "and" and last:
                k = j + 1
                if k < n and tokens[k] in ("a", "an"):
                    k += 1
                if k < n and tokens[k] in FRACTIONS:  # "two and a half"
                    current += FRACTIONS[tokens[k]]
                    j = k + 1
                elif (
                    last in ("hundred", "thousand") and j + 1 < n and (tokens[j + 1] in UNITS or tokens[j + 1] in TENS)
                ):
                    j += 1  # "one hundred and five"
                    continue
                break
            else:
                break
            j += 1
        if not last:
            out.append(tok)
            i += 1
            continue
        out.append(_fmt(total + current))
        i = j
    return " ".join(out)


_FILLER = re.compile(
    r"\b(?:please|kindly|hey|ok|okay|alright|um+|uh+|pitcall|pit call|can you|could you|i want to|i wanna|"
    r"i would like to|i'd like to|let's|lets|let us|go ahead and|just|now|for me|right now|quickly|thanks|thank you)\b"
)


def normalize(text: str) -> str:
    t = text.lower().strip()
    t = t.replace("’", "'")
    t = re.sub(r"\$\s*(\d[\d,]*(?:\.\d+)?k?)", r"\1 dollars", t)
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)  # 95,000 -> 95000
    t = re.sub(r"(\d+(?:\.\d+)?)\s*k\b", lambda m: _fmt(float(m.group(1)) * 1000), t)  # 95k -> 95000
    t = t.replace("%", " percent ")
    t = re.sub(r"\ba\.?t\.?r\.?s?\b", "atr", t)
    t = re.sub(r"\bper cent\b", "percent", t)
    t = re.sub(r"\bbreak[- ]even\b", "breakeven", t)
    t = re.sub(r"\btake[- ]profits?\s+(?:on|in|from|off)\b", "close", t)  # "take profit on bitcoin"
    t = re.sub(r"\btake[- ]profit\b", "target", t)
    t = re.sub(r"\bstop[- ]loss\b", "stop", t)
    t = re.sub(r"(\d)\s*x\b", r"\1 r", t)  # "2x target" is said for 2R
    t = re.sub(r"(\d)r\b", r"\1 r", t)
    t = re.sub(r"[^\w\s./'-]", " ", t)  # punctuation from speech-to-text
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)  # full stops that are not decimals
    t = _FILLER.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(?:(?:and|so|then|also|well|right|but)\s+)+", "", t)  # "so then buy bitcoin"
    t = words_to_numbers(t)
    return re.sub(r"\s+", " ", t).strip()


_HALT = re.compile(r"\b(halt|kill ?switch|kill it|stop everything|stop all|stop trading|emergency stop|panic|abort)\b")
_FLATTEN = re.compile(
    r"\b(flatten|go flat|(?:close|sell|exit|dump) (?:everything|all|it all|all positions|all of it)|"
    r"get me out of everything|get out of everything|exit all positions)\b"
)
_CONFIRM = re.compile(r"^(confirm|confirmed|yes|yep|yeah|yes confirm|do it|go|go ahead|place it|send it|take it)$")
_CANCEL = re.compile(r"^(cancel|cancel it|cancel that|no|nope|nah|never ?mind|scrap that|forget it|don't|do not)$")
_RESUME = re.compile(r"^(resume|resume trading|restart trading|start trading again|unhalt)$")
_POSITIONS = re.compile(
    r"\b(positions?|what am i holding|what do i hold|holdings|what's open|what is open|open trades)\b"
)
_PNL = re.compile(r"\b(p ?n ?l|p and l|profit and loss|how am i doing|how are we doing|my account|equity|balance)\b")
_STATS = re.compile(r"\b(stats|statistics|my record|track record|journal|how are my \w+ trades)\b")
_LIMITS = re.compile(r"\b(risk limits|my limits|limits)\b")
_HELP = re.compile(r"^(help|what can you do|what can i say|commands)$")

# An order is an instruction: the sentence has to START with the verb. Talk
# that merely contains one ("I read that people buy bitcoin when it dips") is
# never an order.
_BUY = re.compile(
    r"^(buy|long|go long|get long|purchase|bid|enter|put .* (?:in|into|on)|get me (?:in|into)|get (?:in|into))\b"
)
_SHORT = re.compile(r"^(short|go short|get short|sell short)\b")
_SELL = re.compile(r"^(sell)\b")
_CLOSE = re.compile(r"^(close|exit|get out of|get me out of|take off|dump|cover|cut|trim|reduce)\b")
# Words an order may contain besides its coin, size, stop and target.
_ORDER_WORDS = frozenset(
    "buy long go get purchase bid enter put short sell me in into on a an the of with my some risk risking "
    "stop target and to for here position worth coin coins size is".split()
)
MAX_INFO_WORDS = 8
# The same words anywhere in a sentence, for reading the direction of a question.
_BUY_WORD = re.compile(r"\b(buy|buying|long|purchase)\b")
MAX_ORDER_WORDS = 16  # longer than this is conversation, not an instruction
MAX_HALT_WORDS = 10
_BRIEF = re.compile(
    r"\b(brief|check|analy[sz]e|what do you think|what about|how does|how is|how's|thoughts on|should i|"
    r"tell me about|look at)\b"
)
_ASKS = re.compile(r"^(should|would|could|shall|is|are|does|do you think|what if|can i|worth)\b")
_QUOTE = re.compile(r"\b(price|quote|how much is|what's .* at|what is .* at|where is|where's)\b")
_SHOW = re.compile(r"\b(show|chart|switch to|pull up|open|go to)\b")


def _take(pattern: str, text: str) -> tuple[re.Match | None, str]:
    """Find `pattern` and return the match and the text with it removed."""
    m = re.search(pattern, text)
    if not m:
        return None, text
    return m, (text[: m.start()] + " " + text[m.end() :]).strip()


def _symbol_in(text: str, ctx: Context) -> tuple[str, str]:
    """(symbol, text without it). Falls back to the coin on the chart."""
    found = find_symbol(text, ctx.known)
    if found:
        sym, (a, b) = found
        return sym, (text[:a] + " " + text[b:]).strip()
    return ctx.chart_symbol, text


def _held(ctx: Context, named: str) -> str:
    """The open position a sentence is about: the coin it names, else the
    only position, else the coin on the chart if it is held. "" when unclear."""
    if named:
        return named
    if len(ctx.positions) == 1:
        return next(iter(ctx.positions))
    if ctx.chart_symbol in ctx.positions:
        return ctx.chart_symbol
    return ""


def understand(text: str, ctx: Context | None = None) -> Heard:
    ctx = ctx or Context()
    t = normalize(text)
    if not t:
        return Heard()

    n_words = len(t.split())
    # The stop-everything words win over everything else in a short sentence.
    if _HALT.search(t) and n_words <= MAX_HALT_WORDS:
        return Heard("halt")
    if n_words > MAX_ORDER_WORDS:
        return Heard()
    if _CONFIRM.match(t):
        return Heard("confirm")
    if _CANCEL.match(t):
        return Heard("cancel")
    if _RESUME.match(t):
        return Heard("resume")
    if _HELP.match(t):
        return Heard("help")
    if _FLATTEN.search(t):
        return Heard("flatten")

    named = find_symbol(t, ctx.known)
    symbol, rest = _symbol_in(t, ctx)
    trade_verb = bool(_BUY.search(t) or _SHORT.search(t) or _SELL.search(t))

    # A question about a trade is never an order: "should I short ether?"
    asks_about_trade = bool(_BUY_WORD.search(t) or re.search(r"\b(short|shorting|sell|selling)\b", t))
    if (_BRIEF.search(t) or _ASKS.match(t)) and (named or asks_about_trade) and symbol:
        direction = "short" if re.search(r"\bshort(?:ing)?\b", t) else ("long" if _BUY_WORD.search(t) else "")
        return Heard(format_line(Command("brief", symbol=symbol, direction=direction)))

    # Managing an open position: breakeven, a new stop, a target.
    if not trade_verb and not _CLOSE.search(t):
        if re.search(r"\bbreakeven\b", t):
            sym = _held(ctx, symbol if named else "")
            if not sym:
                return Heard(reply="Which position? Say the coin, like breakeven on bitcoin.")
            return Heard(format_line(Command("stop", symbol=sym, stop=("breakeven", 0.0))))
        m = re.search(rf"\bstop\b(?:\s+(?:to|at|is|on|up to|down to))?\s*({_NUM})\b(?!\s*(?:atr|percent))", rest)
        if m:
            sym = _held(ctx, symbol if named else "")
            if not sym:
                return Heard(reply="Which position should that stop go on?")
            return Heard(format_line(Command("stop", symbol=sym, stop=("price", float(m.group(1))))))
        m = re.search(rf"\btarget\b(?:\s+(?:to|at|is|on|of))?\s*({_NUM})\s*(r\b)?", rest)
        if m:
            sym = _held(ctx, symbol if named else "")
            if not sym:
                return Heard(reply="Which position should that target go on?")
            kind = "r" if m.group(2) else "price"
            return Heard(format_line(Command("target", symbol=sym, target=(kind, float(m.group(1))))))

    # Closing.
    is_sell_of_held = (
        bool(_SELL.search(t)) and not _SHORT.search(t) and symbol in ctx.positions and ctx.positions[symbol] > 0
    )
    # With a closing word, "short" is the position ("cover my ether short"), not an order.
    if (_CLOSE.search(t) and not _BUY.search(t)) or is_sell_of_held:
        sym = _held(ctx, symbol if named else "")
        if not sym:
            # "close my short" when exactly one position is short.
            side = -1 if re.search(r"\bshort\b", t) else (1 if re.search(r"\blong\b", t) else 0)
            on_side = [x for x, q in ctx.positions.items() if side and (q > 0) == (side > 0)]
            sym = on_side[0] if len(on_side) == 1 else ""
        if not sym:
            return Heard(reply="Close which position? Say the coin.")
        fraction = 1.0
        m = re.search(rf"({_NUM})\s*percent", rest)
        if m:
            fraction = float(m.group(1)) / 100.0
        else:
            m = re.search(r"\b(0\.5|0\.25|0\.333333)\b", rest)  # half, a quarter, a third
            if m:
                fraction = float(m.group(1))
        if not 0 < fraction <= 1:
            return Heard(reply="I can close between 1 and 100 percent of a position.")
        return Heard(format_line(Command("close", symbol=sym, fraction=round(fraction, 6))))

    # Opening.
    if trade_verb:
        if not symbol:
            return Heard(reply="Which coin? Say it like: buy bitcoin, half a percent risk.")
        if _SELL.search(t) and not _SHORT.search(t) and not _BUY.search(t):
            return Heard(reply=f"You hold no {spoken(symbol)}. Say short {spoken(symbol)} to open a short.")
        verb = "short" if _SHORT.search(t) else "buy"
        cmd = Command(verb, symbol=symbol)
        body = rest

        # Stop: "stop at 61500", "2 atr stop", "stop 1.5 percent", "tight stop".
        m, body2 = _take(rf"\bstop\b(?:\s+(?:at|of|to|is))?\s*({_NUM})\s*(atr|percent)?", body)
        if m:
            kind = {"atr": "atr", "percent": "pct"}.get(m.group(2) or "", "price")
            cmd.stop, body = (kind, float(m.group(1))), body2
        else:
            m, body2 = _take(rf"({_NUM})\s*(atr|percent)\s+stop\b", body)
            if m:
                cmd.stop, body = ("atr" if m.group(2) == "atr" else "pct", float(m.group(1))), body2
            else:
                m, body2 = _take(r"\b(tight|wide)\s+stop\b", body)
                if m:
                    cmd.stop, body = ("atr", 1.0 if m.group(1) == "tight" else 3.0), body2

        # Target: "target 70000", "target 3 r", "3 r target".
        m, body2 = _take(rf"\btarget\b(?:\s+(?:at|of|to|is))?\s*({_NUM})\s*(r\b)?", body)
        if m:
            cmd.target, body = ("r" if m.group(2) else "price", float(m.group(1))), body2
        else:
            m, body2 = _take(rf"({_NUM})\s*r\s+target\b", body)
            if m:
                cmd.target, body = ("r", float(m.group(1))), body2

        # "buy bitcoin at 60000" is a limit order, which Pitcall does not place.
        if re.search(rf"\b(?:at|limit|@)\s*{_NUM}\b", body) or re.search(r"\blimit\b", body):
            return Heard(reply="I only place market orders, at the current price. Say it without a price to go now.")

        # Size: dollars, then risk percent, then a bare quantity.
        m, body2 = _take(rf"({_NUM})\s*(?:dollars?|usd|usdt|bucks)\b(?:\s+(?:of|worth of|worth))?", body)
        if m:
            cmd.notional, body = float(m.group(1)), body2
        else:
            m, body2 = _take(
                rf"(?:risk(?:ing)?\s*(?:of\s*)?({_NUM})\s*percent|({_NUM})\s*percent(?:\s*(?:of\s*)?risk)?)", body
            )
            if m:
                cmd.risk_pct, body = float(m.group(1) or m.group(2)), body2
            else:
                m, body2 = _take(rf"\b({_NUM})\b(?!\s*(?:atr|r\b|percent))", body)
                if m:
                    cmd.qty, body = float(m.group(1)), body2
        for value, what in ((cmd.risk_pct, "risk"), (cmd.qty, "quantity"), (cmd.notional, "amount")):
            if value is not None and not value > 0:
                return Heard(reply=f"The {what} has to be more than zero.")
        # Anything left over that is not a joining word changes the meaning
        # ("if it breaks 65000", "tomorrow", "when I say"): not understood
        # exactly, so it is not run.
        if [w for w in body.split() if w not in _ORDER_WORDS]:
            return Heard()
        return Heard(format_line(cmd))

    # Questions about the account, in a short sentence.
    if n_words <= MAX_INFO_WORDS:
        if _POSITIONS.search(t):
            return Heard("positions")
        if _STATS.search(t):
            return Heard("stats")
        if _PNL.search(t):
            return Heard("pnl")
        if _LIMITS.search(t):
            return Heard("limits")
    if named:
        if _QUOTE.search(t):
            return Heard(f"quote {base_of(symbol)}")
        if _SHOW.search(t) or not rest:
            return Heard(f"show {base_of(symbol)}")
    return Heard()
