"""Live ranking follows each adjacent snapshot interval, not a 60s sum."""

from __future__ import annotations

from cashflow.leaderboard import build_live_leaderboard, live_interval_pair
from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore
from cashflow.web import leaderboard_payload


def _snap(
    fetched_at: str,
    *,
    pool_win: float,
    pool_pla: float,
    win: dict[str, float] | None = None,
    pla: dict[str, float] | None = None,
    lifecycle: str = "LATE",
    scene_status: int = 1,
) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=fetched_at,
        date_id=571,
        scene_num=5,
        win=win or {"1": 3.0, "2": 6.0, "7": 4.5},
        pla=pla or {"1": 1.4, "2": 2.2, "7": 1.8},
        pool={"WIN": pool_win, "PLA": pool_pla},
        lifecycle=lifecycle,
        scene_status=scene_status,
    )


def test_live_rank_uses_latest_adjacent_interval_not_sixty_second_sum():
    snaps = [
        _snap("2026-12-16T20:17:00+08:00", pool_win=1_000_000, pool_pla=400_000),
        _snap(
            "2026-12-16T20:17:20+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win={"1": 2.8, "2": 6.1, "7": 4.6},
        ),
        _snap(
            "2026-12-16T20:17:40+08:00",
            pool_win=1_100_000,
            pool_pla=440_000,
            win={"1": 2.7, "2": 6.2, "7": 4.7},
        ),
    ]
    pair = live_interval_pair(snaps)
    assert pair is not None
    assert pair[0].fetched_at == snaps[1].fetched_at
    assert pair[1].fetched_at == snaps[2].fetched_at

    board = build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    assert board is not None
    assert board.window["kind"] == "adjacent"
    assert board.window["t1"] == snaps[1].fetched_at
    assert board.window["t2"] == snaps[2].fetched_at
    # Last interval pool delta is 20k+10k, not the 100k+40k two-step sum.
    assert board.delta_pool_win == 20_000
    assert board.delta_pool_pla == 10_000
    assert board.delta_pool == 30_000


def test_leaderboard_payload_ignores_rolling_window_query(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    for snap in [
        _snap("2026-12-16T20:17:00+08:00", pool_win=1_000_000, pool_pla=400_000),
        _snap("2026-12-16T20:17:20+08:00", pool_win=1_080_000, pool_pla=430_000),
        _snap("2026-12-16T20:17:40+08:00", pool_win=1_100_000, pool_pla=440_000),
    ]:
        store.append(snap)
    payload = leaderboard_payload(store, scene=5, window=60, min_delta_i=1, min_delta_p=1)
    assert payload["window"]["kind"] == "adjacent"
    assert payload["delta_pool_win"] == 20_000
    assert payload["leaderboard"]
    assert "cum_combined" not in payload["leaderboard"][0]


def test_live_rank_does_not_cross_retained_race_days(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    old = _snap("2026-12-13T20:17:00+08:00", pool_win=9_000_000, pool_pla=3_000_000)
    old = OddsSnapshot(
        fetched_at=old.fetched_at,
        date_id=570,
        scene_num=5,
        win=old.win,
        pla=old.pla,
        pool=old.pool,
        lifecycle=old.lifecycle,
        scene_status=old.scene_status,
    )
    store.append(old)
    store.append(_snap("2026-12-16T20:17:00+08:00", pool_win=1_000_000, pool_pla=400_000))
    store.append(_snap("2026-12-16T20:17:20+08:00", pool_win=1_080_000, pool_pla=430_000))
    payload = leaderboard_payload(store, scene=5, min_delta_i=1, min_delta_p=1)
    assert payload["window"]["t1"] == "2026-12-16T20:17:00+08:00"
    assert payload["delta_pool_win"] == 80_000


def test_sealed_live_board_keeps_last_interval_before_seal():
    snaps = [
        _snap(
            "2026-12-16T20:40:00+08:00",
            pool_win=2_000_000,
            pool_pla=800_000,
            lifecycle="AT_POST",
            scene_status=5,
        ),
        _snap(
            "2026-12-16T20:40:10+08:00",
            pool_win=2_050_000,
            pool_pla=820_000,
            win={"1": 2.6, "2": 6.3, "7": 4.8},
            lifecycle="AT_POST",
            scene_status=5,
        ),
        _snap(
            "2026-12-16T20:40:20+08:00",
            pool_win=2_050_000,
            pool_pla=820_000,
            win={"1": 2.6, "2": 6.3, "7": 4.8},
            lifecycle="AT_POST",
            scene_status=5,
        ),
        _snap(
            "2026-12-16T20:40:30+08:00",
            pool_win=2_050_000,
            pool_pla=820_000,
            win={"1": 2.6, "2": 6.3, "7": 4.8},
            lifecycle="AT_POST",
            scene_status=5,
        ),
        _snap(
            "2026-12-16T20:40:40+08:00",
            pool_win=2_050_000,
            pool_pla=820_000,
            win={"1": 2.6, "2": 6.3, "7": 4.8},
            lifecycle="SEALED",
            scene_status=5,
        ),
        _snap(
            "2026-12-16T20:41:10+08:00",
            pool_win=2_050_000,
            pool_pla=820_000,
            win={"1": 2.6, "2": 6.3, "7": 4.8},
            lifecycle="SEALED",
            scene_status=5,
        ),
    ]
    pair = live_interval_pair(snaps)
    assert pair is not None
    assert pair[0].fetched_at == snaps[0].fetched_at
    assert pair[1].fetched_at == snaps[1].fetched_at

    board = build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    assert board is not None
    assert board.window["kind"] == "adjacent"
    assert board.window["t2"] == snaps[1].fetched_at
    assert board.delta_pool_win == 50_000
    assert board.delta_pool_pla == 20_000
    assert board.race_state == "sealed"
    # Not a cumulative late-window total, and not the zero confirmation step.
    assert board.delta_pool == 70_000
