"""Recompute ranking-board scores at each checkpoint node.

Each node uses snapshots whose time is at or before that node's sample time.
The four reference boards and 綜合指數 are stored on the checkpoint JSON.
綜合指數 at a node uses that node's stored interval rank and cumulative-money
rank, plus the node's stored board ranks.

After 封盤 the stored node scores lock and later reads do not rewrite them.
Unsealed nodes stay provisional because the post-time axis can still slide.
"""

from __future__ import annotations

from typing import Any, Mapping

from .anomalies import (
    LARGE_INFLOW_MULTIPLE,
    bucket_interval,
)
from .candidates import CANDIDATE_VERSION, IntervalWindow, build_candidates
from .checkpoints import (
    SEALED_LABEL,
    CheckpointBoard,
    CheckpointFrame,
)
from .consensus import consensus_from_boards
from .index_cache import cached, cached_anomaly_boards, cached_index_boards, cached_rank_points
from .index_boards import (
    gap_widen_scores,
    is_zero_score,
    rank_by_score,
    shorten_ratios,
    shorten_scores,
)
from .models import OddsSnapshot, parse_fetched_at
from .ranking import field_horses_from_snapshots, horse_sort_key, present_horses
from .rank_points import (
    bucket_rank_points,
    is_late_bucket,
    late_cutoff,
)
from .sampling import SampleGrid, resolve_baseline, sample_grid, scene_post_time, snapshot_time
from .seal import seal_index, sealed_view, through_seal

STALE_SAMPLE_SEC = 60.0
STALE_SAMPLE_FLAG = "stale_sample"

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
    """Returns selector label. The 封盤 node uses the T-1 to 封盤 interval."""
    return "封盤（前1分鐘）" if label == SEALED_LABEL else label


FROZEN_RETURN_ZH = "封盤（最後一幀）"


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
                "late_points": row.get("late_points", 0),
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
    points = cached_rank_points(snapshots)
    indexes = cached_index_boards(snapshots)
    anomalies = cached_anomaly_boards(snapshots)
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
    view, seal = sealed_view(snapshots)
    scope = view if seal.anchor_index is None else view[: seal.anchor_index + 1]
    candidates = dict(indexes.get("candidates") or {})
    if scope:
        post_dt = scene_post_time(view)
        baseline = resolve_baseline(scope, post_dt=post_dt, seal=seal)
        try:
            window = IntervalWindow(view, seal, parse_fetched_at(scope[-1].fetched_at))
        except (TypeError, ValueError):
            window = None
        point_rows = points.get("leaderboard") or []
        candidates = build_candidates(
            scope,
            post_dt=post_dt,
            baseline=scope[baseline.index] if baseline is not None else None,
            window=window,
            late_points={str(r["horse"]): int(r.get("late_points") or 0) for r in point_rows},
            rank_rows=point_rows,
            shorten_rows=shorten_rows,
            gap_rows=gap_rows,
            cumulative_rows=list(cumulative_rows),
            sudden_rows=sudden_rows,
        )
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
        "baseline_fallback": bool(indexes.get("baseline_fallback")),
        "candidate_version": CANDIDATE_VERSION,
        "candidates": candidates,
    }


def _prefix_len(snapshots: list[OddsSnapshot], node_t: str) -> int:
    sliced = snapshots_up_to(snapshots, node_t)
    if sliced:
        return len(sliced)
    return 1 if snapshots else 0


