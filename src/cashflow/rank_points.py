"""Reference board: sum of fixed time-bucket ranks through 封盤.

Each time bucket from the baseline frame to the 封盤 anchor is ranked by the
current live score: win-side (WIN+DBL) + ΔPLA, plus 連贏 and 位置Q inflow when both frames
have stored combination odds. Rank 1 gets 8 points, rank 2 gets 7, … rank 8
gets 1, rank 9 and after get 0. Amount ties go to the smaller horse number;
ranks are not shared.

A bucket counts only when WIN/PLA pools, WIN/PLA odds, or stored combo odds
changed. Missing combo odds keep the ΔWIN＋ΔPLA score.

This board is reference only. It does not replace the latest-interval rank,
and it does not change sudden-inflow thresholds or the PLA weight.
"""

from __future__ import annotations

from typing import Any

from .attribution import attribute_pla_delta, attribute_win_side_delta
from .combo_inflow import combo_changed, combo_delta, combo_ready
from .index_cache import cached, interval_cached
from .leaderboard import (
    DISCLAIMER,
    build_leaderboard_from_delta,
    race_state_for,
)
from .models import OddsSnapshot
from .ranking import (
    PLA_SCORE_WEIGHT,
    field_horses_from_snapshots,
    horse_sort_key,
    present_horses,
)

from .sampling import LATE_FROM_MIN, SampleGrid, sample_grid, snapshot_time
from .seal import effective_lifecycle, seal_index, sealed_view

RANK_POINTS_TOP = 8
HINT_ZH = (
    "參考用，不取代區間資金指數。"
    "由基準幀起按固定時間格計分：T-120 前每 5 分鐘，T-120 至 T-30 每 2 分鐘，T-30 至封盤每 30 秒。"
    "每一格按全彩池流入（獨贏側＋ΔPLA，有組合賠率時加連贏和位置Q）排全場名次："
    "第 1 名 8 分，直到第 8 名 1 分，第 9 名及之後 0 分。"
    "金額相同時馬號小的排前，名次不並列。"
    "只計已結束的格子，封盤時補上最後一格。"
    "各彩池和賠率都沒變的格子不計分。缺少組合賠率的格子仍按獨贏側＋ΔPLA。"
    "封盤後榜凍結在封盤時的累計。"
)


def interval_pair_changed(t1: OddsSnapshot, t2: OddsSnapshot) -> bool:
    """True when win-side/PLA pool, WIN/PLA odds, or stored combo odds differ."""
    if abs(t2.pool_win_side - t1.pool_win_side) >= 1e-9 or abs(t2.pool_pla - t1.pool_pla) >= 1e-9:
        return True
    return t1.win != t2.win or t1.pla != t2.pla or combo_changed(t1, t2)


def first_seal_index(snapshots: list[OddsSnapshot]) -> int | None:
    """Index of the 封盤 anchor, or None when the race is still open."""
    return seal_index(snapshots)


def points_for_rank(rank: int) -> int:
    """Rank 1 → 8 points … rank 8 → 1 point; rank 9+ → 0."""
    if rank < 1:
        return 0
    return max(0, RANK_POINTS_TOP + 1 - int(rank))


def scoring_end_index(snapshots: list[OddsSnapshot]) -> int:
    """Last snapshot index whose intervals may still be scored."""
    snaps = snapshots
    if not snaps:
        return -1
    sealed_at = first_seal_index(snaps)
    if sealed_at is None:
        return len(snaps) - 1
    return sealed_at


def _interval_board(snaps_through_end: list[OddsSnapshot]):
    return _pair_board(snaps_through_end[-2], snaps_through_end[-1], snaps_through_end)


def _pair_board(t1: OddsSnapshot, t2: OddsSnapshot, snaps_through_end: list[OddsSnapshot]):
    win_delta = attribute_win_side_delta(t1, t2, skip_unchanged=False)
    pla_delta = attribute_pla_delta(t1, t2, skip_unchanged=False)
    if win_delta is None:
        return None
    return build_leaderboard_from_delta(
        win_delta,
        pla_delta=pla_delta,
        field_horses=field_horses_from_snapshots(snaps_through_end),
        pla_weight=PLA_SCORE_WEIGHT,
        combo=combo_delta(t1, t2),
        combo_used=combo_ready(t1, t2),
    )


def bucket_rank_points(
    snaps: list[OddsSnapshot], grid: SampleGrid
) -> list[tuple[int, dict[str, int]]]:
    """Points awarded by each changed time bucket, keyed by its end index."""
    return cached("rank_buckets", snaps, lambda: _bucket_rank_points(snaps, grid), grid)


