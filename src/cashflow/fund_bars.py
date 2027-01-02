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
from .pool_index import POOL_LABELS, pool_flows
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


def segment_starts(timeline: dict[str, Any]) -> list[tuple[str, str]]:
    """``(fetched_at, label)`` where segments begin: the first frame, then each node."""
    frames = timeline.get("frames") or []
    if not frames:
        return []
    starts = {frames[0]: "起點"}
    for node in timeline.get("nodes") or []:
        if node.get("fetched_at"):
            starts[node["fetched_at"]] = node["label"]
    return sorted(starts.items())


def segment_start(starts: list[tuple[str, str]], at: str) -> tuple[str, str] | None:
    """The latest start strictly before ``at``, so T5 shows T10 to T5."""
    found = None
    for start in starts:
        if start[0] >= at:
            break
        found = start
    return found


def _segment(scope: list[OddsSnapshot], start: tuple[str, str] | None, horses: list[str]) -> list[Any] | None:
    """``[label, from, cells]``; each cell is ``[inflow, held_at_start]`` or None."""
    if start is None:
        return None
    now = scope[-1]
    begin = next((s for s in reversed(scope) if s.fetched_at <= start[0]), None)
    if begin is None or begin.fetched_at >= now.fetched_at:
        return None
    before, after = _amounts(begin, horses)[1:], _amounts(now, horses)[1:]
    total_in, total_held = [0.0] * len(horses), [0.0] * len(horses)
    used = False
    cells: list[Any] = []
    for pool, held, cur in zip(POOL_LABELS, before, after):
        if all(v is None for v in held) or all(v is None for v in cur):
            cells.append(None)
            continue
        flows, delta = pool_flows(begin, now, pool)
        if delta <= 0 or not flows:
            cells.append(None)
            continue
        inflow = [max(0.0, float(flows.get(h, 0.0))) for h in horses]
        base = [float(v or 0.0) for v in held]
        used = True
        total_in = [a + b for a, b in zip(total_in, inflow)]
        total_held = [a + b for a, b in zip(total_held, base)]
        cells.append([_whole(inflow), _whole(base)])
    cells.insert(0, [_whole(total_in), _whole(total_held)] if used else None)
    return [start[1], begin.fetched_at, cells]


def t30_frame(timeline: dict[str, Any]) -> str | None:
    """Frame of the T30 node; the first frame when recording began later."""
    node = next((n for n in timeline.get("nodes") or [] if n["key"] == "T-30"), None)
    if node is None:
        return None
    if node.get("fetched_at"):
        return node["fetched_at"]
    frames = timeline.get("frames") or []
    return frames[0] if node.get("status") == "missing" and frames else None


def _before_t30(scope: list[OddsSnapshot], t30: str | None, horses: list[str]) -> list[Any] | None:
    """``[at, held]`` at T30, or None up to and including T30 itself."""
    if t30 is None or scope[-1].fetched_at <= t30:
        return None
    snap = next((s for s in reversed(scope) if s.fetched_at <= t30), None)
    return None if snap is None else [snap.fetched_at, [_whole(v) for v in _amounts(snap, horses)]]


def pack_bars(
    snapshots: list[OddsSnapshot], starts: list[tuple[str, str]] | None = None, t30: str | None = None
) -> list[Any] | None:
    """``[as_of, ref_at, lookback, horses, cells, odds, segment, t30]`` of the latest frame.

    ``cells`` holds, for 合併 and each pool in ``CATEGORIES`` order,
    ``[now, ref, marks]`` or None when that pool has no split. ``marks`` is
    one digit per horse: 0 none, 1 異常, 2 非常異常. ``odds`` are the 獨贏
    odds of this frame, ``segment`` the inflow since the previous node and
    ``t30`` the holdings at T30 once the frame is past it.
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
    odds = [odds_above_one(now.win.get(h)) for h in horses]
    segment = _segment(scope, segment_start(starts or [], now.fetched_at), horses)
    return [now.fetched_at, None if ref is None else ref.fetched_at, lookback, horses, cells, odds, segment,
            _before_t30(scope, t30, horses)]
