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

from .leaderboard import build_live_leaderboard
from .models import OddsSnapshot
from .pool_index import POOL_LABELS, build_pool_index
from .rank_points import build_interval_rank_points
from .ranking import window_seconds

CATEGORIES = ("", *POOL_LABELS)
INTERVAL_KEYS = (
    "horse", "delta_investment_est", "share_of_delta_pool", "odds_t1", "odds_t2",
)
COMBINED_KEYS = INTERVAL_KEYS + ("delta_win", "delta_pla", "delta_combo", "shortened")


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
    for i, at in enumerate(times):
        began = time.monotonic()
        scope = scope_at(i)
        if at in at_frame:
            nodes.append([at_frame[at], at, node_points(scope)])
        frames.append([
            len(nodes) - 1 if nodes else None,
            [intervals.add(iv) for iv in frame_intervals(scope)],
        ])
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
    }