def _bucket_rank_points(
    snaps: list[OddsSnapshot], grid: SampleGrid
) -> list[tuple[int, dict[str, int]]]:
    out: list[tuple[int, dict[str, int]]] = []
    for start, point in grid.intervals():
        t1, t2 = snaps[start], snaps[point.index]
        if not interval_pair_changed(t1, t2):
            continue
        awarded = interval_cached(
            "rank_bucket", t1, t2,
            lambda: _bucket_points(t1, t2, snaps[: point.index + 1]),
            (point.index, id(snaps[0])),
        )
        if awarded is None:
            continue
        out.append((point.index, awarded))
    return out


def _bucket_points(t1, t2, snaps_through_end) -> dict[str, int] | None:
    board = _pair_board(t1, t2, snaps_through_end)
    if board is None:
        return None
    return {e.horse: points_for_rank(e.rank) for e in board.leaderboard}


def late_cutoff(post_dt) -> float | None:
    """Epoch of T-30, where the late reference column starts."""
    return None if post_dt is None else post_dt.timestamp() - LATE_FROM_MIN * 60


def is_late_bucket(snap: OddsSnapshot, cutoff: float | None) -> bool:
    ts = snapshot_time(snap)
    return cutoff is not None and ts is not None and ts.timestamp() > cutoff


def build_interval_rank_points(
    snapshots: list[OddsSnapshot],
) -> dict[str, Any]:
    """Score every changed time bucket and return the reference board."""
    snaps, seal = sealed_view(snapshots)
    scene_num = snaps[-1].scene_num if snaps else None
    date_id = snaps[-1].date_id if snaps else None
    life = effective_lifecycle(snaps, seal)
    state, message = race_state_for(life, snaps) if snaps else ("open", None)
    sealed_at = seal.anchor_index
    frozen = sealed_at is not None
    grid = sample_grid(snaps, seal=seal)
    end_i = grid.end

    totals: dict[str, int] = {}
    late: dict[str, int] = {}
    cutoff = late_cutoff(grid.post_dt)
    usable = 0
    last_t2: str | None = None
    for idx, awarded in bucket_rank_points(snaps, grid):
        usable += 1
        last_t2 = snaps[idx].fetched_at
        is_late = is_late_bucket(snaps[idx], cutoff)
        for horse, points in awarded.items():
            totals[horse] = totals.get(horse, 0) + points
            if is_late:
                late[horse] = late.get(horse, 0) + points

    field = field_horses_from_snapshots(snaps[: end_i + 1] if end_i >= 0 else snaps)
    for horse in field:
        totals.setdefault(horse, 0)

    odds_snap = snaps[end_i] if end_i >= 0 else (snaps[-1] if snaps else None)
    present = present_horses(odds_snap)
    ranked = sorted(
        (item for item in totals.items() if present is None or item[0] in present),
        key=lambda item: (-int(item[1]), horse_sort_key(item[0])),
    )
    rows = []
    for i, (horse, points) in enumerate(ranked, start=1):
        odds_win = None
        if odds_snap is not None:
            odds_win = odds_snap.win.get(horse)
        rows.append(
            {
                "rank": i,
                "horse": horse,
                "points": int(points),
                "late_points": int(late.get(horse, 0)),
                "odds_win": odds_win,
            }
        )

    return {
        "scene_num": scene_num,
        "date_id": date_id,
        "lifecycle": life,
        "race_state": state,
        "message": message,
        "rank_basis": "interval_rank_points",
        "is_reference": True,
        "replaces_latest_interval_rank": False,
        "score_basis": "delta_win + delta_pla + delta_qin + delta_qpl",
        "pla_weight": PLA_SCORE_WEIGHT,
        "points_by_rank": {str(r): points_for_rank(r) for r in range(1, RANK_POINTS_TOP + 1)},
        "frozen": frozen,
        "sealed_zh": "封盤" if frozen or state == "sealed" else None,
        "first_seal_at": snaps[sealed_at].fetched_at if sealed_at is not None else None,
        "usable_intervals": usable,
        "snapshot_count": len(snaps),
        "window": {
            "t1": snaps[grid.start].fetched_at if grid.start is not None else None,
            "t2": last_t2,
            "kind": "adjacent_rank_points",
        },
        "leaderboard": rows,
        "hint_zh": HINT_ZH,
        "disclaimer": DISCLAIMER,
    }
