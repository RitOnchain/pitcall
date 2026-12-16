"""The co-pilot: indicators, setups, base rates, the brief and the watcher.

The no-look-ahead tests change the future and check that nothing computed
for the past moves.
"""

import asyncio
import random
from dataclasses import replace

import pytest

from pitcall.broker.paper import Position
from pitcall.copilot import narrate
from pitcall.copilot.baserate import MIN_SAMPLE, base_rate, cases, replay_trade
from pitcall.copilot.behavior import behaviour_flags
from pitcall.copilot.brief import BriefError, TradeAsk, build_brief
from pitcall.copilot.indicators import atr, correlation, percentile_rank, prior_high, prior_low, sma
from pitcall.copilot.setup import WARMUP, classify, classify_at, features
from pitcall.copilot.watch import position_nudges
from pitcall.market.base import Bar, Quote
from pitcall.market.sim import SimFeed
from pitcall.risk.limits import Limits

L = Limits()


def sim_bars(symbol="BTC/USDT", n=1500):
    feed = SimFeed(start=1797400000.0, wall=lambda: 1.0)
    return asyncio.run(feed.bars(symbol, "1h", n))


def flat_bars(closes, spread=0.5):
    """Bars that open at the previous close and close at `closes`."""
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        out.append(Bar(t=i * 3600, o=prev, h=max(prev, c) + spread, l=min(prev, c) - spread, c=c))
        prev = c
    return out


def scrambled_future(bars, k, seed=3):
    """The same first k bars, then a different future."""
    rng = random.Random(seed)
    out = list(bars[:k])
    price = out[-1].c
    for i in range(k, len(bars)):
        o = price
        price = max(1.0, price * (1 + rng.gauss(0, 0.02)))
        out.append(Bar(t=bars[i].t, o=o, h=max(o, price) * 1.004, l=min(o, price) * 0.996, c=price))
    return out


# ---- indicators ----


def test_indicator_values():
    assert sma([1, 2, 3, 4, 5], 3) == [None, None, 2.0, 3.0, 4.0]
    bars = [Bar(0, 10, 12, 9, 11), Bar(1, 11, 15, 10, 14), Bar(2, 14, 14.5, 8, 9)]
    # True ranges: 3; max(5, |15-11|, |10-11|) = 5; max(6.5, |14.5-14|, |8-14|) = 6.5
    assert atr(bars, 2) == [None, 4.0, 5.75]
    assert prior_high(bars, 2) == [None, None, 15] and prior_low(bars, 2) == [None, None, 9]
    assert percentile_rank(list(range(100)), 89) == 90.0 and percentile_rank([1, 2], 1) is None
    a = [0.01 * ((i * 7) % 5 - 2) for i in range(60)]
    assert correlation(a, a) == pytest.approx(1.0)
    assert correlation(a, [-x for x in a]) == pytest.approx(-1.0)
    assert correlation(a[:5], a[:5]) is None


def test_indicators_and_setups_never_use_a_later_bar():
    bars = sim_bars()
    k = 900
    other = scrambled_future(bars, k)
    f1, f2 = features(bars), features(other)
    for col in ("sma20", "sma50", "sma200", "atr14", "hi20", "lo20"):
        assert getattr(f1, col)[:k] == getattr(f2, col)[:k], col
    for i in range(WARMUP, k):
        for direction in ("long", "short"):
            assert classify_at(f1, i, direction) == classify_at(f2, i, direction)


def test_base_rate_never_uses_a_later_bar():
    bars = sim_bars()
    k, horizon = 1000, 72
    other = scrambled_future(bars, k)
    for name, direction in (("trend", "long"), ("breakout", "long"), ("counter-trend", "short")):
        a = [c for c in cases(bars, name, direction) if c[0] + horizon < k]
        b = [c for c in cases(other, name, direction) if c[0] + horizon < k]
        assert a and a == b, (name, direction)
        # And on the shared history alone the answer is the same again.
        assert cases(bars[:k], name, direction) == a


# ---- setups ----


