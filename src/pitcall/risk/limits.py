"""RISK_LIMITS.yaml: the hard limits, loaded and validated.

The limits live in a file and in code, never in a prompt. A file that cannot
be read, has an unknown setting or a value out of range raises `LimitsError`,
and the desk refuses every new trade until it is fixed (fail closed).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from importlib import resources
from pathlib import Path

import yaml

FILENAME = "RISK_LIMITS.yaml"


class LimitsError(ValueError):
    pass


@dataclass(frozen=True)
class Limits:
    starting_equity: float = 10000.0
    fee_bps: float = 10.0
    slippage_bps: float = 5.0
    risk_per_trade_pct: float = 0.5
    max_risk_per_trade_pct: float = 1.0
    default_stop_atr: float = 2.0
    default_target_r: float = 2.0
    min_stop_distance_pct: float = 0.1
    max_stop_distance_pct: float = 20.0
    max_position_pct: float = 40.0
    max_gross_exposure_pct: float = 100.0
    max_net_exposure_pct: float = 100.0
    max_open_positions: int = 5
    max_open_risk_pct: float = 3.0
    daily_loss_limit_pct: float = 2.0
    weekly_loss_limit_pct: float = 5.0
    hard_drawdown_pct: float = 15.0
    stale_data_seconds: float = 30.0
    duplicate_window_seconds: float = 10.0
    confirm_above_position_pct: float = 25.0
    confirm_when_warnings: int = 2
    allowed_symbols: tuple[str, ...] = field(default_factory=tuple)
    restricted_symbols: tuple[str, ...] = field(default_factory=tuple)


# name -> (low, high), both inclusive
_RANGES: dict[str, tuple[float, float]] = {
    "starting_equity": (1.0, 1e12),
    "fee_bps": (0.0, 500.0),
    "slippage_bps": (0.0, 500.0),
    "risk_per_trade_pct": (0.01, 100.0),
    "max_risk_per_trade_pct": (0.01, 100.0),
    "default_stop_atr": (0.1, 20.0),
    "default_target_r": (0.1, 50.0),
    "min_stop_distance_pct": (0.0, 50.0),
    "max_stop_distance_pct": (0.1, 100.0),
    "max_position_pct": (0.1, 1000.0),
    "max_gross_exposure_pct": (0.1, 1000.0),
    "max_net_exposure_pct": (0.1, 1000.0),
    "max_open_positions": (1, 1000),
    "max_open_risk_pct": (0.01, 100.0),
    "daily_loss_limit_pct": (0.01, 100.0),
    "weekly_loss_limit_pct": (0.01, 100.0),
    "hard_drawdown_pct": (0.1, 100.0),
    "stale_data_seconds": (1.0, 86400.0),
    "duplicate_window_seconds": (0.0, 3600.0),
    "confirm_above_position_pct": (0.0, 1000.0),
    "confirm_when_warnings": (1, 100),
}
_INTS = {"max_open_positions", "confirm_when_warnings"}
_LISTS = {"allowed_symbols", "restricted_symbols"}


def default_text() -> str:
    return resources.files("pitcall.risk").joinpath("default_limits.yaml").read_text(encoding="utf-8")


def parse_limits(text: str, source: str = FILENAME) -> Limits:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise LimitsError(f"{source} is not valid YAML: {exc}") from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise LimitsError(f"{source} must be a list of settings (name: value)")
    known = {f.name for f in fields(Limits)}
    unknown = sorted(set(map(str, data)) - known)
    if unknown:
        raise LimitsError(f"{source} has unknown settings: {', '.join(unknown)}")
    values: dict = {}
    for name, raw in data.items():
        if name in _LISTS:
            if raw is None:
                raw = []
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                raise LimitsError(f"{name} in {source} must be a list of symbols such as [BTC/USDT, ETH/USDT]")
            from ..market.symbols import canonical

            try:
                values[name] = tuple(canonical(x) for x in raw)
            except ValueError as exc:
                raise LimitsError(f"{name} in {source}: {exc}") from None
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise LimitsError(f"{name} in {source} must be a number, got {raw!r}")
        low, high = _RANGES[name]
        if not low <= raw <= high:
            raise LimitsError(f"{name} in {source} must be between {low:g} and {high:g}, got {raw:g}")
        if name in _INTS:
            if raw != int(raw):
                raise LimitsError(f"{name} in {source} must be a whole number, got {raw!r}")
            values[name] = int(raw)
        else:
            values[name] = float(raw)
    limits = Limits(**values)
    if limits.risk_per_trade_pct > limits.max_risk_per_trade_pct:
        raise LimitsError(
            f"risk_per_trade_pct ({limits.risk_per_trade_pct:g}) is above max_risk_per_trade_pct "
            f"({limits.max_risk_per_trade_pct:g}) in {source}"
        )
    if limits.min_stop_distance_pct >= limits.max_stop_distance_pct:
        raise LimitsError(f"min_stop_distance_pct must be below max_stop_distance_pct in {source}")
    return limits


def load_limits(home: str | Path) -> Limits:
    """Read RISK_LIMITS.yaml from `home`, writing the documented defaults
    there on first use."""
    path = Path(home) / FILENAME
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(default_text(), encoding="utf-8")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LimitsError(f"cannot read {path}: {exc}") from None
    return parse_limits(text, str(path))
