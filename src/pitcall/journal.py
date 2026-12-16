"""The journal: an append-only record of everything said, decided and filled.

One JSON object per line in journal.jsonl, readable only by you. Nothing is
ever rewritten or sent anywhere. Each line has `t` (the feed's clock, epoch
seconds), `type` and its fields:

    heard     what you said or typed
    command   the command line it became, and who wrote it (user or model)
    brief     the co-pilot's context for a trade
    verdict   the risk gate's answer, with every check
    fill      a paper fill
    trade     a finished round trip, with profit in dollars and in R
    nudge     something the co-pilot said unprompted
    halt, resume, error

`stats` and the co-pilot's behaviour notes are computed from the `trade`
and `fill` lines, so they survive restarts.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any

FILENAME = "journal.jsonl"


class Journal:
    def __init__(self, path: str | Path | None = None):
        """`path` None keeps the journal in memory only (tests, the demo)."""
        self.path = Path(path) if path else None
        self._memory: list[dict[str, Any]] = []
        self._trades: list[dict[str, Any]] | None = None
        self._entries: list[dict[str, Any]] | None = None
        if self.path:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def write(self, type_: str, t: float, **fields: Any) -> dict[str, Any]:
        rec = {"t": round(t, 3), "type": type_}
        for key, value in fields.items():
            rec[key] = asdict(value) if is_dataclass(value) and not isinstance(value, type) else value
        if self.path:
            fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
        else:
            self._memory.append(rec)
        if type_ == "trade" and self._trades is not None:
            self._trades.append(rec)
        if type_ == "fill" and self._entries is not None and rec.get("opens"):
            self._entries.append(rec)
        return rec

    def read(self) -> Iterator[dict[str, Any]]:
        """Every record in order. A damaged line (an interrupted write) is skipped."""
        if not self.path:
            yield from list(self._memory)
            return
        if not self.path.is_file():
            return
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec

    def tail(self, n: int = 20, types: tuple[str, ...] = ()) -> list[dict[str, Any]]:
        out = [r for r in self.read() if not types or r.get("type") in types]
        return out[-n:]

    def trades(self) -> list[dict[str, Any]]:
        if self._trades is None:
            self._trades = [r for r in self.read() if r.get("type") == "trade"]
        return self._trades

    def entries(self) -> list[dict[str, Any]]:
        """Fills that opened a position (for "how many trades this hour")."""
        if self._entries is None:
            self._entries = [r for r in self.read() if r.get("type") == "fill" and r.get("opens")]
        return self._entries


@dataclass
class SetupStats:
    setup: str
    n: int
    wins: int
    pnl: float
    total_r: float
    r_count: int  # trades that had a stop, so an R could be computed

    @property
    def win_rate(self) -> float:
        return self.wins / self.n if self.n else 0.0


def stats_by_setup(trades: list[dict[str, Any]]) -> list[SetupStats]:
    """Your own record per setup, best total R first, with an "all" row on top."""
    groups: dict[str, SetupStats] = {}
    for tr in trades:
        for key in ("all", tr.get("setup") or "untagged"):
            s = groups.setdefault(key, SetupStats(key, 0, 0, 0.0, 0.0, 0))
            s.n += 1
            s.wins += 1 if tr.get("pnl", 0.0) > 0 else 0
            s.pnl += tr.get("pnl", 0.0)
            if tr.get("r") is not None:
                s.total_r += tr["r"]
                s.r_count += 1
    rows = [s for k, s in groups.items() if k != "all"]
    rows.sort(key=lambda s: s.total_r, reverse=True)
    return ([groups["all"]] if "all" in groups else []) + rows
