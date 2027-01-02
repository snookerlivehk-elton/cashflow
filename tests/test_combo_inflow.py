"""連贏 and 位置Q inflow on the money-flow indexes."""

from __future__ import annotations

from dataclasses import replace

from cashflow.anomalies import build_anomaly_boards
from cashflow.checkpoints import build_checkpoint_board
from cashflow.attribution import interval_holding_deltas
from cashflow.combo_inflow import attach_combos, combo_delta, combo_horse_money, combo_money
from cashflow.combo_store import ComboStore, default_combo_dir
from cashflow.index_boards import build_index_boards
from cashflow.leaderboard import build_live_leaderboard
from cashflow.models import OddsSnapshot
from cashflow.rank_points import build_interval_rank_points
from cashflow.ranking import PLA_SCORE_WEIGHT, combined_amount
from cashflow.scoring_version import SCORING_VERSION
from cashflow.store import JsonlSnapshotStore


def _snap(
    fetched_at: str,
    *,
    win: dict[str, float],
    pla: dict[str, float] | None = None,
    pool_win: float = 1_000_000,
    pool_pla: float = 400_000,
    date_id: int = 576,
    scene_num: int = 1,
) -> OddsSnapshot:
    pla = pla or {h: max(1.2, round(o * 0.45, 2)) for h, o in win.items()}
    return OddsSnapshot(
        fetched_at=fetched_at,
        date_id=date_id,
        scene_num=scene_num,
        win=win,
        pla=pla,
        pool={"WIN": pool_win, "PLA": pool_pla, "QIN": 200_000, "QPL": 160_000},
        lifecycle="LATE",
        scene_status=1,
    )


def _combo_row(fetched_at: str, *, qin_pool: float, qpl_pool: float, qin=None, qpl=None) -> dict:
    return {
        "fetched_at": fetched_at,
        "date_id": 576,
        "scene_num": 1,
        "pool": {"QIN": qin_pool, "QPL": qpl_pool},
        "qin": qin or {"1_2": 8.0, "1_3": 18.0, "2_3": 12.0},
        "qpl": qpl or {"1_2": 6.0, "1_3": 14.0, "2_3": 10.0},
    }


def test_combo_split_is_half_and_field_equals_pool():
    money = combo_horse_money({"1_2": 8.0, "1_3": 18.0, "2_3": 12.0}, 120_000)
    assert abs(sum(money.values()) - 120_000) < 1e-6
    attached = combo_money(_combo_row("t", qin_pool=120_000, qpl_pool=90_000))
    assert attached is not None
    assert abs(sum(attached.money["QIN"].values()) - 120_000) < 1e-6
    assert abs(sum(attached.money["QPL"].values()) - 90_000) < 1e-6
    assert PLA_SCORE_WEIGHT == 1.0
    assert SCORING_VERSION == 6
    assert combined_amount(100.0, 40.0, delta_combo=25.0) == 165.0


def test_missing_combo_keeps_win_pla_and_does_not_invent_odds():
    t1 = _snap("2026-12-30T12:00:00+08:00", win={"1": 5.0, "2": 7.0, "3": 9.0})
    t2 = _snap(
        "2026-12-30T12:00:30+08:00",
        win={"1": 4.6, "2": 7.1, "3": 9.2},
        pool_win=1_080_000,
        pool_pla=430_000,
    )
    only_first = attach_combos(
        [t1, t2],
        {t1.fetched_at: combo_money(_combo_row(t1.fetched_at, qin_pool=200_000, qpl_pool=160_000))},
    )
    assert only_first[0].combo is not None
    assert only_first[1].combo is None
    assert combo_delta(only_first[0], only_first[1]) == ({}, 0.0)
    plain = build_live_leaderboard([t1, t2], min_abs_delta_i=0.0, min_delta_p=0.0)
    missing = build_live_leaderboard(only_first, min_abs_delta_i=0.0, min_delta_p=0.0)
    assert plain is not None and missing is not None
    assert [e.horse for e in plain.leaderboard] == [e.horse for e in missing.leaderboard]
    assert all(e.delta_combo is None for e in missing.leaderboard)
    for left, right in zip(plain.leaderboard, missing.leaderboard):
        assert abs((left.delta_investment_est or 0) - (right.delta_investment_est or 0)) < 1e-6


def test_combo_inflow_changes_money_indexes_only():
    t1 = _snap("2026-12-30T12:00:00+08:00", win={"1": 5.0, "2": 7.0, "3": 9.0})
    t2 = _snap(
        "2026-12-30T12:00:30+08:00",
        win={"1": 4.6, "2": 7.1, "3": 9.2},
        pool_win=1_080_000,
        pool_pla=430_000,
    )
    rows = {
        t1.fetched_at: combo_money(_combo_row(
            t1.fetched_at, qin_pool=200_000, qpl_pool=160_000,
            qin={"1_2": 10.0, "1_3": 20.0, "2_3": 8.0},
        )),
        t2.fetched_at: combo_money(_combo_row(
            t2.fetched_at, qin_pool=260_000, qpl_pool=210_000,
            qin={"1_2": 6.0, "1_3": 22.0, "2_3": 9.0},
        )),
    }
    with_combo = attach_combos([t1, t2], rows)
    plain = build_live_leaderboard([t1, t2], min_abs_delta_i=0.0, min_delta_p=0.0)
    combo = build_live_leaderboard(with_combo, min_abs_delta_i=0.0, min_delta_p=0.0)
    assert plain is not None and combo is not None
    assert combo.pool == "WIN+PLA+QIN+QPL"
    by_plain = {e.horse: e.delta_investment_est for e in plain.leaderboard}
    by_combo = {e.horse: e for e in combo.leaderboard}
    assert any(
        abs((by_combo[h].delta_investment_est or 0) - (by_plain[h] or 0)) > 1.0
        for h in by_plain
    )
    for horse, row in by_combo.items():
        assert row.delta_combo is not None
        assert abs(
            (row.delta_investment_est or 0)
            - ((row.delta_win or 0) + (row.delta_pla or 0) + row.delta_combo)
        ) < 0.02

    shorten_plain = build_index_boards([t1, t2])
    shorten_combo = build_index_boards(with_combo)
    assert shorten_plain["shorten"]["leaderboard"] == shorten_combo["shorten"]["leaderboard"]
    assert shorten_plain["gap_widen"]["leaderboard"] == shorten_combo["gap_widen"]["leaderboard"]
    assert "1－比值" in shorten_combo["shorten"]["hint_zh"]
    assert "位置占比" in shorten_combo["gap_widen"]["hint_zh"]


