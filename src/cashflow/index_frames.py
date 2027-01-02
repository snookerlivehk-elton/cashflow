"""Precomputed 區間資金 and 累計名次 boards for the timeline of a sealed race.

區間資金 is built for every frame. 累計名次 barely moves between frames, so it
is built only at the timeline nodes, and each frame points at the latest node
at or before it. The last frame uses the whole series, as the page does by
default. Repeated boards are stored once.
"""

from __future__ import annotations

import json
import time
from bisect import bisect_right
from typing import Any

from .fund_bars import pack_bars, segment_starts, t30_frame
from .fund_board import fund_timeline, snapshots_through
from .index_cache import IndexCache, cached
from .leaderboard import build_live_leaderboard
from .models import OddsSnapshot
from .pool_index import POOL_LABELS, build_pool_index
from .rank_points import build_interval_rank_points
from .ranking import window_seconds
from .sampling import BASELINE_PENDING_ZH
from .seal import resolve_seal

CATEGORIES = ("", *POOL_LABELS)
INTERVAL_KEYS = (
    "horse", "delta_investment_est", "share_of_delta_pool", "odds_t1", "odds_t2",
)
COMBINED_KEYS = INTERVAL_KEYS + ("delta_win", "delta_pla", "delta_combo", "shortened")
# Frames asked for one at a time; kept apart so stepping cannot empty INDEX_CACHE.
_STEP_CACHE = IndexCache(64)


class _Table:
    def __init__(self) -> None:
        self.rows: list[Any] = []
        self._seen: dict[str, int] = {}

    def add(self, value: Any) -> int:
        key = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        idx = self._seen.get(key)
        if idx is None:
            idx = self._seen[key] = len(self.rows)
            self.rows.append(value)
        return idx


def combined_interval(snaps: list[OddsSnapshot]) -> dict[str, Any]:
    """The part of ``/api/leaderboard`` the interval table draws."""
    if len(snaps) < 2:
        return {"window": None, "delta_pool": 0.0, "leaderboard": []}
    board = build_live_leaderboard(snaps)
    if board is None:
        return {
            "window": {"t1": snaps[-2].fetched_at, "t2": snaps[-1].fetched_at},
            "delta_pool": (snaps[-1].pool_win - snaps[-2].pool_win)
            + (snaps[-1].pool_pla - snaps[-2].pool_pla),
            "leaderboard": [],
        }
    return board.to_dict()


def pack_interval(board: dict[str, Any], keys: tuple[str, ...]) -> list[Any]:
    """``rate_per_sec`` is left out; the page divides by the stored duration."""
    win = board.get("window") or {}
    t1, t2 = win.get("t1"), win.get("t2")
    span = max(window_seconds(t1, t2, fallback=5.0), 1.0) if t1 and t2 else None
    return [
        t1, t2, board.get("delta_pool"), board.get("empty_reason"), span,
        [[row.get(k) for k in keys] for row in board.get("leaderboard") or []],
    ]


def pack_points(board: dict[str, Any]) -> list[Any]:
    return [
        board.get("usable_intervals") or 0, bool(board.get("frozen")), board.get("empty_reason"),
        [[row["horse"], row["points"], row["late_points"], row["odds_win"]]
         for row in board.get("leaderboard") or []],
    ]


def frame_intervals(snaps: list[OddsSnapshot]) -> list[list[Any]]:
    """Packed 區間資金 of 合併 and each pool."""
    pools = build_pool_index(snaps, with_points=False)["pools"]
    return [pack_interval(combined_interval(snaps), COMBINED_KEYS)] + [
        pack_interval(pools[pool]["interval"], INTERVAL_KEYS) for pool in POOL_LABELS
    ]


def node_points(snaps: list[OddsSnapshot]) -> list[list[Any]]:
    """Packed 累計名次 of 合併 and each pool."""
    pools = build_pool_index(snaps)["pools"]
    return [pack_points(build_interval_rank_points(snaps))] + [
        pack_points(pools[pool]["rank_points"]) for pool in POOL_LABELS
    ]


def build_index_frames(
    snaps: list[OddsSnapshot], timeline: dict[str, Any], *, scene: int, date_id: int, duty: float = 1.0
) -> dict[str, Any]:
    snaps = sorted(snaps, key=lambda s: s.fetched_at)
    stamps = [s.fetched_at for s in snaps]
    times = timeline["frames"]

    def scope_at(i: int) -> list[OddsSnapshot]:
        return snaps if i == len(times) - 1 else snaps[: bisect_right(stamps, times[i])]

    # Nodes sharing a frame collapse into the later one, as the timeline highlights it.
    at_frame = {n["fetched_at"]: n["label"] for n in timeline["nodes"] if n.get("fetched_at")}
    nodes: list[list[Any]] = []
    intervals = _Table()
    frames = []
    bars = []
    starts = segment_starts(timeline)
    t30 = t30_frame(timeline)
    for i, at in enumerate(times):
        began = time.monotonic()
        scope = scope_at(i)
        if at in at_frame:
            nodes.append([at_frame[at], at, node_points(scope)])
        frames.append([
            len(nodes) - 1 if nodes else None,
            [intervals.add(iv) for iv in frame_intervals(scope)],
        ])
        bars.append(pack_bars(scope, starts, t30))
        if duty < 1.0:
            time.sleep((time.monotonic() - began) * (1.0 / duty - 1.0))
    return {
        "ready": True,
        "date_id": date_id,
        "scene_num": scene,
        "timeline": timeline,
        "categories": list(CATEGORIES),
        "interval_keys": list(COMBINED_KEYS),
        "intervals": intervals.rows,
        "nodes": nodes,
        "frames": frames,
        "bars": bars,
    }


def build_index_step(snaps: list[OddsSnapshot], at: str | None = None) -> dict[str, Any]:
    """One frame on demand, for an open race or before its frames are built.

    Without ``at`` this is the latest bars and the timeline. With ``at`` it
    adds the same boards ``/api/index-frames`` holds for that frame.
    """
    timeline = cached("fund_timeline", snaps, lambda: fund_timeline(snaps))
    out: dict[str, Any] = {
        "sealed": bool(snaps) and bool(resolve_seal(snaps).sealed),
        "timeline": timeline,
        "categories": list(CATEGORIES),
        "interval_keys": list(COMBINED_KEYS),
        "at": at or None,
        "empty_reason": BASELINE_PENDING_ZH if snaps else "尚無快照",
    }
    starts = segment_starts(timeline)
    t30 = t30_frame(timeline)

    def bars_of(series: list[OddsSnapshot]) -> list[Any] | None:
        # Later nodes leave the key of an earlier frame unchanged.
        last = max((s.fetched_at for s in series), default="")
        known = tuple(s for s in starts if s[0] < last)
        return _STEP_CACHE.get("bars", series, lambda: pack_bars(series, starts, t30), (known, t30 if t30 and t30 < last else None))

    if not at:
        out["bars"] = bars_of(snaps)
        return out
    ordered = sorted(snaps, key=lambda s: s.fetched_at)
    scope = snapshots_through(ordered, at)
    out["bars"] = bars_of(scope)
    out["intervals"] = _STEP_CACHE.get("intervals", scope, lambda: frame_intervals(scope))
    passed = [n for n in timeline["nodes"] if n.get("fetched_at") and n["fetched_at"] <= at]
    out["node"] = None
    if passed:
        node = max(reversed(passed), key=lambda n: n["fetched_at"])
        then = snapshots_through(ordered, node["fetched_at"])
        out["node"] = [node["label"], node["fetched_at"],
                       _STEP_CACHE.get("points", then, lambda: node_points(then))]
    return out
