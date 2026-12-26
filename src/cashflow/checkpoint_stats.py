"""Recompute ranking-board scores at each checkpoint node.

Each node uses snapshots whose time is at or before that node's sample time.
The four reference boards and 綜合號碼 are stored on the checkpoint JSON.
綜合號碼 at a node uses that node's stored interval rank and cumulative-money
rank, plus the node's stored board ranks.

After 封盤 the stored node scores lock and later reads do not rewrite them.
Unsealed nodes stay provisional because the post-time axis can still slide.
"""

from __future__ import annotations

from typing import Any, Mapping

from .anomalies import build_anomaly_boards
from .checkpoints import (
    SEALED_LABEL,
    CheckpointBoard,
    CheckpointFrame,
)
from .consensus import consensus_from_boards
from .index_boards import build_index_boards
from .models import OddsSnapshot, parse_fetched_at
from .rank_points import build_interval_rank_points

STAT_BOARD_IDS = (
    "rank_points",
    "odds_shorten",
    "pla_catchup",
    "burst_count",
    "consensus",
)

CHECKPOINT_LABELS = (
    "T-30",
    "T-15",
    "T-10",
    "T-5",
    "T-4",
    "T-3",
    "T-2",
    "T-1",
    SEALED_LABEL,
)


def label_zh(label: str) -> str:
    return "封盤" if label == SEALED_LABEL else label


def checkpoint_return_zh(label: str) -> str:
    """Returns selector label. 封盤 stays the original frozen-rank settlement."""
    return "封盤節點" if label == SEALED_LABEL else label


def normalize_checkpoint_label(raw: str | None) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text in {"封盤", "SEALED", "sealed"}:
        return SEALED_LABEL
    if text in CHECKPOINT_LABELS:
        return text
    return None


def snapshots_up_to(
    snapshots: list[OddsSnapshot], node_t: str
) -> list[OddsSnapshot]:
    """Snapshots from the first frame through ``node_t``, inclusive."""
    try:
        cutoff = parse_fetched_at(node_t)
    except ValueError:
        return list(snapshots)
    out: list[OddsSnapshot] = []
    for snap in sorted(snapshots, key=lambda s: s.fetched_at):
        try:
            ts = parse_fetched_at(snap.fetched_at)
        except ValueError:
            continue
        if ts <= cutoff:
            out.append(snap)
    return out


