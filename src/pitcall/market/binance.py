"""Live public prices from Binance's market-data endpoints. No key, no account.

Only two read-only calls are made: klines (bars) and the latest price.
Pitcall never sends an order to an exchange; trades happen on its own paper
account.

The default host is Binance's public market-data mirror. Point it elsewhere
with PITCALL_BINANCE_BASE_URL (for example https://api.binance.com, or
https://api.binance.us with USD pairs).

Tested offline against the documented reply shapes (tests/test_market.py).
"""

from __future__ import annotations

import os
import time

import httpx

from .base import TIMEFRAMES, Bar, FeedError, Quote

DEFAULT_BASE_URL = "https://data-api.binance.vision"
MAX_LIMIT = 1000
MAX_PAGES = 5
COMMON = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT", "DOGE/USDT", "ADA/USDT", "AVAX/USDT", "LINK/USDT"]


def pair(symbol: str) -> str:
    """ "BTC/USDT" -> "BTCUSDT"."""
    return symbol.replace("/", "").upper()


class BinanceFeed:
    name = "binance"
    simulated = False

    def __init__(self, base_url: str = "", client: httpx.AsyncClient | None = None, cache_seconds: float = 20.0):
        self.base_url = (base_url or os.environ.get("PITCALL_BINANCE_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self._client = client
        self.cache_seconds = cache_seconds
        self._bars: dict[tuple[str, str, int], tuple[float, list[Bar]]] = {}

    def now(self) -> float:
        return time.time()

    def symbols(self) -> list[str]:
        return list(COMMON)

    async def _get(self, path: str, params: dict) -> object:
        client = self._client or httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0))
        try:
            resp = await client.get(f"{self.base_url}{path}", params=params)
        except httpx.HTTPError as exc:
            raise FeedError(f"cannot reach {httpx.URL(self.base_url).host} ({type(exc).__name__})") from None
        finally:
            if self._client is None:
                await client.aclose()
        if resp.status_code == 400:
            raise FeedError(f"{params.get('symbol', 'that symbol')} is not listed on this feed")
        if resp.status_code >= 400:
            raise FeedError(f"HTTP {resp.status_code} from {httpx.URL(self.base_url).host}")
        try:
            return resp.json()
        except ValueError:
            raise FeedError("the feed sent a reply that is not JSON") from None

    async def bars(self, symbol: str, timeframe: str = "1h", limit: int = 500) -> list[Bar]:
        if timeframe not in TIMEFRAMES:
            raise FeedError(f"unknown timeframe {timeframe!r}; use one of {', '.join(TIMEFRAMES)}")
        key = (symbol, timeframe, limit)
        cached = self._bars.get(key)
        seconds = TIMEFRAMES[timeframe]
        now = self.now()
        # A cached list is good until its age passes the cache time or a new bar closes.
        if cached and now - cached[0] < self.cache_seconds and cached[1] and now < cached[1][-1].t + 2 * seconds:
            return cached[1]
        # The exchange returns at most 1,000 bars a call, newest last; older
        # pages are asked for with endTime until there are enough.
        out: list[Bar] = []
        end_ms: int | None = None
        need = limit + 1  # one extra: the newest row is the bar still forming
        for _ in range(MAX_PAGES):
            params: dict = {"symbol": pair(symbol), "interval": timeframe, "limit": min(MAX_LIMIT, need)}
            if end_ms is not None:
                params["endTime"] = end_ms
            rows = await self._get("/api/v3/klines", params)
            if not isinstance(rows, list):
                raise FeedError("the feed sent bars in an unexpected shape")
            page: list[Bar] = []
            try:
                for r in rows:
                    open_ms = int(r[0])
                    if open_ms / 1000 + seconds > now:
                        continue  # still forming
                    page.append(
                        Bar(
                            t=open_ms // 1000, o=float(r[1]), h=float(r[2]), l=float(r[3]), c=float(r[4]), v=float(r[5])
                        )
                    )
            except (TypeError, ValueError, IndexError):
                raise FeedError("the feed sent bars in an unexpected shape") from None
            out = page + out
            need = limit - len(out)
            if need <= 0 or len(rows) < params["limit"] or not page:
                break
            end_ms = page[0].t * 1000 - 1
        out = out[-limit:]
        self._bars[key] = (now, out)
        return out

    async def quote(self, symbol: str) -> Quote:
        data = await self._get("/api/v3/ticker/price", {"symbol": pair(symbol)})
        try:
            price = float(data["price"])  # type: ignore[index]
        except (TypeError, KeyError, ValueError):
            raise FeedError("the feed sent a price in an unexpected shape") from None
        if not price > 0:
            raise FeedError("the feed sent a price that is not positive")
        return Quote(symbol=symbol, price=price, t=self.now(), simulated=False)
