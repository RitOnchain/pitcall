"""The paper account against hand-computed numbers."""

import pytest

from pitcall.broker.paper import OrderError, PaperBroker


def broker(tmp_path=None, **kw):
    path = tmp_path / "account.json" if tmp_path else None
    return PaperBroker(path, starting_equity=10000.0, fee_bps=10.0, slippage_bps=5.0, **kw)


def test_long_round_trip_matches_hand_arithmetic():
    b = broker()
    # Buy 0.1 at 50,000: fill 50,025 (5 bps worse), fee 0.1 * 50,025 * 0.001 = 5.0025.
    fill, trade = b.market("BTC/USDT", "buy", 0.1, 50000.0, t=1.0, stop=49000.0)
    assert trade is None
    assert fill.price == pytest.approx(50025.0) and fill.fee == pytest.approx(5.0025)
    assert b.account.cash == pytest.approx(10000 - 5002.5 - 5.0025)
    pos = b.position("BTC/USDT")
    assert pos.qty == pytest.approx(0.1) and pos.avg_price == pytest.approx(50025.0)
    assert pos.r_basis == pytest.approx(1025.0)
    # Marked at 51,000 the account is up 0.1 * 975 minus the fee.
    assert b.equity({"BTC/USDT": 51000.0}) == pytest.approx(10000 + 97.5 - 5.0025)
    # Sell at 52,000: fill 51,974, fee 5.1974.
    fill, trade = b.close("BTC/USDT", 52000.0, t=2.0)
    assert fill.price == pytest.approx(51974.0) and fill.fee == pytest.approx(5.1974)
    pnl = 0.1 * (51974.0 - 50025.0) - 5.0025 - 5.1974
    assert trade.pnl == pytest.approx(pnl) and trade.side == "long" and trade.exit_reason == "close"
    assert trade.r == pytest.approx(pnl / (1025.0 * 0.1))
    assert b.position("BTC/USDT") is None
    assert b.account.cash == pytest.approx(10000 + pnl)
    assert b.equity({}) == pytest.approx(10000 + pnl)


def test_short_round_trip_and_equity_identity():
    b = broker()
    fill, _ = b.market("ETH/USDT", "sell", 2.0, 3000.0, t=1.0, stop=3090.0)
    assert fill.price == pytest.approx(2998.5)  # a sell fills lower
    pos = b.position("ETH/USDT")
    assert pos.qty == pytest.approx(-2.0) and pos.side == "short"
    # Price falls to 2,900: a short gains.
    assert pos.unrealized(2900.0) == pytest.approx(2 * 98.5)
    assert pos.r_now(2900.0) == pytest.approx(98.5 / 91.5)
    assert b.equity({"ETH/USDT": 2900.0}) == pytest.approx(10000 + 197.0 - fill.fee)
    _, trade = b.close("ETH/USDT", 2900.0, t=2.0)
    assert trade.side == "short" and trade.pnl > 0
    assert b.equity({}) == pytest.approx(10000 + trade.pnl)


def test_equity_always_equals_start_plus_profit_minus_fees():
    b = broker()
    prices = {"BTC/USDT": 50000.0, "SOL/USDT": 150.0}
    steps = [
        ("BTC/USDT", "buy", 0.05, 50000.0),
        ("SOL/USDT", "sell", 10.0, 150.0),
        ("BTC/USDT", "buy", 0.03, 50500.0),
        ("SOL/USDT", "buy", 4.0, 147.0),
        ("BTC/USDT", "sell", 0.08, 51200.0),
        ("SOL/USDT", "buy", 6.0, 152.0),
    ]
    closed = 0.0
    for i, (sym, side, qty, price) in enumerate(steps):
        prices[sym] = price
        _, trade = b.market(sym, side, qty, price, t=float(i))
        if trade:
            closed += trade.pnl
        open_part = sum(p.unrealized(prices[s]) + p.realized for s, p in b.account.positions.items())
        assert b.equity(prices) == pytest.approx(10000 + closed + open_part)
    assert not b.account.positions
    assert b.account.realized == pytest.approx(closed)
    assert b.account.cash == pytest.approx(10000 + closed)


def test_adding_averages_the_entry_and_a_partial_close_banks_its_share():
    b = PaperBroker(None, 10000.0, fee_bps=0.0, slippage_bps=0.0)
    b.market("BTC/USDT", "buy", 0.1, 50000.0, t=1.0, stop=49000.0)
    b.market("BTC/USDT", "buy", 0.1, 52000.0, t=2.0, stop=50000.0)
    pos = b.position("BTC/USDT")
    assert pos.avg_price == pytest.approx(51000.0) and pos.qty == pytest.approx(0.2)
    assert pos.r_basis == pytest.approx(1000.0)  # re-based on the new stop
    _, trade = b.close("BTC/USDT", 53000.0, t=3.0, fraction=0.5)
    assert trade is None and b.position("BTC/USDT").qty == pytest.approx(0.1)
    assert b.position("BTC/USDT").realized == pytest.approx(200.0)
    _, trade = b.close("BTC/USDT", 51000.0, t=4.0)
    assert trade.pnl == pytest.approx(200.0) and trade.qty == pytest.approx(0.2)
    assert trade.r == pytest.approx(200.0 / (1000.0 * 0.2))