def _compact_rank_points(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for row in payload.get("leaderboard") or []:
        rows.append(
            {
                "rank": row.get("rank"),
                "horse": str(row.get("horse")),
                "points": row.get("points"),
                "odds_win": row.get("odds_win"),
            }
        )
    return rows


def _compact_index(rows: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    out = []
    for row in rows or []:
        out.append(
            {
                "rank": row.get("rank"),
                "horse": str(row.get("horse")),
                "score": row.get("score"),
                "ranked": row.get("ranked"),
                "odds_win": row.get("odds_win"),
            }
        )
    return out


def _compact_burst(rows: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    out = []
    for row in rows or []:
        out.append(
            {
                "rank": row.get("rank"),
                "horse": str(row.get("horse")),
                "event_count": row.get("event_count"),
                "odds_win": row.get("odds_win"),
            }
        )
    return out


def _interval_rows(frame: CheckpointFrame) -> list[dict[str, Any]]:
    return [
        {"horse": row.horse, "rank": row.rank, "score": row.delta_investment_est}
        for row in frame.leaderboard
    ]


def _cumulative_rows(frame: CheckpointFrame) -> list[dict[str, Any]]:
    return [
        {"horse": row.horse, "rank": row.rank, "cum_combined": row.cum_combined}
        for row in frame.cumulative_leaderboard
    ]


def _attach_odds(
    horses: list[dict[str, Any]], snaps: list[OddsSnapshot]
) -> None:
    for row in horses:
        horse = str(row.get("horse"))
        odds_win = None
        odds_pla = None
        for snap in reversed(snaps):
            if odds_win is None and horse in snap.win:
                odds_win = snap.win.get(horse)
            if odds_pla is None and horse in snap.pla:
                odds_pla = snap.pla.get(horse)
            if odds_win is not None and odds_pla is not None:
                break
        row["odds_win"] = odds_win
        row["odds_pla"] = odds_pla


def score_boards_at_snapshots(
    snapshots: list[OddsSnapshot],
    *,
    interval_rows: list[Mapping[str, Any]],
    cumulative_rows: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """Score the five stats boards from one snapshot slice."""
    points = build_interval_rank_points(snapshots)
    indexes = build_index_boards(snapshots)
    anomalies = build_anomaly_boards(snapshots)
    shorten_rows = list((indexes.get("shorten") or {}).get("leaderboard") or [])
    gap_rows = list((indexes.get("gap_widen") or {}).get("leaderboard") or [])
    sudden_rows = list(anomalies.get("count_board") or [])
    consensus = consensus_from_boards(
        interval_rows=interval_rows,
        rank_point_rows=points.get("leaderboard") or [],
        shorten_rows=shorten_rows,
        gap_rows=gap_rows,
        cumulative_rows=cumulative_rows,
        sudden_rows=sudden_rows,
    )
    _attach_odds(list(consensus.get("horses") or []), snapshots)
    return {
        "rank_points": _compact_rank_points(points),
        "odds_shorten": _compact_index(shorten_rows),
        "pla_catchup": _compact_index(gap_rows),
        "burst_count": _compact_burst(sudden_rows),
        "consensus": {
            "horses": list(consensus.get("horses") or []),
            "weights": dict(consensus.get("weights") or {}),
            "empty": bool(consensus.get("empty")),
        },
        "snapshot_count": len(snapshots),
        "node_t": snapshots[-1].fetched_at if snapshots else None,
    }


def attach_stat_boards(
    board: CheckpointBoard, snapshots: list[OddsSnapshot]
) -> CheckpointBoard:
    """Fill each frame's stored board scores from snapshots up to that node."""
    for frame in board.frames:
        sliced = snapshots_up_to(snapshots, frame.t)
        if len(sliced) < 1:
            sliced = list(snapshots[:1]) if snapshots else []
        frame.stat_boards = score_boards_at_snapshots(
            sliced,
            interval_rows=_interval_rows(frame),
            cumulative_rows=_cumulative_rows(frame),
        )
    board.stat_boards_locked = bool(board.sealed)
    return board


def board_has_stat_boards(board: CheckpointBoard | None) -> bool:
    if board is None or not board.frames:
        return False
    return all(isinstance(frame.stat_boards, dict) and frame.stat_boards for frame in board.frames)


def live_stat_boards(
    snapshots: list[OddsSnapshot],
    *,
    interval_rows: list[Mapping[str, Any]],
    cumulative_rows: list[Mapping[str, Any]],
) -> dict[str, Any]:
    return score_boards_at_snapshots(
        snapshots,
        interval_rows=interval_rows,
        cumulative_rows=cumulative_rows,
    )


def _score_key(board_id: str) -> str:
    if board_id == "rank_points":
        return "points"
    if board_id == "burst_count":
        return "event_count"
    if board_id == "consensus":
        return "score"
    return "score"


def _rows_for_board(stat_boards: Mapping[str, Any] | None, board_id: str) -> list[dict[str, Any]]:
    if not stat_boards:
        return []
    if board_id == "consensus":
        block = stat_boards.get("consensus") or {}
        return list(block.get("horses") or [])
    return list(stat_boards.get(board_id) or [])


def _index_by_horse(rows: list[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {str(row.get("horse")): row for row in rows if row.get("horse") is not None}


def _numeric(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def change_against(
    current: Mapping[str, Any] | None,
    previous: Mapping[str, Any] | None,
    *,
    score_key: str,
) -> dict[str, Any]:
    cur_rank = None if current is None else current.get("rank")
    prev_rank = None if previous is None else previous.get("rank")
    cur_score = None if current is None else _numeric(current.get(score_key))
    prev_score = None if previous is None else _numeric(previous.get(score_key))
    rank_change = None
    if cur_rank is not None and prev_rank is not None:
        rank_change = int(prev_rank) - int(cur_rank)
    score_change = None
    if cur_score is not None and prev_score is not None:
        score_change = cur_score - prev_score
    return {
        "rank_change": rank_change,
        "score_change": score_change,
    }


def build_board_timeline(
    *,
    live_boards: Mapping[str, Any],
    frames: list[CheckpointFrame],
    board_id: str,
) -> dict[str, Any]:
    """Live rows plus each checkpoint's score, rank, and change vs the previous node."""
    score_key = _score_key(board_id)
    live_rows = _rows_for_board(live_boards, board_id)
    horses: list[str] = []
    seen: set[str] = set()
    for row in live_rows:
        horse = str(row.get("horse"))
        if horse not in seen:
            seen.add(horse)
            horses.append(horse)
    node_maps: list[dict[str, Mapping[str, Any]]] = []
    for frame in frames:
        mapped = _index_by_horse(_rows_for_board(frame.stat_boards, board_id))
        node_maps.append(mapped)
        for horse in mapped:
            if horse not in seen:
                seen.add(horse)
                horses.append(horse)

    live_map = _index_by_horse(live_rows)
    rows = []
    for horse in horses:
        live_row = live_map.get(horse)
        checkpoints = []
        prev = None
        for frame, mapped in zip(frames, node_maps):
            current = mapped.get(horse)
            delta = change_against(current, prev, score_key=score_key)
            checkpoints.append(
                {
                    "label": frame.label,
                    "label_zh": label_zh(frame.label),
                    "rank": None if current is None else current.get("rank"),
                    "score": None if current is None else current.get(score_key),
                    "rank_change": delta["rank_change"],
                    "score_change": delta["score_change"],
                }
            )
            prev = current
        rows.append(
            {
                "horse": horse,
                "live_rank": None if live_row is None else live_row.get("rank"),
                "live_score": None if live_row is None else live_row.get(score_key),
                "odds_win": None if live_row is None else live_row.get("odds_win"),
                "checkpoints": checkpoints,
            }
        )

    def sort_key(row: Mapping[str, Any]) -> tuple:
        rank = row.get("live_rank")
        horse = str(row.get("horse") or "")
        horse_key = (int(horse), horse) if horse.isdigit() else (10**9, horse)
        return (rank is None, rank if rank is not None else 10**9, horse_key)

    rows.sort(key=sort_key)
    return {
        "id": board_id,
        "score_key": score_key,
        "rows": rows,
    }


def pick_list_from_stat_boards(
    stat_boards: Mapping[str, Any] | None,
    board_id: str,
    *,
    positive_only: bool,
) -> list[str]:
    """Ordered horses for hypothetical picks at one stored node."""
    rows = _rows_for_board(stat_boards, board_id)
    score_key = _score_key(board_id)
    out: list[str] = []
    for row in rows:
        horse = str(row.get("horse") or "")
        if not horse:
            continue
        if board_id == "consensus":
            out.append(horse)
            continue
        if positive_only:
            if row.get("ranked") is False:
                continue
            score = _numeric(row.get(score_key)) or 0.0
            if score <= 0:
                continue
        if row.get("rank") is None and board_id != "rank_points":
            if positive_only:
                continue
        out.append(horse)
    return out
