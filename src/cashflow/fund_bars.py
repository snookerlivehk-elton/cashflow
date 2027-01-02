"""Packed per-horse holdings for the bar charts on the 區間資金指數 page.

Same holdings, comparison frame and alerts as the funds table, for 合併 and
each pool. Amounts are whole dollars. Display only; nothing is scored here.
"""

from __future__ import annotations

from typing import Any

from .anomalies import MAX_SHORT_INTERVAL_SEC
from .fund_board import (
    CATEGORY_KEYS,
    _category_money,
    _duration_sec,
    _has_combo_split,
    _holdings,
    _period_threshold,
    comparison_lookback_sec,
    reference_snapshot,
    rise_mark,
)
from .index_boards import odds_above_one
from .models import OddsSnapshot
from .ranking import horse_sort_key
from .sampling import sample_grid, scene_post_time
from .seal import sealed_view

_MARKS = {None: "0", "burst": "1", "large": "2"}


def _amounts(snap: OddsSnapshot, horses: list[str]) -> list[list[float | None]]:
    hold = _holdings(snap)
    split = _has_combo_split(snap)
    pools = [[_category_money(hold, key, h, split) for h in horses] for key in CATEGORY_KEYS]
    total = [sum(float(v) for v in parts if v is not None) for parts in zip(*pools)]
    return [total, *pools]


def _whole(values: list[float | None]) -> list[int | None]:
    return [None if v is None else round(v) for v in values]


def pack_bars(snapshots: list[OddsSnapshot]) -> list[Any] | None:
    """``[as_of, ref_at, lookback, horses, cells]`` of the latest frame.

    ``cells`` holds, for 合併 and each pool in ``CATEGORIES`` order,
    ``[now, ref, marks]`` or None when that pool has no split. ``marks`` is
    one digit per horse: 0 none, 1 異常, 2 非常異常.
    """
    snaps, seal = sealed_view(snapshots)
    if not snaps:
        return None
    grid = sample_grid(snaps, seal=seal)
    if grid.start is None:
        return None
    scope = snaps[: grid.end + 1]
    now = scope[grid.end]
    post_dt = grid.post_dt if grid.post_dt is not None else scene_post_time(snaps)
    lookback = comparison_lookback_sec(now, snaps, post_dt)
    ref = reference_snapshot(scope, now, lookback)
    duration = 0.0 if ref is None else _duration_sec(ref.fetched_at, now.fetched_at)
    threshold = None
    if ref is not None and 0 < duration <= MAX_SHORT_INTERVAL_SEC:
        threshold = _period_threshold(now, grid)

    horses = sorted((h for h in now.win if odds_above_one(now.win.get(h)) is not None), key=horse_sort_key)
    if not horses:
        return None
    current = _amounts(now, horses)
    before = None if ref is None else _amounts(ref, horses)
    if before is not None:
        # The funds table leaves 熱錢3' empty for a horse without odds then.
        before[0] = [
            v if odds_above_one(ref.win.get(h)) is not None else None for h, v in zip(horses, before[0])
        ]
    cells: list[Any] = []
    for c, values in enumerate(current):
        if all(v is None for v in values):
            cells.append(None)
            continue
        prev = [None] * len(horses) if before is None else before[c]
        marks = "".join(_MARKS[rise_mark(v, p, threshold, lookback)] for v, p in zip(values, prev))
        cells.append([_whole(values), _whole(prev), marks])
    return [now.fetched_at, None if ref is None else ref.fetched_at, lookback, horses, cells]
