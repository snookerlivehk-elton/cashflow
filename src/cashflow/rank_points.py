"""Reference board: sum of adjacent-interval ranks through 封盤.

Each usable adjacent snapshot interval is ranked by the current live score
ΔWIN + ΔPLA. Rank 1 gets 8 points, rank 2 gets 7, … rank 8 gets 1, rank 9
and after get 0. Amount ties go to the smaller horse number; ranks are not
shared.

An interval counts only when its end snapshot is not later than the first
封盤 frame, and only when WIN pool, PLA pool, WIN odds, or PLA odds changed.
After 封盤 the board stays at the pre-seal totals.

This board is reference only. It does not replace the latest-interval rank,
and it does not change sudden-inflow thresholds or the PLA weight.
"""

from __future__ import annotations

from typing import Any

from .attribution import attribute_pla_delta, attribute_win_delta
from .leaderboard import (
    DISCLAIMER,
    build_leaderboard_from_delta,
    looks_sealed,
    race_state_for,
)
from .models import OddsSnapshot
from .ranking import (
    PLA_SCORE_WEIGHT,
    field_horses_from_snapshots,
    horse_sort_key,
)

RANK_POINTS_TOP = 8
HINT_ZH = (
    "參考用，不取代區間資金指數。"
    "由本場第一幀起，每一段可用相鄰快照間隔按 ΔWIN＋ΔPLA 排全場名次："
    "第 1 名 8 分，直到第 8 名 1 分，第 9 名及之後 0 分。"
    "金額相同時馬號小的排前，名次不並列。"
    "只計終點不晚於第一幀封盤的間隔。"
    "獨贏池、位置池、獨贏賠率、位置賠率都沒變的間隔不計分。"
    "封盤後榜凍結在封盤前累計。"
)


def interval_pair_changed(t1: OddsSnapshot, t2: OddsSnapshot) -> bool:
    """True when WIN/PLA pool or WIN/PLA odds differ between two snapshots."""
    if abs(t2.pool_win - t1.pool_win) >= 1e-9 or abs(t2.pool_pla - t1.pool_pla) >= 1e-9:
        return True
    return t1.win != t2.win or t1.pla != t2.pla


def first_seal_index(snapshots: list[OddsSnapshot]) -> int | None:
    """Index of the first 封盤 / 完賽 frame, or None when the race is still open."""
    for i, snap in enumerate(snapshots):
        if snap.lifecycle in {"SEALED", "CLOSED"}:
            return i
    return None


def points_for_rank(rank: int) -> int:
    """Rank 1 → 8 points … rank 8 → 1 point; rank 9+ → 0."""
    if rank < 1:
        return 0
    return max(0, RANK_POINTS_TOP + 1 - int(rank))


def _sorted_snaps(snapshots: list[OddsSnapshot]) -> list[OddsSnapshot]:
    return sorted(snapshots, key=lambda s: s.fetched_at)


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
    t1, t2 = snaps_through_end[-2], snaps_through_end[-1]
    win_delta = attribute_win_delta(t1, t2, skip_unchanged=False)
    pla_delta = attribute_pla_delta(t1, t2, skip_unchanged=False)
    if win_delta is None:
        return None
    return build_leaderboard_from_delta(
        win_delta,
        pla_delta=pla_delta,
        field_horses=field_horses_from_snapshots(snaps_through_end),
        pla_weight=PLA_SCORE_WEIGHT,
    )


def build_interval_rank_points(
    snapshots: list[OddsSnapshot],
) -> dict[str, Any]:
    """Score every usable adjacent interval and return the reference board."""
    snaps = _sorted_snaps(snapshots)
    scene_num = snaps[-1].scene_num if snaps else None
    date_id = snaps[-1].date_id if snaps else None
    life = snaps[-1].lifecycle if snaps else "SKIP"
    if snaps and looks_sealed(snaps) and life != "CLOSED":
        life = "SEALED"
    state, message = race_state_for(life, snaps) if snaps else ("open", None)
    sealed_at = first_seal_index(snaps)
    frozen = sealed_at is not None
    end_i = scoring_end_index(snaps)

    totals: dict[str, int] = {}
    usable = 0
    last_t2: str | None = None
    if end_i >= 1:
        for i in range(1, end_i + 1):
            t1, t2 = snaps[i - 1], snaps[i]
            if not interval_pair_changed(t1, t2):
                continue
            board = _interval_board(snaps[: i + 1])
            if board is None:
                continue
            usable += 1
            last_t2 = t2.fetched_at
            for entry in board.leaderboard:
                totals[entry.horse] = totals.get(entry.horse, 0) + points_for_rank(
                    entry.rank
                )

    field = field_horses_from_snapshots(snaps[: end_i + 1] if end_i >= 0 else snaps)
    for horse in field:
        totals.setdefault(horse, 0)

    ranked = sorted(
        totals.items(),
        key=lambda item: (-int(item[1]), horse_sort_key(item[0])),
    )
    odds_snap = snaps[end_i] if end_i >= 0 else (snaps[-1] if snaps else None)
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
        "score_basis": "delta_win + pla_weight * delta_pla",
        "pla_weight": PLA_SCORE_WEIGHT,
        "points_by_rank": {str(r): points_for_rank(r) for r in range(1, RANK_POINTS_TOP + 1)},
        "frozen": frozen,
        "sealed_zh": "封盤" if frozen or state == "sealed" else None,
        "first_seal_at": snaps[sealed_at].fetched_at if sealed_at is not None else None,
        "usable_intervals": usable,
        "snapshot_count": len(snaps),
        "window": {
            "t1": snaps[0].fetched_at if snaps else None,
            "t2": last_t2,
            "kind": "adjacent_rank_points",
        },
        "leaderboard": rows,
        "hint_zh": HINT_ZH,
        "disclaimer": DISCLAIMER,
    }