def test_setup_names_on_built_charts():
    def chart(closes):
        return flat_bars(closes, spread=0.1)

    up = [100 + i * 0.5 for i in range(260)]  # steady climb
    assert classify(chart(up), "long").name == "breakout"  # each close is a new 20-bar high
    assert classify(chart(up), "short").name == "counter-trend"
    dip = up + [up[-1] - 6.0]  # one sharp dip to below the 20-bar average, far above SMA200
    s = classify(chart(dip), "long")
    assert (s.name, s.trend, s.with_trend) == ("pullback", "up", True)
    assert s.description == "pullback in an uptrend"
    hold = up + [up[-1] - 0.2]  # just under the high: no breakout, still above SMA20
    assert classify(chart(hold), "long").name == "trend"
    down = [300 - i * 0.5 for i in range(260)]
    assert classify(chart(down), "long").name == "counter-trend"
    assert classify(chart(down), "short").name == "breakdown"
    bounce = down + [down[-1] + 6.0]
    assert classify(chart(bounce), "short").name == "rally"
    # Fell, then recovered above the 200-bar average while the 50-bar is still below it.
    mixed = [100.0] * 200 + [90.0] * 40 + [99.0] * 19 + [98.5]
    for direction in ("long", "short"):
        s = classify(chart(mixed), direction)
        assert (s.name, s.trend, s.with_trend) == ("range", "sideways", False)
    assert classify(chart(up[:150]), "long") is None  # still warming up
    with pytest.raises(ValueError):
        classify(chart(up), "sideways")


# ---- replayed trades ----


def test_replay_enters_on_the_next_open_and_is_pessimistic():
    def run(later, direction="long", stop=5.0, target_r=2.0, cost=0.0, horizon=10):
        bars = [Bar(0, 100, 101, 99, 100)] + later
        return replay_trade(bars, 0, direction, stop, target_r, cost, horizon)

    # Entry is the next bar's open (102), not the signal bar's close (100).
    r, outcome, at = run([Bar(1, 102, 103, 101, 102), Bar(2, 102, 113, 101, 112)])
    assert (round(r, 6), outcome, at) == (2.0, "target", 2)  # target = 102 + 10
    # A bar that touches both the stop and the target counts as the stop.
    r, outcome, _ = run([Bar(1, 102, 113, 96, 110)])
    assert (r, outcome) == (-1.0, "stop")
    # A bar that opens beyond the stop fills at the open: worse than -1R.
    r, outcome, _ = run([Bar(1, 102, 103, 101, 102), Bar(2, 92, 93, 91, 92)])
    assert (round(r, 6), outcome) == (-2.0, "stop")
    # Neither level within the horizon: closed at the last close.
    r, outcome, at = run([Bar(i, 102, 104, 100, 103) for i in range(1, 6)], horizon=3)
    assert (round(r, 6), outcome, at) == (0.2, "timeout", 3)
    # Shorts mirror.
    r, outcome, _ = run([Bar(1, 98, 99, 87, 88)], direction="short")
    assert (round(r, 6), outcome) == (2.0, "target")
    r, outcome, _ = run([Bar(1, 98, 104, 97, 100)], direction="short")
    assert (r, outcome) == (-1.0, "stop")
    # Costs: 15 bps each way on a 102 entry with a 5-point stop = 0.0612R.
    r, _, _ = run([Bar(1, 102, 113, 101, 112)], cost=0.0015)
    assert r == pytest.approx(2.0 - 2 * 0.0015 * 102 / 5.0)
    assert run([]) is None


def test_base_rate_counts_add_up_and_small_samples_are_labelled():
    bars = sim_bars()
    r = base_rate(bars, "trend", "long")
    assert r.n == r.wins + r.losses + r.timeouts and r.n >= MIN_SAMPLE and r.enough
    assert r.win_rate == pytest.approx(r.wins / r.n) and 0 <= r.stop_rate <= 1
    few = base_rate(bars[:300], "trend", "long")
    assert few.n < MIN_SAMPLE and not few.enough
    none = base_rate(bars[:150], "trend", "long")
    assert none.n == 0 and none.avg_r == 0.0 and none.win_rate == 0.0
    # Costs only ever make the result worse.
    free = base_rate(bars, "trend", "long", fee_bps=0, slippage_bps=0)
    assert free.avg_r > r.avg_r


