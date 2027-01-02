"""Per-pool display indexes and the shared index cache."""

from __future__ import annotations

from dataclasses import replace

from conftest import seal_tail
from test_candidates import _series, _snap

from cashflow.anomalies import build_anomaly_boards
from cashflow.index_boards import build_index_boards
from cashflow.index_cache import (
    IndexCache,
    cached_anomaly_boards,
    cached_index_boards,
    cached_rank_points,
)
from cashflow.models import ComboMoney
from cashflow.pool_index import build_pool_index
from cashflow.rank_points import build_interval_rank_points
from cashflow.store import JsonlSnapshotStore
from cashflow.web import pool_index_payload


def _with_combo(snaps):
    out = []
    for i, s in enumerate(snaps):
        total = 900_000.0 + i * 90_000
        qin = {"1": total * 0.2, "2": total * 0.3, "3": total * 0.5}
        qpl = {"1": total * 0.3, "2": total * 0.5, "3": total * 0.2}
        out.append(replace(s, combo=ComboMoney({"QIN": qin, "QPL": qpl}, {"QIN": total, "QPL": total})))
    return out


def _top(board):
    return board["leaderboard"][0]["horse"]


def test_each_pool_ranks_on_its_own_money():
    snaps = _with_combo([
        _snap(20 - i, 1_000_000.0 + i * 100_000, {"1": 2.0, "2": 5.0, "3": 8.0}, {"1": 4.0, "2": 3.0, "3": 1.5})
        for i in range(10)
    ])
    pools = build_pool_index(snaps)["pools"]
    assert [_top(pools[p]["interval"]) for p in ("WIN", "PLA", "QIN", "QPL")] == ["1", "3", "3", "2"]
    assert [_top(pools[p]["rank_points"]) for p in ("WIN", "PLA", "QIN", "QPL")] == ["1", "3", "3", "2"]
    win = pools["WIN"]["interval"]
    assert win["delta_pool"] == 200_000
    assert abs(sum(r["delta_investment_est"] for r in win["leaderboard"]) - 200_000) < 1
    assert pools["WIN"]["rank_points"]["leaderboard"][0]["late_points"] > 0


def test_win_only_matches_combined_rank_points():
    snaps = seal_tail([replace(s, pla={}, pool={"WIN": s.pool_win, "PLA": 0.0}) for s in _series()])
    combined = build_interval_rank_points(snaps)
    mine = build_pool_index(snaps)["pools"]["WIN"]["rank_points"]
    assert mine["frozen"] is True
    assert mine["usable_intervals"] == combined["usable_intervals"] > 0
    assert mine["leaderboard"] == combined["leaderboard"]


def test_missing_combos_and_unchanged_pools():
    pools = build_pool_index(_series())["pools"]
    assert pools["QIN"]["available"] is False and pools["QIN"]["rank_points"]["leaderboard"] == []
    flat = [_snap(20 - i, 1_000_000.0, {"1": 3.0 + i * 0.1, "2": 5.0, "3": 8.0}) for i in range(5)]
    assert build_pool_index(flat)["pools"]["WIN"]["rank_points"]["usable_intervals"] == 0
    assert build_pool_index([])["pools"]["WIN"]["interval"]["leaderboard"] == []


def test_interval_uses_latest_change_of_that_pool():
    snaps = _with_combo(_series()[:5])
    last = replace(snaps[-1], fetched_at=_series()[5].fetched_at, pool={"WIN": 9e6, "PLA": 9e6})
    pools = build_pool_index(snaps + [last])["pools"]
    assert pools["WIN"]["interval"]["window"]["t2"] == last.fetched_at
    assert pools["QIN"]["interval"]["window"]["t2"] == snaps[-1].fetched_at


def test_payload_writes_nothing(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(_series())
    before = sorted(tmp_path.rglob("*"))
    out = pool_index_payload(store, scene=5)
    assert out["date_id"] == 571 and out["display_only"] is True
    assert sorted(tmp_path.rglob("*")) == before


def test_cache_reuse_invalidation_and_bound():
    cache = IndexCache(max_entries=2)
    calls = []

    def build():
        calls.append(1)
        return {"rows": [1]}

    snaps = _series()[:5]
    cache.get("x", snaps, build)["rows"].append(2)
    assert cache.get("x", [replace(s) for s in snaps], build) == {"rows": [1]}
    assert len(calls) == 1
    cache.get("x", _with_combo(snaps), build)  # same times, combo money arrived
    assert len(calls) == 2
    marked = snaps[:-1] + [replace(snaps[-1], raw_meta={"recording_ended": True})]
    cache.get("x", marked, build)
    assert len(calls) == 3
    cache.get("x", marked, build, "other")
    cache.get("y", marked, build)
    assert len(cache) == 2


def test_cached_existing_indexes_match():
    snaps = seal_tail(_with_combo(_series()))
    for _ in range(2):
        assert cached_rank_points(snaps) == build_interval_rank_points(snaps)
        assert cached_index_boards(snaps) == build_index_boards(snaps)
        assert cached_anomaly_boards(snaps, date_id=571) == build_anomaly_boards(snaps, date_id=571)
