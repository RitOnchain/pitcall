"""Feeds, offline. The live feed is tested against the documented reply
shapes with a mocked transport; nothing here touches the network."""

import asyncio

import httpx
import pytest

from pitcall.market import FeedError, make_feed
from pitcall.market.base import Bar, aggregate
from pitcall.market.binance import BinanceFeed
from pitcall.market.sim import BAR, STEP, SimFeed
from pitcall.market.symbols import canonical, find_symbol, spoken

START = 1797400000.0


class Clock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t


def run(coro):
    return asyncio.run(coro)


# ---- the simulator ----


def test_the_simulator_is_the_same_every_time():
    a = SimFeed(start=START, wall=lambda: 5.0)
    b = SimFeed(start=START, wall=lambda: 99.0)
    assert run(a.bars("BTC/USDT", "1h", 300)) == run(b.bars("BTC/USDT", "1h", 300))
    assert run(a.quote("ETH/USDT")).price == run(b.quote("ETH/USDT")).price
    assert run(SimFeed(seed=8, start=START, wall=lambda: 5.0).bars("BTC/USDT", "1h", 300)) != run(
        a.bars("BTC/USDT", "1h", 300)
    )


def test_bars_are_closed_contiguous_and_consistent():
    feed = SimFeed(start=START, wall=lambda: 0.0)
    bars = run(feed.bars("SOL/USDT", "1h", 500))
    assert len(bars) == 500
    assert bars[-1].t + BAR <= START < bars[-1].t + 2 * BAR  # the newest bar has closed; the next is forming
    for prev, bar in zip(bars, bars[1:]):
        assert bar.t == prev.t + BAR and bar.o == prev.c
        assert bar.l <= min(bar.o, bar.c) and bar.h >= max(bar.o, bar.c) and bar.l > 0
    q = run(feed.quote("SOL/USDT"))
    assert q.simulated and q.t == START and q.price > 0


def test_the_clock_runs_at_speed_and_closed_bars_never_change():
    clock = Clock()
    feed = SimFeed(speed=60.0, start=START, wall=clock)
    before = run(feed.bars("BTC/USDT", "1h", 50))
    p0 = run(feed.quote("BTC/USDT")).price
    clock.t += 60.0  # one minute of real time is one simulated hour
    assert feed.now() == START + 3600.0
    after = run(feed.bars("BTC/USDT", "1h", 50))
    assert after[:-1] == before[1:] and after[-1].t == before[-1].t + BAR
    assert run(feed.quote("BTC/USDT")).price != p0
    # The bar that was forming closed where the live price ended up.
    clock.t = (after[-1].t + BAR - START) / 60.0  # exactly at that bar's close
    assert run(feed.quote("BTC/USDT")).price == pytest.approx(after[-1].c)
    clock.t += STEP / 60.0 / 2  # half a step later the price is between two points
    assert run(feed.quote("BTC/USDT")).t == pytest.approx(after[-1].t + BAR + STEP / 2)


def test_longer_timeframes_are_built_from_hourly_bars():
    feed = SimFeed(start=START, wall=lambda: 0.0)
    hourly = run(feed.bars("BTC/USDT", "1h", 400))
    four = run(feed.bars("BTC/USDT", "4h", 20))
    assert len(four) == 20 and all(b.t % 14400 == 0 for b in four)
    last = [b for b in hourly if four[-1].t <= b.t < four[-1].t + 14400]
    assert len(last) == 4
    assert four[-1] == Bar(four[-1].t, last[0].o, max(b.h for b in last), min(b.l for b in last), last[-1].c, 0.0)
    assert len(run(feed.bars("BTC/USDT", "1d", 10))) == 10


def test_the_simulator_says_what_it_does_not_carry():
    feed = SimFeed(start=START, wall=lambda: 0.0)
    with pytest.raises(FeedError, match="the simulator has no ADA/USDT"):
        run(feed.quote("ADA/USDT"))
    with pytest.raises(FeedError, match="1h, 4h and 1d"):
        run(feed.bars("BTC/USDT", "15m", 10))
    with pytest.raises(ValueError):
        SimFeed(speed=0)


def test_aggregate_drops_incomplete_groups():
    bars = [Bar(t, 1, 2, 0.5, 1.5, 10) for t in range(3600, 3600 * 10, 3600)]  # 01:00 .. 09:00
    out = aggregate(bars, 4, 14400)
    assert [b.t for b in out] == [14400]  # only 04:00-07:00 is complete
    assert out[0].v == 40


# ---- live prices, mocked ----


def kline(open_s, o, h, l, c, v=12.5):
    return [open_s * 1000, str(o), str(h), str(l), str(c), str(v), open_s * 1000 + 3599999, "0", 10, "0", "0", "0"]


def binance(handler, now=10 * 3600 + 120.0):
    seen = []

    def wrapped(request):
        seen.append(request)
        return handler(request)

    feed = BinanceFeed(client=httpx.AsyncClient(transport=httpx.MockTransport(wrapped)))
    feed.now = lambda: now
    return feed, seen


