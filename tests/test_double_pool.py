"""孖寶 display estimates. Reference only."""

from __future__ import annotations

from dataclasses import replace

from cashflow.attribution import implied_investments
from cashflow.consensus import WEIGHTS
from cashflow.double_pool import HINT_ZH, pool_dbl, split_by_win
from cashflow.money_list import build_money_list
from cashflow.scoring_version import SCORING_VERSION
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, money_list_payload
from test_candidates import _series


def _with_dbl(snaps, pool, *, scene=None):
    out = []
    for snap in snaps:
        row = replace(snap, pool={**snap.pool, "DBL": pool})
        if scene is not None:
            row = replace(row, scene_num=scene)
        out.append(row)
    return out


def test_split_matches_win_pool_method():
    win = {"1": 2.0, "2": 4.0, "3": 8.0}
    pool = 1_000_000.0
    assert split_by_win(win, pool) == implied_investments(win, pool)
    assert abs(sum(split_by_win(win, pool).values()) - pool) < 1e-6


def test_double_split_excludes_win_999():
    win = {"1": 2.0, "2": 4.0, "3": 999.0}
    pool = 1_000_000.0
    money = split_by_win(win, pool)
    assert set(money) == {"1", "2"}
    assert "3" not in money
    assert abs(sum(money.values()) - pool) < 1e-6
    current = [
        replace(snap, win={**snap.win, "3": 999.0})
        for snap in _with_dbl(_series(), 800_000, scene=2)
    ]
    previous = _with_dbl(_series(), 500_000, scene=1)
    out = build_money_list(current, previous_snapshots=previous, last_scene=9)
    horses = {row["horse"] for row in out["rows"]}
    assert "3" not in horses
    assert current[-1].win["3"] == 999.0
    assert abs(sum(row["dbl_up"]["money"] for row in out["rows"]) - 800_000) < 1e-3
    now_pool = out["pools"]["WIN"]
    assert abs(sum(row["win"]["money"] for row in out["rows"]) - now_pool) < 1e-3


def test_up_and_down_each_sum_to_their_pool_and_are_not_added():
    current = _with_dbl(_series(), 800_000, scene=2)
    previous = _with_dbl(_series(), 500_000, scene=1)
    out = build_money_list(current, previous_snapshots=previous, last_scene=9)
    assert out["double"]["up_pool"] == 800_000
    assert out["double"]["down_pool"] == 500_000
    up = sum(row["dbl_up"]["money"] for row in out["rows"])
    down = sum(row["dbl_down"]["money"] for row in out["rows"])
    assert abs(up - 800_000) < 1e-3
    assert abs(down - 500_000) < 1e-3
    assert abs((up + down) - 800_000) > 1
    for row in out["rows"]:
        assert row["dbl_up"]["estimate"] is True
        assert row["dbl_up"]["label_zh"] == "估算"
        assert row["dbl_down"]["label_zh"] == "估算"
        win_total = sum(item["win"]["money"] for item in out["rows"])
        win_share = row["win"]["money"] / win_total
        assert abs(row["dbl_up"]["money"] - win_share * 800_000) < 1e-3
        assert abs(row["dbl_down"]["money"] - win_share * 500_000) < 1e-3


def test_last_race_has_no_up_leg():
    snaps = _with_dbl(_series(), 700_000, scene=9)
    previous = _with_dbl(_series(), 400_000, scene=8)
    out = build_money_list(snaps, previous_snapshots=previous, last_scene=9)
    assert out["double"]["last_race"] is True
    assert out["double"]["up_pool"] is None
    assert out["double"]["has_up"] is False
    assert out["double"]["down_pool"] == 400_000
    assert all(row["dbl_up"] is None for row in out["rows"])
    assert all(row["dbl_down"]["money"] is not None for row in out["rows"])


def test_first_race_has_no_down_without_previous_snapshot():
    snaps = _with_dbl(_series(), 600_000, scene=1)
    out = build_money_list(snaps, last_scene=9)
    assert out["double"]["first_race"] is True
    assert out["double"]["up_pool"] == 600_000
    assert out["double"]["down_pool"] is None
    assert all(row["dbl_down"] is None for row in out["rows"])


def test_first_race_down_uses_previous_snapshot_when_present():
    snaps = _with_dbl(_series(), 600_000, scene=1)
    previous = _with_dbl(_series(), 250_000, scene=0)
    out = build_money_list(snaps, previous_snapshots=previous, last_scene=9)
    assert out["double"]["down_pool"] == 250_000
    assert abs(sum(row["dbl_down"]["money"] for row in out["rows"]) - 250_000) < 1e-3


def test_missing_dbl_leaves_estimates_empty():
    out = build_money_list(_series(), last_scene=9)
    assert pool_dbl(_series()[-1]) is None
    assert out["double"]["up_pool"] is None
    assert all(row["dbl_up"] is None and row["dbl_down"] is None for row in out["rows"])


def test_payload_reads_previous_scene_pool(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(_with_dbl(_series(), 500_000, scene=1))
    store.extend(_with_dbl(_series(), 800_000, scene=2))
    out = money_list_payload(store, scene=2, date_id=571, last_scene=9)
    assert out["double"]["up_pool"] == 800_000
    assert out["double"]["down_pool"] == 500_000
    assert out["double"]["down_scene"] == 1


def test_win_side_folds_double_into_official_inflow():
    from cashflow.attribution import attribute_win_delta, attribute_win_side_delta
    from cashflow.leaderboard import build_live_leaderboard
    from cashflow.models import OddsSnapshot

    def snap(at, win_pool, dbl, odds):
        pool = {"WIN": win_pool, "PLA": win_pool}
        if dbl:
            pool["DBL"] = dbl
        return OddsSnapshot(
            fetched_at=at, date_id=571, scene_num=2, win=odds,
            pla={h: v / 2 for h, v in odds.items()}, pool=pool, lifecycle="LATE",
        )

    odds = {"1": 2.0, "2": 4.0}
    t1 = snap("2026-12-16T19:00:00+08:00", 1_000_000, 200_000, odds)
    t2 = snap("2026-12-16T19:00:10+08:00", 1_100_000, 300_000, odds)
    pure = attribute_win_delta(t1, t2, skip_unchanged=False)
    side = attribute_win_side_delta(t1, t2, skip_unchanged=False)
    assert abs(pure.delta_pool - 100_000) < 1e-6
    assert abs(side.delta_pool - 200_000) < 1e-6
    board = build_live_leaderboard([t1, t2])
    by_horse = {row.horse: row for row in board.leaderboard}
    assert abs(by_horse["1"].delta_win - side.horses[0].delta_investment_est) < 1e-6
    assert abs(board.delta_pool_win - 200_000) < 1e-6


def test_display_stays_out_of_official_scoring():
    assert SCORING_VERSION == 4
    assert "dbl" not in WEIGHTS and "DBL" not in WEIGHTS
    assert "孖寶上（估算）" not in PAGE_HTML
    assert "fund-dbl\">孖寶上" in PAGE_HTML
    assert "未有每個節點組合賠率，不顯示、不估算" in PAGE_HTML
    assert "孖寶先不加" in PAGE_HTML
    assert "金額單位：萬" in PAGE_HTML
    assert "pool-chart-bars" in PAGE_HTML
    assert "每匹馬一條彩池分布" in PAGE_HTML
    assert "正式綜合指數" in PAGE_HTML
    assert "孖T" not in PAGE_HTML
    assert "pool.DT" not in PAGE_HTML
    assert "這些估算不進入任何正式指數" not in HINT_ZH