def test_stop_fills_at_the_worse_of_stop_and_price_and_target_at_its_price():
    b = PaperBroker(None, 10000.0, fee_bps=0.0, slippage_bps=0.0)
    b.market("BTC/USDT", "buy", 0.1, 50000.0, t=1.0, stop=49000.0, target=52000.0)
    assert b.on_price("BTC/USDT", 49500.0, t=2.0) == []
    ((fill, trade),) = b.on_price("BTC/USDT", 48800.0, t=3.0)  # gapped through the stop
    assert fill.reason == "stop" and fill.price == pytest.approx(48800.0)
    assert trade.r == pytest.approx(-1.2) and trade.exit_reason == "stop"

    b.market("BTC/USDT", "buy", 0.1, 50000.0, t=4.0, stop=49000.0, target=52000.0)
    ((fill, trade),) = b.on_price("BTC/USDT", 52300.0, t=5.0)
    assert fill.reason == "target" and fill.price == pytest.approx(52000.0)
    assert trade.r == pytest.approx(2.0)

    # A short: the stop is above, the target below.
    b.market("BTC/USDT", "sell", 0.1, 50000.0, t=6.0, stop=51000.0, target=48000.0)
    assert b.on_price("BTC/USDT", 50900.0, t=7.0) == []
    ((fill, trade),) = b.on_price("BTC/USDT", 51100.0, t=8.0)
    assert fill.side == "buy" and fill.price == pytest.approx(51100.0) and trade.r == pytest.approx(-1.1)


def test_the_same_client_id_never_fills_twice_and_flips_are_refused():
    b = broker()
    b.market("BTC/USDT", "buy", 0.1, 50000.0, t=1.0, client_id="abc")
    with pytest.raises(OrderError, match="already filled"):
        b.market("BTC/USDT", "buy", 0.1, 50000.0, t=2.0, client_id="abc")
    with pytest.raises(OrderError, match="flip"):
        b.market("BTC/USDT", "sell", 0.2, 50000.0, t=3.0)
    with pytest.raises(OrderError):
        b.market("BTC/USDT", "buy", 0.0, 50000.0, t=4.0)
    with pytest.raises(OrderError):
        b.close("ETH/USDT", 3000.0, t=5.0)
    assert b.position("BTC/USDT").qty == pytest.approx(0.1)


def test_account_survives_a_restart_and_the_file_is_private(tmp_path):
    b = broker(tmp_path)
    b.market("BTC/USDT", "buy", 0.1, 50000.0, t=1.0, stop=49000.0, setup="pullback")
    b.halt("test", 5.0)
    again = broker(tmp_path)
    pos = again.position("BTC/USDT")
    assert pos.qty == pytest.approx(0.1) and pos.stop == 49000.0 and pos.setup == "pullback"
    assert again.account.halted and again.account.halt_reason == "test"
    assert again.account.cash == pytest.approx(b.account.cash)
    import os
    import sys

    if sys.platform != "win32":
        assert os.stat(tmp_path / "account.json").st_mode & 0o077 == 0


def test_a_damaged_account_file_is_reported_not_replaced(tmp_path):
    (tmp_path / "account.json").write_text("{not json")
    with pytest.raises(OrderError, match="cannot be read"):
        broker(tmp_path)
    assert (tmp_path / "account.json").read_text() == "{not json"


def test_day_and_week_marks_roll_on_the_feed_clock():
    b = broker()
    monday = 1797206400.0  # 2026-12-14 00:00 UTC, a Monday
    b.roll_marks(monday + 3600, 10000.0)
    assert b.account.day == "2026-12-14"
    b.roll_marks(monday + 7200, 9800.0)  # same day: the mark stays
    assert b.account.day_start_equity == 10000.0
    b.roll_marks(monday + 86400 + 60, 9800.0)  # Tuesday
    assert b.account.day == "2026-12-15" and b.account.day_start_equity == 9800.0
    assert b.account.week_start_equity == 10000.0  # same week
    b.roll_marks(monday + 7 * 86400 + 60, 9900.0)  # next Monday
    assert b.account.week_start_equity == 9900.0
    b.roll_marks(monday + 7 * 86400 + 120, 10400.0)
    assert b.account.peak_equity == 10400.0