def test_rank_points_burst_and_cumulative_use_combo(tmp_path):
    snaps = [
        _snap("2026-12-30T12:00:00+08:00", win={"1": 5.0, "2": 7.0, "3": 9.0}),
        _snap(
            "2026-12-30T12:00:30+08:00",
            win={"1": 3.2, "2": 8.0, "3": 10.0},
            pool_win=1_400_000,
            pool_pla=520_000,
        ),
    ]
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.extend(snaps)
    combo_store = ComboStore(default_combo_dir(store.path))
    combo_store.append(_combo_row(snaps[0].fetched_at, qin_pool=200_000, qpl_pool=160_000))
    combo_store.append(_combo_row(
        snaps[1].fetched_at, qin_pool=280_000, qpl_pool=220_000,
        qin={"1_2": 4.0, "1_3": 20.0, "2_3": 12.0},
    ))
    loaded = store.load_scene(1, date_id=576)
    assert loaded[0].combo is not None and loaded[1].combo is not None
    assert "combo" not in snaps[0].to_dict()

    plain_points = build_interval_rank_points(snaps)
    combo_points = build_interval_rank_points(loaded)
    assert combo_points["pla_weight"] == 1.0
    assert "連贏" in combo_points["hint_zh"]
    assert combo_points["leaderboard"]

    plain_burst = build_anomaly_boards(snaps)
    combo_burst = build_anomaly_boards(loaded)
    assert combo_burst["threshold_basis"] == "absolute_delta_win_plus_delta_pla"
    if combo_burst["live_board"]:
        assert "delta_combo" in combo_burst["live_board"][0]
    if plain_burst["live_board"]:
        assert "delta_combo" not in plain_burst["live_board"][0]

    board = build_checkpoint_board(loaded, min_abs_delta_i=0.0)
    assert board is not None
    sealed = board.frames[-1]
    assert any(row.delta_combo is not None for row in sealed.leaderboard)
    assert any(row.cum_combo is not None for row in sealed.cumulative_leaderboard)
    assert board.scoring_version == 6


def test_load_scene_attaches_only_matching_combo_rows(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    first = _snap("2026-12-30T12:00:00+08:00", win={"1": 5.0, "2": 7.0})
    second = _snap("2026-12-30T12:00:30+08:00", win={"1": 4.5, "2": 7.2}, pool_win=1_050_000)
    store.extend([first, second])
    ComboStore(default_combo_dir(store.path)).append(
        _combo_row(first.fetched_at, qin_pool=200_000, qpl_pool=160_000)
    )
    loaded = store.load_scene(1, date_id=576)
    assert loaded[0].combo is not None
    assert loaded[1].combo is None
    rewritten = replace(loaded[0], combo=None)
    assert rewritten.to_dict().get("combo") is None


def test_combo_delta_allocates_negative_half_share():
    t1 = _snap("2026-12-30T12:00:00+08:00", win={"1": 5.0, "2": 7.0, "3": 9.0})
    t2 = _snap("2026-12-30T12:00:30+08:00", win={"1": 5.0, "2": 7.0, "3": 9.0})
    rows = {
        t1.fetched_at: combo_money(_combo_row(
            t1.fetched_at, qin_pool=200_000, qpl_pool=160_000,
            qin={"1_2": 4.0, "1_3": 20.0, "2_3": 20.0},
            qpl={"1_2": 4.0, "1_3": 20.0, "2_3": 20.0},
        )),
        t2.fetched_at: combo_money(_combo_row(
            t2.fetched_at, qin_pool=220_000, qpl_pool=180_000,
            qin={"1_2": 12.0, "1_3": 8.0, "2_3": 20.0},
            qpl={"1_2": 12.0, "1_3": 8.0, "2_3": 20.0},
        )),
    }
    attached = attach_combos([t1, t2], rows)
    before = attached[0].combo.money["QIN"]
    after = attached[1].combo.money["QIN"]
    raw = {horse: after.get(horse, 0.0) - before.get(horse, 0.0) for horse in set(before) | set(after)}
    assert min(raw.values()) < 0
    allocated, pool_delta = combo_delta(attached[0], attached[1])
    qin = interval_holding_deltas(before, after, 20_000)
    qpl = interval_holding_deltas(
        attached[0].combo.money["QPL"], attached[1].combo.money["QPL"], 20_000
    )
    assert abs(pool_delta - 40_000) < 1e-6
    assert all(amount >= -1e-9 for amount in allocated.values())
    assert abs(sum(allocated.values()) - pool_delta) < 1e-6
    for horse in allocated:
        assert abs(allocated[horse] - (qin.get(horse, 0.0) + qpl.get(horse, 0.0))) < 1e-6