# ---- the brief ----


def brief_for(ask=None, bars=None, price=None, **kw):
    bars = bars if bars is not None else sim_bars()
    price = price or bars[-1].c
    ask = ask or TradeAsk("BTC/USDT", "long")
    kw.setdefault("limits", L)
    kw.setdefault("equity", 10000.0)
    return build_brief(ask, quote=Quote("BTC/USDT", price, 0.0, simulated=True), bars=bars, **kw)


def test_a_bare_ask_gets_size_stop_setup_and_history():
    bars = sim_bars()
    b = brief_for(bars=bars)
    atr_now = features(bars).atr14[-1]
    assert b.stop == pytest.approx(bars[-1].c - L.default_stop_atr * atr_now) and b.stop_note == "2 ATR below"
    assert b.target is None  # no target unless you ask for one
    assert b.sizing.risk_pct <= L.risk_per_trade_pct + 1e-9
    assert b.notional_pct <= L.max_position_pct + 1e-9
    assert b.setup is not None and b.base is not None and b.against
    assert b.simulated and b.atr_pct > 0 and b.vol_rank is not None


def test_brief_reference_target_uses_default_target_r():
    b = brief_for(ask=TradeAsk("BTC/USDT", "long", stop=("pct", 2.0)), limits=replace(L, default_target_r=3.0))
    dist = b.price - b.stop
    assert b.target_ref == pytest.approx(b.price + 3.0 * dist) and b.target_r == 3.0
    short = brief_for(ask=TradeAsk("BTC/USDT", "short", stop=("pct", 2.0), target=("r", 1.5)))
    assert short.stop > short.price > short.target
    assert short.target == pytest.approx(short.price - 1.5 * (short.stop - short.price))


def test_brief_refuses_plans_that_make_no_sense():
    bars = sim_bars()
    price = bars[-1].c
    with pytest.raises(BriefError, match="below the price"):
        brief_for(ask=TradeAsk("BTC/USDT", "long", stop=("price", price * 1.01)))
    with pytest.raises(BriefError, match="above the price"):
        brief_for(ask=TradeAsk("BTC/USDT", "short", stop=("price", price * 0.99)))
    with pytest.raises(BriefError, match="target above"):
        brief_for(ask=TradeAsk("BTC/USDT", "long", target=("price", price * 0.9)))
    with pytest.raises(BriefError, match="not enough price history"):
        brief_for(bars=bars[:5], price=price)
    # With too little history but your own stop, the trade can still be planned.
    b = brief_for(ask=TradeAsk("BTC/USDT", "long", stop=("pct", 2.0)), bars=bars[:5], price=price)
    assert b.setup is None and "not enough price history to name the setup" in b.notes


def test_counter_trend_and_weak_history_are_warnings():
    down = flat_bars([300 * 0.998**i for i in range(1200)], spread=0.05)  # a long, steady fall
    b = brief_for(bars=down, ask=TradeAsk("BTC/USDT", "long"))
    codes = [w.code for w in b.warnings]
    assert "counter_trend" in codes and b.against.startswith("it goes against the trend")
    assert b.base.enough and b.base.avg_r < 0 and "weak_history" in codes  # buying every dip of a steady fall loses


def test_overlap_warns_when_the_new_trade_is_the_same_bet():
    btc, eth = sim_bars("BTC/USDT"), sim_bars("ETH/USDT")
    held = {"ETH/USDT": Position("ETH/USDT", qty=1.0, avg_price=3000.0, stop=2900.0)}
    b = brief_for(bars=btc, positions=held, peers={"ETH/USDT": eth})
    assert [o.symbol for o in b.overlaps] == ["ETH/USDT"] and b.overlaps[0].corr > 0.7
    assert "overlap" in [w.code for w in b.warnings]
    # Short one, long the other is a hedge, not the same bet.
    held["ETH/USDT"].qty = -1.0
    assert not brief_for(bars=btc, positions=held, peers={"ETH/USDT": eth}).overlaps
    assert brief_for(ask=TradeAsk("BTC/USDT", "short"), bars=btc, positions=held, peers={"ETH/USDT": eth}).overlaps