def _rank_point_rows_from_totals(
    totals: dict[str, int],
    field: list[str],
    odds_snap: OddsSnapshot | None,
    late: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    merged = dict(totals)
    for horse in field:
        merged.setdefault(horse, 0)
    present = present_horses(odds_snap)
    ranked = sorted(
        (item for item in merged.items() if present is None or item[0] in present),
        key=lambda item: (-int(item[1]), horse_sort_key(item[0])),
    )
    rows = []
    for i, (horse, points) in enumerate(ranked, start=1):
        rows.append(
            {
                "rank": i,
                "horse": horse,
                "points": int(points),
                "late_points": int((late or {}).get(horse, 0)),
                "odds_win": None if odds_snap is None else odds_snap.win.get(horse),
            }
        )
    return rows


def _index_rows_at(first: OddsSnapshot, now: OddsSnapshot) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ratios = shorten_ratios(now.win, first.win)
    shorten = shorten_scores(ratios)
    gap = gap_widen_scores(now.win, now.pla, first.win, first.pla)

    def rows_for(scores: dict[str, float]) -> list[dict[str, Any]]:
        ranked = rank_by_score(scores)
        out = []
        rank_n = 0
        for horse, score in ranked:
            zero = is_zero_score(score)
            if not zero:
                rank_n += 1
            out.append(
                {
                    "rank": None if zero else rank_n,
                    "horse": horse,
                    "score": score,
                    "ranked": not zero,
                    "odds_win": now.win.get(horse),
                }
            )
        return out

    return rows_for(shorten), rows_for(gap)


def _through_seal_fast(snapshots: list[OddsSnapshot]) -> list[OddsSnapshot]:
    """Same cutoff as anomalies._through_seal."""
    return through_seal(snapshots)


def _burst_rows_from_events(
    events: dict[str, list[dict[str, Any]]],
    last: OddsSnapshot | None,
) -> list[dict[str, Any]]:
    ranked = []
    present = present_horses(last)
    for horse, evs in events.items():
        if not evs or (present is not None and horse not in present):
            continue
        large_evs = [e for e in evs if e["large_inflow"]]
        ranked.append(
            {
                "horse": horse,
                "event_count": len(evs),
                "large_count": len(large_evs),
                "last_event_at": evs[-1]["t"],
                "odds_win": None if last is None else last.win.get(horse),
            }
        )
    ranked.sort(
        key=lambda r: (
            -int(r["event_count"]),
            -int(r["large_count"]),
            -(
                parse_fetched_at(r["last_event_at"]).timestamp()
                if r["last_event_at"]
                else 0.0
            ),
            (int(r["horse"]), r["horse"])
            if str(r["horse"]).isdigit()
            else (10**9, str(r["horse"])),
        )
    )
    rows = []
    for i, row in enumerate(ranked, start=1):
        rows.append(
            {
                "rank": i,
                "horse": str(row["horse"]),
                "event_count": row["event_count"],
                "odds_win": row["odds_win"],
            }
        )
    return rows


def _burst_events_through(
    snaps: list[OddsSnapshot], grid: SampleGrid
) -> list[tuple[int, dict[str, dict[str, Any]]]]:
    """Burst events of each time bucket, keyed by the bucket's end index."""
    out: list[tuple[int, dict[str, dict[str, Any]]]] = []
    for start, point in grid.intervals():
        row = bucket_interval(snaps, start, point, grid.post_dt)
        if row is None or not row["short"]:
            continue
        threshold = float(row["threshold"])
        events: dict[str, dict[str, Any]] = {}
        for horse, cur in row["horses"].items():
            amount = float(cur["inflow"])
            if amount < threshold:
                continue
            events[horse] = {
                "amount": amount,
                "large_inflow": amount > threshold * LARGE_INFLOW_MULTIPLE,
                "t": row["t2"],
            }
        if events:
            out.append((point.index, events))
    return out


def _finished_limit(snaps: list[OddsSnapshot], grid: SampleGrid, end_i: int) -> int:
    """Last snapshot index covered by buckets finished at ``end_i``."""
    if grid.sealed and end_i >= grid.end:
        return grid.end
    ts = snapshot_time(snaps[end_i])
    if ts is None:
        return -1
    now = ts.timestamp()
    limit = -1
    for point in grid.points:
        if point.bucket_end > now:
            break
        limit = point.index
    return limit


def _mark_lag(frame: CheckpointFrame, node_t: str) -> None:
    try:
        lag = (parse_fetched_at(frame.target_t) - parse_fetched_at(node_t)).total_seconds()
    except (TypeError, ValueError):
        lag = 0.0
    frame.lag_sec = lag
    flags = [f for f in frame.flags if f != STALE_SAMPLE_FLAG]
    if lag > STALE_SAMPLE_SEC:
        flags.append(STALE_SAMPLE_FLAG)
    frame.flags = flags


def _candidate_window(board: CheckpointBoard, snaps: list[OddsSnapshot], seal) -> IntervalWindow | None:
    if not board.frames or len(snaps) < 2:
        return None
    try:
        since = min(parse_fetched_at(f.t) for f in board.frames)
        return IntervalWindow(snaps, seal, since)
    except (TypeError, ValueError):
        return None


def fill_candidates(board: CheckpointBoard, snapshots: list[OddsSnapshot]) -> bool:
    """Add candidates to stored nodes and leave the official scores as stored."""
    snaps, seal = sealed_view(snapshots)
    if not snaps or not board_has_stat_boards(board):
        return False
    post_dt = scene_post_time(snaps)
    grid = sample_grid(snaps, post_dt=post_dt, seal=seal)
    cutoff = late_cutoff(grid.post_dt)
    rank_buckets = [
        (idx, awarded) for idx, awarded in bucket_rank_points(snaps, grid)
        if is_late_bucket(snaps[idx], cutoff)
    ]
    window = _candidate_window(board, snaps, seal)
    for frame in board.frames:
        stats = frame.stat_boards
        n = _prefix_len(snaps, frame.t)
        end_i = min(max(n, 1) - 1, grid.end)
        scope = snaps[: end_i + 1]
        limit = _finished_limit(snaps, grid, end_i)
        late: dict[str, int] = {}
        for idx, awarded in rank_buckets:
            if idx > limit:
                break
            for horse, points in awarded.items():
                late[horse] = late.get(horse, 0) + points
        rank_rows = [dict(row, late_points=int(late.get(str(row.get("horse")), 0)))
                     for row in stats.get("rank_points") or []]
        node_seal = seal if seal.sealed and end_i >= grid.end else None
        baseline = resolve_baseline(scope, post_dt=post_dt, seal=node_seal)
        stats["rank_points"] = rank_rows
        stats["candidate_version"] = CANDIDATE_VERSION
        stats["candidates"] = build_candidates(
            scope,
            post_dt=post_dt,
            baseline=snaps[baseline.index] if baseline is not None else None,
            window=window,
            late_points=late,
            rank_rows=rank_rows,
            shorten_rows=stats.get("odds_shorten") or [],
            gap_rows=stats.get("pla_catchup") or [],
            cumulative_rows=_cumulative_rows(frame),
            sudden_rows=stats.get("burst_count") or [],
        )
    return True


def attach_stat_boards(
    board: CheckpointBoard, snapshots: list[OddsSnapshot]
) -> CheckpointBoard:
    """Fill each frame's stored board scores from snapshots up to that node.

    Walk the scene once. Re-scoring every node from the first frame made a
    sealed day take longer than the HTTP request could wait.
    """
    snaps, seal = sealed_view(snapshots)
    if not snaps:
        board.stat_boards_locked = bool(board.sealed)
        return board

    post_dt = scene_post_time(snaps)
    grid = sample_grid(snaps, post_dt=post_dt, seal=seal)
    rank_buckets = bucket_rank_points(snaps, grid)
    burst_buckets = cached(
        "burst_buckets", snaps, lambda: _burst_events_through(snaps, grid), grid
    )
    cutoff = late_cutoff(grid.post_dt)
    window = _candidate_window(board, snaps, seal)

    for frame in board.frames:
        n = _prefix_len(snaps, frame.t)
        prefix = snaps[:n] if n else snaps[:1]
        end_i = min(len(prefix) - 1, grid.end)
        scope = snaps[: end_i + 1]
        odds_snap = scope[-1]
        limit = _finished_limit(snaps, grid, end_i)

        totals: dict[str, int] = {}
        late: dict[str, int] = {}
        for idx, awarded in rank_buckets:
            if idx > limit:
                break
            is_late = is_late_bucket(snaps[idx], cutoff)
            for horse, points in awarded.items():
                totals[horse] = totals.get(horse, 0) + points
                if is_late:
                    late[horse] = late.get(horse, 0) + points
        rank_rows = _rank_point_rows_from_totals(
            totals, field_horses_from_snapshots(scope), odds_snap, late
        )

        node_seal = seal if seal.sealed and end_i >= grid.end else None
        baseline = resolve_baseline(scope, post_dt=post_dt, seal=node_seal)
        if baseline is not None:
            shorten_rows, gap_rows = _index_rows_at(snaps[baseline.index], odds_snap)
        else:
            shorten_rows, gap_rows = [], []

        events: dict[str, list[dict[str, Any]]] = {}
        for idx, bucket in burst_buckets:
            if idx > limit:
                break
            for horse, event in bucket.items():
                events.setdefault(horse, []).append(event)
        sudden_rows = _burst_rows_from_events(events, odds_snap)

        consensus = consensus_from_boards(
            interval_rows=_interval_rows(frame),
            rank_point_rows=rank_rows,
            shorten_rows=shorten_rows,
            gap_rows=gap_rows,
            cumulative_rows=_cumulative_rows(frame),
            sudden_rows=sudden_rows,
        )
        _attach_odds(list(consensus.get("horses") or []), prefix)
        node_t = prefix[-1].fetched_at
        _mark_lag(frame, node_t)
        frame.stat_boards = {
            "rank_points": rank_rows,
            "odds_shorten": shorten_rows,
            "pla_catchup": gap_rows,
            "burst_count": sudden_rows,
            "consensus": {
                "horses": list(consensus.get("horses") or []),
                "weights": dict(consensus.get("weights") or {}),
                "empty": bool(consensus.get("empty")),
            },
            "snapshot_count": len(prefix),
            "node_t": node_t,
            "lag_sec": round(frame.lag_sec or 0.0, 2),
            "baseline_fallback": bool(baseline and baseline.fallback),
            "candidate_version": CANDIDATE_VERSION,
            "candidates": build_candidates(
                scope,
                post_dt=post_dt,
                baseline=snaps[baseline.index] if baseline is not None else None,
                window=window,
                late_points=late,
                rank_rows=rank_rows,
                shorten_rows=shorten_rows,
                gap_rows=gap_rows,
                cumulative_rows=_cumulative_rows(frame),
                sudden_rows=sudden_rows,
            ),
        }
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


def previous_live_snapshots(
    snapshots: list[OddsSnapshot],
) -> list[OddsSnapshot]:
    """Snapshots for the live board just before the current scoring frame.

    After 封盤 the scoring frame stays on the 封盤 anchor, so the
    previous board is the slice before that anchor.
    """
    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    if len(snaps) < 2:
        return []
    sealed_at = seal_index(snaps)
    end = sealed_at if sealed_at is not None else len(snaps) - 1
    if end < 1:
        return []
    return snaps[:end]


def _score_key(board_id: str) -> str:
    if board_id == "rank_points":
        return "points"
    if board_id == "burst_count":
        return "event_count"
    if board_id == "consensus":
        return "score"
    return "score"


def interval_stat_rows(rows: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Normalize live interval-rank rows for the stats timeline."""
    out = []
    for row in rows or []:
        horse = row.get("horse")
        if horse is None:
            continue
        out.append(
            {
                "rank": row.get("rank"),
                "horse": str(horse),
                "score": row.get("delta_investment_est", row.get("score")),
                "odds_win": row.get("odds_t2", row.get("odds_win", row.get("odds"))),
            }
        )
    return out


def _frame_interval_rows(frame: CheckpointFrame) -> list[dict[str, Any]]:
    return [
        {
            "rank": row.rank,
            "horse": str(row.horse),
            "score": row.delta_investment_est,
            "odds_win": row.odds,
        }
        for row in frame.leaderboard
    ]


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
    previous_live_boards: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Live rows plus each checkpoint's score, rank, and change vs the previous node."""
    score_key = _score_key(board_id)
    live_rows = _rows_for_board(live_boards, board_id)
    prev_live_map = _index_by_horse(_rows_for_board(previous_live_boards, board_id))
    horses: list[str] = []
    seen: set[str] = set()
    for row in live_rows:
        horse = str(row.get("horse"))
        if horse not in seen:
            seen.add(horse)
            horses.append(horse)
    node_maps: list[dict[str, Mapping[str, Any]]] = []
    for frame in frames:
        if board_id == "latest_interval":
            mapped_rows = _frame_interval_rows(frame)
        else:
            mapped_rows = _rows_for_board(frame.stat_boards, board_id)
        mapped = _index_by_horse(mapped_rows)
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
        live_rank = None if live_row is None else live_row.get("rank")
        prev_live = prev_live_map.get(horse)
        prev_rank = None if prev_live is None else prev_live.get("rank")
        live_rank_change = None
        if live_rank is not None and prev_rank is not None:
            live_rank_change = int(prev_rank) - int(live_rank)
        rows.append(
            {
                "horse": horse,
                "live_rank": live_rank,
                "live_score": None if live_row is None else live_row.get(score_key),
                "live_rank_change": live_rank_change,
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


PICK_BOARD_IDS = (
    "consensus",
    "latest_interval",
    "odds_shorten",
    "pla_catchup",
    "rank_points",
    "burst_count",
)


def overview_pick_horses(
    board: Mapping[str, Any] | None,
    *,
    limit: int = 6,
) -> list[int | str]:
    """Horses shown on the stats overview row, left to right by live rank."""
    ranked: list[tuple[int, str]] = []
    positive_only = (board or {}).get("id") == "odds_shorten"
    for row in (board or {}).get("rows") or []:
        rank = row.get("live_rank")
        horse = row.get("horse")
        if rank is None or horse is None:
            continue
        if positive_only and (_numeric(row.get("live_score")) or 0.0) <= 0:
            continue
        try:
            rank_n = int(rank)
        except (TypeError, ValueError):
            continue
        if rank_n < 1 or rank_n > limit:
            continue
        ranked.append((rank_n, str(horse)))
    ranked.sort(key=lambda item: item[0])
    horses: list[int | str] = []
    for _, horse in ranked[:limit]:
        horses.append(int(horse) if horse.isdigit() else horse)
    return horses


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


def drop_absent_horses(board: CheckpointBoard) -> bool:
    """Remove horses without odds from stored 累計名次 and 突發流入 nodes."""
    changed = False
    for frame in board.frames:
        stats = frame.stat_boards
        if not isinstance(stats, dict):
            continue
        rows = stats.get("rank_points") or []
        if not any(row.get("odds_win") for row in rows):
            continue
        present = {str(row.get("horse")) for row in rows if row.get("odds_win")}
        touched = False
        for board_id in ("rank_points", "burst_count"):
            current = stats.get(board_id) or []
            kept = [row for row in current if str(row.get("horse")) in present]
            if len(kept) == len(current):
                continue
            stats[board_id] = [dict(row, rank=i) for i, row in enumerate(kept, start=1)]
            touched = True
        if not touched:
            continue
        changed = True
        old = {str(h.get("horse")): h for h in (stats.get("consensus") or {}).get("horses") or []}
        consensus = consensus_from_boards(
            interval_rows=_interval_rows(frame),
            rank_point_rows=stats.get("rank_points") or [],
            shorten_rows=stats.get("odds_shorten") or [],
            gap_rows=stats.get("pla_catchup") or [],
            cumulative_rows=_cumulative_rows(frame),
            sudden_rows=stats.get("burst_count") or [],
        )
        odds = {str(row.get("horse")): row.get("odds_win") for row in rows}
        for horse in consensus["horses"]:
            prev = old.get(str(horse["horse"])) or {}
            horse["odds_win"] = prev.get("odds_win", odds.get(str(horse["horse"])))
            horse["odds_pla"] = prev.get("odds_pla")
        stats["consensus"] = {
            "horses": list(consensus["horses"]),
            "weights": dict(consensus["weights"]),
            "empty": bool(consensus["empty"]),
        }
    return changed
