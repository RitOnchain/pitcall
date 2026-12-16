"""The risk gate, the limits file and sizing.

Every limit in RISK_LIMITS.yaml has an order here that it refuses (or, for
the confirm rules, holds for confirmation). `test_every_limit_has_a_test`
fails when a limit is added without one.
"""

from dataclasses import fields, replace

import pytest

from pitcall.risk.gate import AccountView, OrderIntent, check_order, must_kill, size_multiplier
from pitcall.risk.limits import Limits, LimitsError, default_text, load_limits, parse_limits
from pitcall.risk.sizing import SizingError, round_qty, size_trade

L = Limits()


def view(**kw) -> AccountView:
    base = dict(equity=10000.0, gross_exposure=0.0, net_exposure=0.0, open_risk=0.0, open_positions=0)
    base.update(kw)
    return AccountView(**base)


def order(**kw) -> OrderIntent:
    # 0.02 BTC at 50,000 with a stop 2% away: $1,000 notional (10%), $20 risk (0.2%).
    base = dict(id="o1", symbol="BTC/USDT", side="buy", qty=0.02, price=50000.0, stop=49000.0)
    base.update(kw)
    return OrderIntent(**base)


def run(intent=None, account=None, limits=L, **kw):
    kw.setdefault("quote_age", 1.0)
    return check_order(intent or order(), account or view(), limits, **kw)


def failed(verdict):
    return {c.name for c in verdict.checks if not c.ok}


def test_a_sane_order_is_allowed_and_every_check_is_listed():
    v = run()
    assert v.action == "allow" and not failed(v)
    assert len(v.checks) >= 15 and v.reasons == []