def test_the_case_against_puts_your_own_behaviour_first():
    down = flat_bars([300 - i * 0.5 for i in range(400)])
    trades = [{"pnl": -20.0, "r": -1.0, "opened_t": 100.0, "closed_t": 4000.0, "setup": "x"}]
    b = brief_for(bars=down, trades=trades, now=4300.0)
    assert b.against.startswith("you took a loss 5 minutes ago")


def test_spoken_replies_carry_the_computed_numbers():
    b = brief_for(ask=TradeAsk("BTC/USDT", "long", stop=("pct", 2.0), target=("r", 2.0)))
    text = narrate.say_brief(b)
    assert text.startswith("Long ") and "bitcoin" in text and "Against it:" in text
    assert f"{b.sizing.risk_usd:,.2f}" in text and "target" in text
    assert len(text) < 420  # short enough to be spoken


# ---- your own record ----


def test_behaviour_flags_are_counted_from_the_journal():
    now = 10000.0
    entries = [{"t": now - 600}, {"t": now - 1200}, {"t": now - 3000}, {"t": now - 9000}]
    flags, _ = behaviour_flags(entries, [], now)
    assert [f.code for f in flags] == ["overtrading"] and "fourth trade in an hour" in flags[0].text
    assert behaviour_flags(entries[2:], [], now)[0] == []

    def trade(pnl, r, opened, closed, setup="pullback"):
        return {"pnl": pnl, "r": r, "opened_t": opened, "closed_t": closed, "setup": setup}

    losing = [trade(-10, -1.0, 100 * i, 100 * i + 50) for i in range(3)]
    flags, own = behaviour_flags([], losing, now=losing[-1]["closed_t"] + 120)
    codes = [f.code for f in flags]
    assert codes == ["after_loss", "losing_streak"]
    assert "2 minutes ago" in flags[0].text and "3 losses in a row" in flags[1].text
    # The trades at 100 and 200 were opened right after a loss.
    assert "your" not in flags[0].text  # only 2 such trades: too few to quote
    assert own is None  # no setup asked about
    _, own = behaviour_flags([], losing + [trade(30, 2.0, 5000, 6000)], now, setup="pullback")
    assert (own.n, own.wins, own.total_r) == (4, 1, -1.0)
    # A win ends the streak, and an old loss is not "right after".
    flags, _ = behaviour_flags([], losing + [trade(30, 2.0, 5000, 6000)], now)
    assert flags == []


# ---- watching a position ----


def test_nudges_are_given_once():
    pos = Position("BTC/USDT", qty=0.1, avg_price=50000.0, stop=49000.0, r_basis=1000.0)
    assert position_nudges(pos, 50500.0) == []
    first = position_nudges(pos, 51000.0)
    assert [n.code for n in first] == ["one_r"] and "breakeven" in first[0].text
    assert position_nudges(pos, 51200.0) == []  # not repeated
    assert [n.code for n in position_nudges(pos, 52100.0)] == ["two_r"]  # no target set
    assert [n.code for n in position_nudges(pos, 49200.0)] == ["near_stop"]
    assert pos.nudged == ["one_r", "two_r", "near_stop"]


def test_no_breakeven_nudge_once_the_stop_is_already_safe():
    pos = Position("ETH/USDT", qty=-2.0, avg_price=3000.0, stop=3000.0, target=2800.0, r_basis=100.0)
    assert position_nudges(pos, 2890.0) == []  # up 1.1R, stop at entry, target set
    assert position_nudges(Position("X/USDT", qty=1.0, avg_price=10.0), 20.0) == []  # no stop: no R