def test_binance_bars_parse_and_the_forming_bar_is_dropped():
    rows = [kline(h * 3600, 100 + h, 102 + h, 99 + h, 101 + h) for h in range(7, 11)]  # 10:00 is still forming
    feed, seen = binance(lambda r: httpx.Response(200, json=rows))
    bars = run(feed.bars("BTC/USDT", "1h", 3))
    assert [b.t for b in bars] == [7 * 3600, 8 * 3600, 9 * 3600]
    assert bars[-1] == Bar(9 * 3600, 109.0, 111.0, 108.0, 110.0, 12.5)
    req = seen[0]
    assert req.url.host == "data-api.binance.vision" and req.url.path == "/api/v3/klines"
    assert dict(req.url.params) == {"symbol": "BTCUSDT", "interval": "1h", "limit": "4"}
    assert "authorization" not in req.headers and "x-mbx-apikey" not in req.headers  # no key, ever
    run(feed.bars("BTC/USDT", "1h", 3))
    assert len(seen) == 1  # cached until a new bar closes


def test_binance_pages_back_for_long_histories():
    def handler(request):
        params = dict(request.url.params)
        n = int(params["limit"])
        end = int(params["endTime"]) // 1000 if "endTime" in params else 5000 * 3600 + 120
        last = end // 3600  # the bar containing `end`
        return httpx.Response(
            200, json=[kline(h * 3600, h, h + 1, h - 1, h + 0.5) for h in range(last - n + 1, last + 1)]
        )

    feed, seen = binance(handler, now=5000 * 3600 + 120.0)
    bars = run(feed.bars("BTC/USDT", "1h", 2500))
    assert len(bars) == 2500 and len(seen) == 3
    assert [b.t for b in bars] == [h * 3600 for h in range(2500, 5000)]  # contiguous, oldest first, none forming
    assert (
        "endTime" not in dict(seen[0].url.params) and int(dict(seen[1].url.params)["endTime"]) == 4001 * 3600 * 1000 - 1
    )


def test_binance_quote_and_errors():
    feed, seen = binance(lambda r: httpx.Response(200, json={"symbol": "ETHUSDT", "price": "3104.55"}))
    q = run(feed.quote("ETH/USDT"))
    assert q.price == 3104.55 and not q.simulated and seen[0].url.path == "/api/v3/ticker/price"

    feed, _ = binance(lambda r: httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."}))
    with pytest.raises(FeedError, match="NOPEUSDT is not listed"):
        run(feed.quote("NOPE/USDT"))
    feed, _ = binance(lambda r: httpx.Response(451, text="unavailable in your region"))
    with pytest.raises(FeedError, match="HTTP 451"):
        run(feed.quote("BTC/USDT"))
    feed, _ = binance(lambda r: httpx.Response(200, text="<html>"))
    with pytest.raises(FeedError, match="not JSON"):
        run(feed.quote("BTC/USDT"))
    for bad in ({"price": "0"}, {"price": "abc"}, {}, []):
        feed, _ = binance(lambda r, bad=bad: httpx.Response(200, json=bad))
        with pytest.raises(FeedError):
            run(feed.quote("BTC/USDT"))
    feed, _ = binance(lambda r: httpx.Response(200, json=[["x"]]))
    with pytest.raises(FeedError, match="unexpected shape"):
        run(feed.bars("BTC/USDT", "1h", 3))
    with pytest.raises(FeedError, match="unknown timeframe"):
        run(feed.bars("BTC/USDT", "7m", 3))

    def boom(request):
        raise httpx.ConnectError("no route")

    feed, _ = binance(boom)
    with pytest.raises(FeedError, match="cannot reach data-api.binance.vision"):
        run(feed.quote("BTC/USDT"))


def test_auto_falls_back_to_the_simulator_and_says_so(monkeypatch):
    async def unreachable(self, symbol):
        raise FeedError("cannot reach data-api.binance.vision (ConnectError)")

    monkeypatch.setattr(BinanceFeed, "quote", unreachable)
    feed, note = run(make_feed("auto", sim_speed=30))
    assert feed.simulated and "Live prices are not reachable" in note and "Prices are made up" in note
    assert feed.speed == 30

    async def fine(self, symbol):
        from pitcall.market import Quote

        return Quote(symbol, 1.0, 0.0)

    monkeypatch.setattr(BinanceFeed, "quote", fine)
    feed, note = run(make_feed("auto"))
    assert feed.name == "binance" and "Trades are on paper" in note
    assert run(make_feed("sim"))[0].name == "sim"
    with pytest.raises(ValueError):
        run(make_feed("nasdaq"))


# ---- symbols ----


def test_symbols_resolve_however_they_are_written():
    for raw in ("btc", "BTC", "bitcoin", "Bit Coin", "BTC/USDT", "btcusdt", "BTC-USD", "xbt"):
        assert canonical(raw) == "BTC/USDT", raw
    assert canonical("ether") == "ETH/USDT" and canonical("arb") == "ARB/USDT"
    with pytest.raises(ValueError):
        canonical("not a symbol!")
    assert spoken("BTC/USDT") == "bitcoin" and spoken("ARB/USDT") == "ARB"


def test_everyday_words_are_not_read_as_coins():
    known = ["BTC/USDT", "NEAR/USDT", "LINK/USDT", "ARB/USDT"]
    assert find_symbol("is the stop near the low", known) is None
    assert find_symbol("send me the link", known) is None
    assert find_symbol("buy near/usdt", known)[0] == "NEAR/USDT"
    assert find_symbol("buy chainlink", known)[0] == "LINK/USDT"
    assert find_symbol("long arb here", known)[0] == "ARB/USDT"
    assert find_symbol("long zzz here", known) is None  # not carried by the feed
    assert find_symbol("ether or bitcoin", known)[0] == "ETH/USDT"  # the first one named
