"""Bounded in-memory cache for pure index builders.

An entry is found by builder, race, latest snapshot time and arguments, and
is reused only when every snapshot in the series is the same as before,
including combination money and in-memory marks. Callers always get their
own copy, so editing a result never reaches the cache.
"""

from __future__ import annotations

import pickle
import threading
from collections import OrderedDict
from typing import Any, Callable, Hashable

from .models import OddsSnapshot

MAX_ENTRIES = 256


def _same_snapshot(a: OddsSnapshot, b: OddsSnapshot) -> bool:
    if a is b:
        return True
    # Store rows share their odds dicts across loads; compare those cheaply first.
    if a.win is b.win and a.pla is b.pla and a.pool is b.pool:
        return (
            (a.combo is b.combo or a.combo == b.combo)
            and a.fetched_at == b.fetched_at
            and a.lifecycle == b.lifecycle
            and a.scene_status == b.scene_status
            and a.focus_type == b.focus_type
            and a.stagnant_win_frames == b.stagnant_win_frames
            and a.date_id == b.date_id
            and a.scene_num == b.scene_num
            and (a.time_bar is b.time_bar or a.time_bar == b.time_bar)
            and (a.raw_meta is b.raw_meta or a.raw_meta == b.raw_meta)
        )
    return a == b and a.combo == b.combo


def _same_series(a: tuple[OddsSnapshot, ...], b: list[OddsSnapshot]) -> bool:
    return len(a) == len(b) and all(_same_snapshot(x, y) for x, y in zip(a, b))


class IndexCache:
    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[Hashable, tuple[tuple[OddsSnapshot, ...], bytes]] = OrderedDict()
        self._building: dict[Hashable, threading.Lock] = {}

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def _lookup(self, key: Hashable, snaps: list[OddsSnapshot]) -> bytes | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
        if not _same_series(entry[0], snaps):
            return None
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
        return entry[1]

    def get(self, name: str, snaps: list[OddsSnapshot], build: Callable[[], Any], args: Hashable = ()) -> Any:
        if not snaps or self.max_entries <= 0:
            return build()
        last = snaps[-1]
        key = (name, last.date_id, last.scene_num, last.fetched_at, len(snaps), snaps[0].fetched_at, args)
        blob = self._lookup(key, snaps)
        if blob is not None:
            return pickle.loads(blob)
        with self._lock:
            gate = self._building.setdefault(key, threading.Lock())
        try:
            with gate:
                blob = self._lookup(key, snaps)
                if blob is not None:
                    return pickle.loads(blob)
                value = build()
                blob = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
                with self._lock:
                    self._entries[key] = (tuple(snaps), blob)
                    self._entries.move_to_end(key)
                    while len(self._entries) > self.max_entries:
                        self._entries.popitem(last=False)
                return value
        finally:
            with self._lock:
                if self._building.get(key) is gate:
                    del self._building[key]


INDEX_CACHE = IndexCache()
cached = INDEX_CACHE.get


# Cached entry points for the existing pure builders. Imports stay local so
# the builders' own modules can use this cache.


def cached_rank_points(snaps: list[OddsSnapshot]) -> dict[str, Any]:
    from .rank_points import build_interval_rank_points

    return cached("rank_points", snaps, lambda: build_interval_rank_points(snaps))


def cached_index_boards(snaps: list[OddsSnapshot]) -> dict[str, Any]:
    from .index_boards import build_index_boards

    return cached("index_boards", snaps, lambda: build_index_boards(snaps))


def cached_anomaly_boards(snaps: list[OddsSnapshot], *, date_id: int | None = None) -> dict[str, Any]:
    from .anomalies import build_anomaly_boards

    return cached("anomalies", snaps, lambda: build_anomaly_boards(snaps, date_id=date_id), date_id)


def cached_checkpoint_board(snaps: list[OddsSnapshot], **kwargs: Any):
    from .checkpoints import build_checkpoint_board

    return cached(
        "checkpoint_board",
        snaps,
        lambda: build_checkpoint_board(snaps, **kwargs),
        tuple(sorted(kwargs.items())),
    )


# Per-interval reuse while one process builds every frame of a single race.
# Off in the web server; only the fund-frames worker turns it on.
_INTERVALS: dict[Hashable, tuple[OddsSnapshot, OddsSnapshot, Any]] | None = None


def reuse_intervals(enabled: bool) -> None:
    global _INTERVALS
    _INTERVALS = {} if enabled else None


def interval_cached(name: str, t1: OddsSnapshot, t2: OddsSnapshot, build: Callable[[], Any], args: Hashable = ()) -> Any:
    """Reuse one interval's result. Callers must not edit the returned value."""
    memo = _INTERVALS
    if memo is None:
        return build()
    key = (name, id(t1), id(t2), args)
    hit = memo.get(key)
    if hit is None:
        # Holding both snapshots keeps their ids from being reused.
        hit = memo[key] = (t1, t2, build())
    return hit[2]
