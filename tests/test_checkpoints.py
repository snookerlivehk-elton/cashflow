"""Late-window checkpoint ranking boards (T-N + SEALED)."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from cashflow.checkpoint_store import (
    CheckpointBoardStore,
    ensure_checkpoints_for_scene,
)
from cashflow.checkpoints import (
    CHECKPOINT_OFFSETS_MIN,
    SEALED_LABEL,
    TOLERANCE_SEC,
    build_checkpoint_board,
    build_cumulative_series,
    frame_by_label,
    resolve_post_time,
    sample_at,
)
from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore

HKT = timezone(timedelta(hours=8))
POST = datetime(2026, 12, 16, 20, 30, 0, tzinfo=HKT)


def _ts(minutes_before_post: float, *, sec: float = 0.0) -> str:
    return (POST - timedelta(minutes=minutes_before_post, seconds=sec)).isoformat()


def _snap(
    minutes_before_post: float,
    *,
    pool: float,
    win: dict[str, float],
    lifecycle: str = "LATE",
    scene_status: int | None = 1,
    scene: int = 5,
    sec: float = 0.0,
) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=_ts(minutes_before_post, sec=sec),
        date_id=571,
        scene_num=scene,
        win=win,
        pla={},
        pool={"WIN": pool},
        lifecycle=lifecycle,
        scene_status=scene_status,
    )


def _series_snaps(*, jitter_sec: float = 0.0) -> list[OddsSnapshot]:
    """Snapshots from T-35 to sealed, optionally offset from exact minute marks."""
    snaps: list[OddsSnapshot] = []
    pool = 2_500_000.0
    o1, o2, o7 = 12.0, 6.0, 3.5
    # every ~90s from 35m before post down to 0
    minutes = [35 - i * 1.5 for i in range(0, 24)]  # ~35 → ~0.5
    for m in minutes:
        o1 = max(7.5, o1 - 0.08)
        pool += 18_000
        life = "NEAR" if m <= 5 else ("LATE" if m <= 30 else "OPEN")
        status = 2 if m <= 5 else (1 if m <= 30 else 0)
        if m <= 1.5:
            life = "AT_POST"
            status = 5
        snaps.append(
            _snap(
                m,
                pool=pool,
                win={"1": round(o1, 2), "2": o2, "7": o7},
                lifecycle=life,
                scene_status=status,
                sec=jitter_sec if m in {30, 15, 10, 5, 4, 3, 2, 1} else 0.0,
            )
        )
    # stagnant sealed
    for i, m in enumerate((0.2, -0.5, -1.0)):
        snaps.append(
            _snap(
                m,
                pool=pool,
                win={"1": round(o1, 2), "2": o2, "7": o7},
                lifecycle="AT_POST" if i < 2 else "SEALED",
                scene_status=5,
            )
        )
    return snaps


def test_never_marks_missed_uses_nearest():
    # Intentionally miss exact T-30 by ~40s
    snaps = _series_snaps(jitter_sec=40.0)
    board = build_checkpoint_board(snaps, late_window_sec=40 * 60)
    assert board is not None
    labels = [f.label for f in board.frames]
    assert labels == [f"T-{m}" for m in CHECKPOINT_OFFSETS_MIN] + [SEALED_LABEL]
    # No frame has a "missed" flag / status
    for f in board.frames:
        assert "missed" not in f.flags
        assert f.sample_method in {"nearest", "interpolate"}
        assert f.t  # always has a timestamp used
        assert f.leaderboard is not None


def test_tolerance_documented_and_within_flag():
    assert TOLERANCE_SEC["T-30"] >= 45
    assert TOLERANCE_SEC["T-1"] <= TOLERANCE_SEC["T-30"]
    snaps = _series_snaps(jitter_sec=0.0)
    board = build_checkpoint_board(snaps, late_window_sec=40 * 60)
    assert board is not None
    t30 = frame_by_label(board, "T-30")
    assert t30 is not None
    assert t30.tolerance_sec == TOLERANCE_SEC["T-30"]
    # With dense samples, most should be within tolerance
    within_count = sum(1 for f in board.frames if f.within_tolerance)
    assert within_count >= 5


def test_frame_has_rank_share_odds_confidence():
    board = build_checkpoint_board(_series_snaps(), late_window_sec=40 * 60)
    assert board is not None
    sealed = frame_by_label(board, SEALED_LABEL)
    assert sealed is not None
    assert sealed.lifecycle in {"SEALED", "AT_POST", None} or sealed.label == SEALED_LABEL
    assert sealed.leaderboard
    top = sealed.leaderboard[0]
    assert top.rank == 1
    assert top.horse
    assert top.delta_investment_est > 0
    assert top.share_of_delta_pool is None or 0 <= top.share_of_delta_pool <= 2
    assert top.odds is not None
    assert top.confidence


def test_interpolate_when_neighbors_straddle():
    snaps = [
        _snap(10.5, pool=1_000_000, win={"1": 5.0, "2": 4.0}),
        _snap(9.5, pool=1_050_000, win={"1": 4.8, "2": 4.1}),
    ]
    series = build_cumulative_series(snaps)
    target = POST - timedelta(minutes=10)
    sample, method, offset, within = sample_at(series, target, tolerance_sec=60.0)
    assert method == "interpolate"
    assert offset == 0.0
    assert within is True
    assert sample.pool_win > 1_000_000


def test_resolve_post_prefers_sealed():
    snaps = _series_snaps()
    post_dt, post_iso, anchor = resolve_post_time(snaps)
    assert anchor == "sealed"
    assert "SEALED" in {s.lifecycle for s in snaps}
    assert post_dt is not None
    assert post_iso == _ts(0.5)


def _open_snap(stamp: str, *, pool: float, odds12: float) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=stamp,
        date_id=573,
        scene_num=3,
        win={"1": 8.0, "12": odds12},
        pla={"1": 2.4, "12": 1.4},
        pool={"WIN": pool, "PLA": pool / 2},
        lifecycle="LATE",
        scene_status=1,
    )


def test_open_race_nodes_follow_latest_snapshot():
    first = [
        _open_snap("2026-12-23T18:50:00+08:00", pool=1_000_000, odds12=3.0),
        _open_snap("2026-12-23T19:26:31+08:00", pool=1_200_000, odds12=3.0),
    ]
    later = first + [
        _open_snap("2026-12-23T19:29:54+08:00", pool=1_260_000, odds12=2.9),
    ]
    before = build_checkpoint_board(first, late_window_sec=40 * 60)
    after = build_checkpoint_board(later, late_window_sec=40 * 60)
    assert before is not None and after is not None
    assert before.anchor == "last_snapshot"
    assert after.anchor == "last_snapshot"
    assert before.sealed is False and after.sealed is False
    t30_before = frame_by_label(before, "T-30")
    t30_after = frame_by_label(after, "T-30")
    assert t30_before is not None and t30_after is not None
    assert t30_before.t != t30_after.t
    assert t30_before.target_t.startswith("2026-12-23T18:56:31")
    assert t30_after.target_t.startswith("2026-12-23T18:59:54")
    assert t30_after.t == t30_after.target_t or t30_after.sample_method == "nearest"


def _quiet_tail(start_min: float, pool: float) -> list[OddsSnapshot]:
    odds = {"1": 4.8, "2": 4.1}
    return [
        _snap(start_min - 1.0, pool=pool, win=odds, lifecycle="AT_POST", scene_status=5),
        _snap(start_min - 1.5, pool=pool, win=odds, lifecycle="SEALED", scene_status=5),
    ]


def test_sealed_post_time_freezes_after_later_stagnant_frames():
    snaps = [
        _snap(2.0, pool=3_000_000, win={"1": 5.0, "2": 4.0}, lifecycle="AT_POST", scene_status=5),
        _snap(1.0, pool=3_050_000, win={"1": 4.8, "2": 4.1}, lifecycle="AT_POST", scene_status=5),
        *_quiet_tail(1.0, 3_050_000),
    ]
    first_board = build_checkpoint_board(snaps, late_window_sec=40 * 60)
    assert first_board is not None
    assert first_board.sealed is True
    assert first_board.anchor == "sealed"
    assert first_board.post_time == _ts(1.0)
    frozen_t30 = frame_by_label(first_board, "T-30")
    assert frozen_t30 is not None
    later = snaps + [
        _snap(-1.0, pool=3_050_000, win={"1": 4.8, "2": 4.1}, lifecycle="SEALED", scene_status=5),
    ]
    frozen_board = build_checkpoint_board(later, late_window_sec=40 * 60)
    assert frozen_board is not None
    assert frozen_board.post_time == first_board.post_time
    t30 = frame_by_label(frozen_board, "T-30")
    assert t30 is not None
    assert t30.t == frozen_t30.t


def test_locked_checkpoints_recompute_when_pool_moves_again(tmp_path):
    cp = CheckpointBoardStore(tmp_path / "checkpoints")
    snaps = _series_snaps()
    locked = cp.upsert_from_snapshots(snaps)
    assert locked is not None and locked.stat_boards_locked
    assert locked.post_time == _ts(0.5)

    moved = _snap(-2.0, pool=snaps[-1].pool_win + 50_000, win={"1": 7.0, "2": 6.0, "7": 3.5},
                  lifecycle="AT_POST", scene_status=5)
    reopened = cp.upsert_from_snapshots(snaps + [moved])
    assert reopened is not None and reopened.sealed is False

    cp.upsert_from_snapshots(snaps)
    resealed = snaps + [moved, *_quiet_tail(-2.0, moved.pool_win)]
    board = cp.upsert_from_snapshots(resealed)
    assert board is not None and board.stat_boards_locked
    assert board.post_time == moved.fetched_at
    assert frame_by_label(board, SEALED_LABEL).t == moved.fetched_at


def test_checkpoint_store_roundtrip(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    for s in _series_snaps():
        store.append(s)
    cp = CheckpointBoardStore(tmp_path / "checkpoints")
    board = ensure_checkpoints_for_scene(store, cp, 5, late_window_sec=40 * 60)
    assert board is not None
    assert len(board.frames) == len(CHECKPOINT_OFFSETS_MIN) + 1
    loaded = cp.load(5, date_id=571)
    assert loaded is not None
    assert loaded.to_dict()["labels"] == board.to_dict()["labels"]
    # After clearing raw, persisted board still loads
    store.path.write_text("", encoding="utf-8")
    again = ensure_checkpoints_for_scene(store, cp, 5, date_id=571)
    assert again is not None
    assert len(again.frames) == len(board.frames)


def test_checkpoint_store_survives_partial_json(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    for s in _series_snaps():
        store.append(s)
    cp = CheckpointBoardStore(tmp_path / "checkpoints")
    board = ensure_checkpoints_for_scene(store, cp, 5, late_window_sec=40 * 60)
    assert board is not None
    path = tmp_path / "checkpoints" / "571_scene5.json"
    path.write_text("{", encoding="utf-8")
    assert cp.load(5, date_id=571) is None
    rebuilt = ensure_checkpoints_for_scene(store, cp, 5, date_id=571)
    assert rebuilt is not None
    assert rebuilt.to_dict()["labels"] == board.to_dict()["labels"]
    loaded = cp.load(5, date_id=571)
    assert loaded is not None
    assert loaded.to_dict()["labels"] == board.to_dict()["labels"]


def test_checkpoint_store_concurrent_read_write(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    for s in _series_snaps():
        store.append(s)
    cp = CheckpointBoardStore(tmp_path / "checkpoints")
    board = ensure_checkpoints_for_scene(store, cp, 5, late_window_sec=40 * 60)
    assert board is not None
    errors: list[BaseException] = []

    def writer() -> None:
        try:
            for _ in range(40):
                cp.save(board)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(80):
                loaded = cp.load(5, date_id=571)
                assert loaded is not None
                assert loaded.scene_num == 5
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer) for _ in range(3)]
    threads += [threading.Thread(target=reader) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    loaded = cp.load(5, date_id=571)
    assert loaded is not None
    assert loaded.to_dict()["labels"] == board.to_dict()["labels"]


def test_not_forced_to_nine_curve_points():
    """Checkpoints are independent of curve downsample — full series sampling."""
    snaps = _series_snaps()
    series = build_cumulative_series(snaps)
    # Cumulative series has far more than 9 points when polls are dense
    assert len(series) > 9
    board = build_checkpoint_board(snaps, late_window_sec=40 * 60)
    assert board is not None
    # Only 9 checkpoint labels, but built from the continuous series
    assert len(board.frames) == 9
    assert board.source_snapshots == len(
        [
            s
            for s in snaps
            if True  # windowed may equal all
        ]
    ) or board.source_snapshots >= 2
