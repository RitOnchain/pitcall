"""Spoken names to symbols: "bitcoin", "btc", "ether" -> "BTC/USDT", "ETH/USDT".

Speech-to-text writes coins many ways ("Bitcoin", "BTC", "bit coin", "ether",
"Ethereum", "Solana", "sol"). This table covers the large ones; anything
written as a ticker ("ARB", "arb/usdt") also resolves.
"""

from __future__ import annotations

import re

QUOTE = "USDT"

# spoken or written name -> base asset
NAMES: dict[str, str] = {
    "bitcoin": "BTC",
    "bit coin": "BTC",
    "btc": "BTC",
    "xbt": "BTC",
    "ethereum": "ETH",
    "ether": "ETH",
    "eth": "ETH",
    "solana": "SOL",
    "sol": "SOL",
    "binance coin": "BNB",
    "bnb": "BNB",
    "ripple": "XRP",
    "xrp": "XRP",
    "dogecoin": "DOGE",
    "doge": "DOGE",
    "cardano": "ADA",
    "ada": "ADA",
    "avalanche": "AVAX",
    "avax": "AVAX",
    "chainlink": "LINK",
    "litecoin": "LTC",
    "ltc": "LTC",
    "polkadot": "DOT",
    "tron": "TRX",
    "trx": "TRX",
    "sui": "SUI",
    "toncoin": "TON",
    "near protocol": "NEAR",
    "aptos": "APT",
    "apt": "APT",
    "arbitrum": "ARB",
    "arb": "ARB",
    "optimism": "OP",
    "pepe": "PEPE",
    "shiba": "SHIB",
    "shiba inu": "SHIB",
    "shib": "SHIB",
    "uniswap": "UNI",
    "uni": "UNI",
    "aave": "AAVE",
    "hyperliquid": "HYPE",
}

# What people call each base asset out loud (for spoken replies).
SPOKEN: dict[str, str] = {
    "BTC": "bitcoin",
    "ETH": "ether",
    "SOL": "solana",
    "BNB": "BNB",
    "XRP": "XRP",
    "DOGE": "dogecoin",
    "ADA": "cardano",
    "AVAX": "avalanche",
    "LINK": "chainlink",
    "LTC": "litecoin",
}

# Tickers that are also everyday words. They resolve only when written as a
# pair ("NEAR/USDT") or by their full name ("near protocol", "chainlink").
AMBIGUOUS = frozenset(
    "near link dot ton hype op one just gas id for the at in on to it is me my stop risk buy sell short long "
    "close target with and of half all atr usd usdt usdc now out up down a i an or not no yes ok okay go get "
    "put set move show what how why price quote brief check cancel confirm resume halt flat flatten trade "
    "sim live paper pnl r x k".split()
)

_TICKER = re.compile(r"^([A-Za-z0-9]{2,10})(?:[/\-_ ]?(USDT|USD|USDC))?$", re.I)
# Longest names first, so "shiba inu" wins over "shiba" and "bit coin" over nothing.
_NAME_RE = re.compile(
    r"\b(" + "|".join(re.escape(n) for n in sorted(NAMES, key=len, reverse=True)) + r")\b",
    re.I,
)


def canonical(symbol: str) -> str:
    """ "btc", "BTC/USDT", "btcusdt", "BTC-USD" -> "BTC/USDT". Raises ValueError."""
    raw = symbol.strip()
    base = NAMES.get(raw.lower())
    if base:
        return f"{base}/{QUOTE}"
    m = _TICKER.match(raw)
    if not m:
        raise ValueError(f"not a symbol: {symbol!r}")
    base = m.group(1).upper()
    if not m.group(2):
        # "BTCUSDT" written as one word.
        for q in ("USDT", "USDC", "USD"):
            if base.endswith(q) and len(base) > len(q) + 1:
                base = base[: -len(q)]
                break
    return f"{base}/{QUOTE}"


def base_of(symbol: str) -> str:
    return symbol.split("/", 1)[0]


def spoken(symbol: str) -> str:
    """ "BTC/USDT" -> "bitcoin" (the ticker itself when there is no common name)."""
    base = base_of(symbol)
    return SPOKEN.get(base, base)


def find_symbol(text: str, known: list[str] | None = None) -> tuple[str, tuple[int, int]] | None:
    """The first coin named in `text` and where: ("BTC/USDT", (start, end)).

    Common names match anywhere. A bare ticker only matches when the feed
    carries it (`known`), so ordinary words are not read as coins."""
    m = _NAME_RE.search(text)
    best: tuple[str, tuple[int, int]] | None = None
    if m:
        best = (f"{NAMES[m.group(1).lower()]}/{QUOTE}", m.span())
    bases = {base_of(s) for s in (known or [])}
    for w in re.finditer(r"\b([A-Za-z0-9]{2,10})(?:[/\-](USDT|USD|USDC))?\b", text, re.I):
        word = w.group(1).upper()
        hit = word in bases and (bool(w.group(2)) or word.lower() not in AMBIGUOUS)
        if not hit and word.endswith(("USDT", "USDC")) and word[:-4] in bases:
            word, hit = word[:-4], True
        if hit and (best is None or w.start() < best[1][0]):
            best = (f"{word}/{QUOTE}", w.span())
            break
    return best
