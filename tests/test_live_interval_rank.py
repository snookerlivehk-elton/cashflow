"""Live ranking follows each adjacent snapshot interval, not a 60s sum."""

from __future__ import annotations

from cashflow.checkpoint_stats import overview_pick_horses
from cashflow.leaderboard import (
    build_live_leaderboard,
    build_two_interval_leaderboard,
    live_interval_pair,
)
from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore
from cashflow.web import AppState, leaderboard_payload, picks_payload, stats_payload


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


def _ranked_horses(board) -> list[str]:
    return [entry.horse for entry in board.leaderboard]


def test_unchanged_frame_keeps_previous_live_ranking():
    win0 = {"1": 4.0, "2": 5.0, "3": 6.0, "4": 7.0, "5": 8.0, "6": 9.0, "7": 10.0, "8": 12.0}
    pla0 = {horse: odds / 2 for horse, odds in win0.items()}
    win1 = dict(win0)
    win1["8"] = 8.0
    win1["4"] = 6.5
    snaps = [
        _snap(
            "2026-12-16T20:17:00+08:00",
            pool_win=1_000_000,
            pool_pla=400_000,
            win=win0,
            pla=pla0,
            lifecycle="OPEN",
            scene_status=0,
        ),
        _snap(
            "2026-12-16T20:17:20+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win=win1,
            pla=pla0,
            lifecycle="OPEN",
            scene_status=0,
        ),
    ]
    before = build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    assert before is not None
    held = _ranked_horses(before)
    assert held[:6] != ["1", "2", "3", "4", "5", "6"]

    unchanged = _snap(
        "2026-12-16T20:17:40+08:00",
        pool_win=1_080_000,
        pool_pla=430_000,
        win=win1,
        pla=pla0,
        lifecycle="OPEN",
        scene_status=0,
    )
    snaps.append(unchanged)
    snaps.append(
        _snap(
            "2026-12-16T20:18:00+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win=win1,
            pla=pla0,
            lifecycle="OPEN",
            scene_status=0,
        )
    )
    pair = live_interval_pair(snaps)
    assert pair is not None
    assert pair[0].fetched_at == snaps[0].fetched_at
    assert pair[1].fetched_at == snaps[1].fetched_at

    after = build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    assert after is not None
    assert _ranked_horses(after) == held
    assert after.window["t2"] == snaps[1].fetched_at
    assert after.delta_pool == before.delta_pool


def test_unchanged_frame_keeps_stats_overview_and_picks_api(tmp_path):
    win0 = {"1": 4.0, "2": 5.0, "3": 6.0, "4": 7.0, "5": 8.0, "6": 9.0, "7": 10.0, "8": 12.0}
    pla0 = {horse: odds / 2 for horse, odds in win0.items()}
    win1 = dict(win0)
    win1["8"] = 8.0
    win1["4"] = 6.5
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    moved = [
        _snap(
            "2026-12-16T20:17:00+08:00",
            pool_win=1_000_000,
            pool_pla=400_000,
            win=win0,
            pla=pla0,
            lifecycle="OPEN",
            scene_status=0,
        ),
        _snap(
            "2026-12-16T20:17:20+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win=win1,
            pla=pla0,
            lifecycle="OPEN",
            scene_status=0,
        ),
    ]
    for snap in moved:
        store.append(snap)
    state = AppState(
        store_path=str(tmp_path / "s.jsonl"),
        scenes=[5],
        default_scene=5,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=1,
        min_delta_p=1,
        api_key=None,
        fetch_hkjc_results=False,
    )
    before = stats_payload(state, scene=5, date_id=571)
    held = overview_pick_horses(before["boards"]["latest_interval"])
    assert held
    assert [str(horse) for horse in held] != ["1", "2", "3", "4", "5", "6"]

    store.append(
        _snap(
            "2026-12-16T20:17:40+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win=win1,
            pla=pla0,
            lifecycle="OPEN",
            scene_status=0,
        )
    )
    after = stats_payload(state, scene=5, date_id=571)
    assert overview_pick_horses(after["boards"]["latest_interval"]) == held
    picks = picks_payload(state, scene=5, board="latest_interval")
    assert picks["horses"] == held
    live = leaderboard_payload(state.store, scene=5, min_delta_i=1, min_delta_p=1, date_id=571)
    assert [row["horse"] for row in live["leaderboard"][:6]] == [str(horse) for horse in held]