# limit name -> (verdict, how to build an order that breaks only that limit)
CASES = {
    "max_risk_per_trade_pct": ("deny", dict(intent=order(stop=43000.0))),  # 0.02 * 7,000 = $140 = 1.4%
    "max_position_pct": ("deny", dict(intent=order(qty=0.09, stop=49900.0))),  # $4,500 = 45%
    "max_gross_exposure_pct": ("deny", dict(account=view(gross_exposure=9500.0, net_exposure=0.0, open_positions=2))),
    "max_net_exposure_pct": (
        "deny",
        dict(
            account=view(gross_exposure=9500.0, net_exposure=9500.0, open_positions=1),
            limits=replace(L, max_gross_exposure_pct=300.0),
        ),
    ),
    "max_open_positions": ("deny", dict(account=view(open_positions=5))),
    "max_open_risk_pct": ("deny", dict(account=view(open_risk=290.0, open_positions=3))),  # 2.9% + 0.2%
    "daily_loss_limit_pct": ("deny", dict(account=view(day_pnl_pct=-2.0))),
    "hard_drawdown_pct": ("deny", dict(account=view(drawdown_pct=15.0))),
    "stale_data_seconds": ("deny", dict(quote_age=31.0)),
    "min_stop_distance_pct": ("deny", dict(intent=order(stop=49990.0))),  # 0.02% away
    "max_stop_distance_pct": ("deny", dict(intent=order(qty=0.001, stop=39000.0))),  # 22% away
    "restricted_symbols": ("deny", dict(limits=replace(L, restricted_symbols=("BTC/USDT",)))),
    "allowed_symbols": ("deny", dict(limits=replace(L, allowed_symbols=("ETH/USDT",)))),
    "confirm_above_position_pct": ("confirm", dict(intent=order(qty=0.06, stop=49600.0))),  # 30%, risk 0.24%
    "duplicate_window_seconds": ("confirm", dict(recent=[(95.0, "BTC/USDT", "buy", 0.02)], now=100.0)),
    "confirm_when_warnings": ("confirm", dict(warnings=2)),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_each_limit_stops_the_order_that_breaks_it(name):
    action, kw = CASES[name]
    v = run(**kw)
    assert v.action == action, (name, failed(v))
    at_level = {c.name for c in v.checks if not c.ok and c.level == action}
    assert at_level == {name}, "the case must break exactly one limit at this level"
    assert v.reasons and all(isinstance(r, str) and r for r in v.reasons)


# Limits that are not gate checks, and the test that covers each.
ELSEWHERE = {
    "starting_equity": "test_desk.py::test_a_new_account_starts_with_the_configured_equity",
    "fee_bps": "test_paper.py::test_long_round_trip_matches_hand_arithmetic",
    "slippage_bps": "test_paper.py::test_long_round_trip_matches_hand_arithmetic",
    "risk_per_trade_pct": "test_default_risk_comes_from_the_limits",
    "default_stop_atr": "test_desk.py::test_a_bare_buy_gets_a_size_and_a_stop_from_the_copilot",
    "default_target_r": "test_copilot.py::test_brief_reference_target_uses_default_target_r",
    "weekly_loss_limit_pct": "test_weekly_loss_halves_the_size",
}


def test_every_limit_has_a_test():
    names = {f.name for f in fields(Limits)}
    assert names == set(CASES) | set(ELSEWHERE), names ^ (set(CASES) | set(ELSEWHERE))


def test_limits_at_the_boundary_pass():
    # Exactly at a limit is inside it.
    assert run(intent=order(qty=0.05, stop=48000.0)).action == "allow"  # 25% of the account, 1.0% risk
    assert run(account=view(day_pnl_pct=-1.99)).action == "allow"
    assert run(quote_age=30.0).action == "allow"


def test_wrong_side_stop_missing_stop_and_opposite_position_are_refused():
    assert "stop_side" in failed(run(intent=order(stop=51000.0)))
    assert "stop_side" in failed(run(intent=order(side="sell", stop=49000.0)))
    assert run(intent=order(side="sell", stop=51000.0)).action == "allow"
    v = run(intent=order(stop=None))
    assert v.action == "deny" and "stop" in failed(v)
    v = run(intent=order(side="sell", stop=51000.0), account=view(position_qty=0.1, open_positions=1))
    assert v.action == "deny" and "same_direction" in failed(v)


def test_halt_refuses_entries_but_never_exits():
    halted = view(halted=True, halt_reason="kill switch", day_pnl_pct=-9.0, drawdown_pct=40.0)
    v = run(account=halted)
    assert v.action == "deny" and "halted" in failed(v)
    out = run(intent=order(side="sell", stop=None, reduce_only=True), account=halted, quote_age=9999.0)
    assert out.action == "allow"


def test_a_model_written_order_always_waits_for_confirmation():
    v = run(intent=order(origin="model"))
    assert v.action == "confirm" and failed(v) == {"origin"}
    # A model cannot turn a refusal into a question.
    v = run(intent=order(origin="model", qty=0.09, stop=49900.0))
    assert v.action == "deny"


def test_a_broken_limits_file_refuses_everything_new():
    v = check_order(order(), view(), None, quote_age=1.0, limits_error="bad yaml")
    assert v.action == "deny" and "bad yaml" in v.reasons[0]
    out = check_order(order(reduce_only=True), view(), None, quote_age=1.0)
    assert out.action == "allow"


def test_ladder_rungs():
    assert size_multiplier(view(week_pnl_pct=-4.9), L) == 1.0
    assert size_multiplier(view(week_pnl_pct=-5.0), L) == 0.5
    assert not must_kill(view(drawdown_pct=14.9), L)
    assert must_kill(view(drawdown_pct=15.0), L)
    assert not must_kill(view(drawdown_pct=30.0, halted=True), L)  # already halted


# ---- sizing ----


def test_default_risk_comes_from_the_limits():
    s = size_trade(10000.0, 50000.0, 49000.0, L)
    # 0.5% of 10,000 = $50; $50 / 1,000 = 0.05 BTC = $2,500 notional (25%).
    assert s.qty == pytest.approx(0.05) and s.risk_usd == pytest.approx(50.0)
    assert s.risk_pct == pytest.approx(0.5) and s.capped_by == "" and len(s.log) == 2


def test_size_is_cut_to_the_position_cap_and_says_so():
    s = size_trade(10000.0, 50000.0, 49500.0, L, risk_pct=1.0)  # uncapped: 0.2 BTC = 100%
    assert s.qty == pytest.approx(0.08) and s.capped_by == "max_position_pct"  # 40% of the account
    assert s.risk_pct == pytest.approx(0.4)
    assert "max_position_pct" in s.log[-1]


def test_weekly_loss_halves_the_size():
    s = size_trade(10000.0, 50000.0, 48000.0, L, multiplier=0.5)
    # $50 / 2,000 = 0.025, halved = 0.0125.
    assert s.qty == pytest.approx(0.0125) and s.capped_by == "weekly_loss_limit_pct"


def test_explicit_quantity_and_notional_are_not_changed():
    assert size_trade(10000.0, 50000.0, 49000.0, L, qty=0.3).qty == pytest.approx(0.3)
    s = size_trade(10000.0, 150.0, 147.0, L, notional=600.0)
    assert s.qty == pytest.approx(4.0) and s.risk_usd == pytest.approx(12.0)


def test_sizing_refuses_nonsense():
    with pytest.raises(SizingError):
        size_trade(10000.0, 50000.0, 50000.0, L)
    with pytest.raises(SizingError):
        size_trade(0.0, 50000.0, 49000.0, L)
    with pytest.raises(SizingError, match="rounds to zero"):
        size_trade(100.0, 50000.0, 30000.0, L, risk_pct=0.01)


def test_quantities_round_down_never_up():
    assert round_qty(0.123456789, 60000.0) == pytest.approx(0.12345)
    assert round_qty(1.23456, 3000.0) == pytest.approx(1.2345)
    assert round_qty(12.3456, 150.0) == pytest.approx(12.3456)
    assert round_qty(123.456, 5.0) == pytest.approx(123.45)
    assert round_qty(1234.56, 0.15) == pytest.approx(1234.0)
    assert round_qty(-1.0, 5.0) == 0.0


# ---- the limits file ----


def test_the_packaged_defaults_parse_and_match_the_dataclass():
    assert parse_limits(default_text()) == Limits()


def test_first_use_writes_the_documented_file(tmp_path):
    limits = load_limits(tmp_path)
    assert limits == Limits()
    text = (tmp_path / "RISK_LIMITS.yaml").read_text()
    assert "hard_drawdown_pct" in text and text.startswith("# Pitcall risk limits")


@pytest.mark.parametrize(
    "text, match",
    [
        ("max_position_pct: lots", "must be a number"),
        ("max_position_pct: -5", "between"),
        ("max_open_positions: 2.5", "whole number"),
        ("max_leverage: 3", "unknown settings: max_leverage"),
        ("risk_per_trade_pct: 2\nmax_risk_per_trade_pct: 1", "above max_risk_per_trade_pct"),
        ("allowed_symbols: BTC", "list of symbols"),
        ("restricted_symbols: ['not a symbol!!']", "not a symbol"),
        ("- a\n- b", "list of settings"),
        ("a: [1, 2", "not valid YAML"),
        ("daily_loss_limit_pct: true", "must be a number"),
        ("daily_loss_limit_pct: .nan", "must be a number"),
    ],
)
def test_invalid_limits_are_refused_with_a_reason(text, match):
    with pytest.raises(LimitsError, match=match):
        parse_limits(text)


def test_symbols_in_the_file_are_normalised():
    limits = parse_limits("allowed_symbols: [btc, ETH/USDT, solusdt]")
    assert limits.allowed_symbols == ("BTC/USDT", "ETH/USDT", "SOL/USDT")
