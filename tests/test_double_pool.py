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


def test_double_pool_stays_out_of_official_scoring():
    from conftest import seal_tail

    from cashflow.anomalies import build_anomaly_boards
    from cashflow.checkpoints import build_checkpoint_board
    from cashflow.fund_board import attach_fund_display, build_fund_board
    from cashflow.leaderboard import build_live_leaderboard, build_rolling_leaderboard
    from cashflow.rank_points import build_interval_rank_points

    plain = seal_tail(_series())
    mixed = [
        replace(s, pool={**s.pool, "DBL": 500_000.0 + 150_000.0 * min(i, 59)})
        for i, s in enumerate(plain)
    ]

    def scored(snaps):
        fund = attach_fund_display(
            build_fund_board(snaps), snaps, store_path="", scene=5, date_id=571, places={}
        )
        return [
            build_live_leaderboard(snaps).to_dict(),
            build_rolling_leaderboard(snaps[:40], window_seconds=600).to_dict(),
            build_interval_rank_points(snaps),
            build_anomaly_boards(snaps),
            build_checkpoint_board(snaps).to_dict(),
            fund,
        ]

    assert scored(mixed) == scored(plain)
    assert all(row["dbl_up"] is None and row["dbl_down"] is None for row in scored(mixed)[-1]["rows"])


def test_display_stays_out_of_official_scoring():
    assert SCORING_VERSION == 6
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
    assert "孖寶獨立，不計入正式資金指數" in HINT_ZH
    assert "<th>獨贏側</th>" not in PAGE_HTML