def test_unchanged_frames_without_a_prior_move_do_not_rank_by_horse_number(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    win = {"1": 3.0, "2": 6.0, "7": 4.5}
    for stamp in (
        "2026-12-16T20:17:00+08:00",
        "2026-12-16T20:17:20+08:00",
        "2026-12-16T20:17:40+08:00",
    ):
        store.append(
            _snap(
                stamp,
                pool_win=1_000_000,
                pool_pla=400_000,
                win=win,
                lifecycle="OPEN",
                scene_status=0,
            )
        )
    snaps = store.load_scene(5, date_id=571)
    assert live_interval_pair(snaps) is None
    assert build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0) is None
    payload = leaderboard_payload(store, scene=5, min_delta_i=1, min_delta_p=1)
    assert payload["leaderboard"] == []
    assert "no_attributable_delta" in payload["flags"]


def test_odds_only_change_still_updates_live_ranking():
    win0 = {"1": 3.0, "2": 6.0, "7": 4.5}
    snaps = [
        _snap(
            "2026-12-16T20:17:00+08:00",
            pool_win=1_000_000,
            pool_pla=400_000,
            win=win0,
            lifecycle="LATE",
        ),
        _snap(
            "2026-12-16T20:17:20+08:00",
            pool_win=1_000_000,
            pool_pla=400_000,
            win={"1": 2.4, "2": 6.0, "7": 4.5},
            lifecycle="LATE",
        ),
    ]
    pair = live_interval_pair(snaps)
    assert pair is not None
    assert pair[1].fetched_at == snaps[1].fetched_at
    board = build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    assert board is not None
    assert board.window["t2"] == snaps[1].fetched_at


def test_two_interval_board_sums_latest_two_changed_intervals_while_open():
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
    live = build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    two = build_two_interval_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    assert live is not None and two is not None
    assert live.delta_pool == 30_000
    assert two.window["kind"] == "two_interval"
    assert two.window["t1"] == snaps[0].fetched_at
    assert two.window["t2"] == snaps[2].fetched_at
    assert two.delta_pool_win == 100_000
    assert two.delta_pool_pla == 40_000
    assert two.delta_pool == 140_000


def test_two_interval_board_matches_sealed_last_interval():
    snaps = [
        _snap(
            "2026-12-16T20:39:50+08:00",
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
            "2026-12-16T20:40:40+08:00",
            pool_win=2_050_000,
            pool_pla=820_000,
            win={"1": 2.6, "2": 6.3, "7": 4.8},
            lifecycle="SEALED",
            scene_status=5,
        ),
    ]
    live = build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    two = build_two_interval_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    assert live is not None and two is not None
    assert two.window == live.window
    assert two.delta_pool == live.delta_pool
    assert [e.horse for e in two.leaderboard] == [e.horse for e in live.leaderboard]
    assert [e.delta_investment_est for e in two.leaderboard] == [
        e.delta_investment_est for e in live.leaderboard
    ]


def test_leaderboard_payload_keeps_single_interval_and_adds_two_interval(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    for snap in [
        _snap("2026-12-16T20:17:00+08:00", pool_win=1_000_000, pool_pla=400_000),
        _snap("2026-12-16T20:17:20+08:00", pool_win=1_080_000, pool_pla=430_000),
        _snap("2026-12-16T20:17:40+08:00", pool_win=1_100_000, pool_pla=440_000),
    ]:
        store.append(snap)
    payload = leaderboard_payload(store, scene=5, window=60, min_delta_i=1, min_delta_p=1)
    assert payload["delta_pool"] == 30_000
    assert payload["window"]["kind"] == "adjacent"
    assert payload["two_interval"]["window"]["kind"] == "two_interval"
    assert payload["two_interval"]["delta_pool"] == 140_000
    assert [row["horse"] for row in payload["leaderboard"]] != []
