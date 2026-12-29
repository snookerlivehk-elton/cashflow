"""All-pool inflow across the indices."""

from __future__ import annotations

from conftest import seal_tail
from test_candidates import _series

from cashflow.anomalies import build_anomaly_boards
from cashflow.checkpoint_stats import attach_stat_boards
from cashflow.checkpoints import build_checkpoint_board, build_cumulative_series
from cashflow.combo_inflow import combo_delta, combo_horse_money
from cashflow.combo_store import ComboStore, default_combo_dir
from cashflow.curves import build_late_curve, series_at
from cashflow.index_boards import build_index_boards, full_inflow
from cashflow.leaderboard import build_live_leaderboard, build_rolling_leaderboard
from cashflow.rank_points import build_interval_rank_points
from cashflow.rebuild import _load_day
from cashflow.store import JsonlSnapshotStore


def _store(tmp_path):
    snaps = seal_tail(_series())
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.extend(snaps)
    combos = ComboStore(default_combo_dir(store.path))
    for i, snap in enumerate(snaps[:60]):
        q = {"1_2": 8.0, "1_3": 4.0, "2_3": 2.0}
        pool = 1_000_000.0 + i * 500_000
        combos.append({"fetched_at": snap.fetched_at, "date_id": snap.date_id, "scene_num": snap.scene_num,
                       "pool": {"QIN": pool, "QPL": pool}, "qin": q, "qpl": q})
    return store, snaps


def test_combo_money_splits_each_combination():
    money = combo_horse_money({"1_2": 4.0, "1_3": 4.0, "2_3": 999}, 1000.0)
    assert money == {"1": 500.0, "2": 250.0, "3": 250.0}


def test_store_attaches_combos_without_saving_them(tmp_path):
    store, snaps = _store(tmp_path)
    loaded = store.load_scene(5, date_id=571)
    assert loaded[0].combo is not None and loaded[-1].combo is loaded[59].combo
    assert "combo" not in loaded[0].to_dict()
    assert _load_day(store.path, 571)[0][5][10].combo == loaded[10].combo
    delta, pool = combo_delta(loaded[0], loaded[1])
    assert pool == 1_000_000.0 and abs(sum(delta.values()) - pool) < 1e-6


def test_every_index_includes_combo_inflow(tmp_path):
    store, plain = _store(tmp_path)
    snaps = store.load_scene(5, date_id=571)

    board = build_live_leaderboard(snaps)
    base = {e.horse: e.delta_investment_est for e in build_live_leaderboard(plain).leaderboard}
    assert board.pool == "WIN+PLA+QIN+QPL"
    for e in board.leaderboard:
        assert e.delta_combo > 0
        assert abs(e.delta_investment_est - base[e.horse] - e.delta_combo) < 1e-6
    assert build_rolling_leaderboard(snaps).delta_pool_combo > 0

    series = build_cumulative_series(snaps)[-1]
    assert abs(sum(series.cum_combo.values()) - series.pool_combo) < 1e-3
    assert abs(series.cum["3"] - series.cum_win["3"] - series.cum_pla["3"] - series.cum_combo["3"]) < 1e-6

    cps = build_checkpoint_board(snaps, min_abs_delta_i=0.0)
    attach_stat_boards(cps, snaps)
    last = cps.frames[-1]
    row = last.leaderboard[0]
    assert row.delta_investment_est > row.delta_win + row.delta_pla

    curve = build_late_curve(snaps)
    top = series_at(curve)["leaderboard"][0]
    assert top["delta_investment_est"] > top["delta_win"] + top["delta_pla"]

    events = build_anomaly_boards(snaps)
    old = build_anomaly_boards(plain)
    assert sum(r["event_count"] for r in events["count_board"]) > sum(r["event_count"] for r in old["count_board"])

    points = {r["horse"]: r["points"] for r in build_interval_rank_points(snaps)["leaderboard"]}
    before = {r["horse"]: r["points"] for r in build_interval_rank_points(plain)["leaderboard"]}
    assert points["3"] > before["3"]

    index = build_index_boards(snaps)
    score = next(r["score"] for r in index["shorten"]["leaderboard"] if r["horse"] == "3")
    assert abs(score - full_inflow(snaps[0], snaps[59])["3"]) < 1e-6
    assert score > full_inflow(plain[0], plain[59])["3"]
    stored = next(r["score"] for r in last.stat_boards["odds_shorten"] if r["horse"] == "3")
    assert abs(stored - score) < 1e-6
