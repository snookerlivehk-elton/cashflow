"""Hit rate, baseline, withdrawn horses and incomplete races."""

from __future__ import annotations

from datetime import timedelta

from conftest import seal_tail
from test_checkpoint_stats import _series
from test_hypothetical_returns import _official_race, _seed_two_sealed_races

from cashflow.anomalies import build_anomaly_boards
from cashflow.checkpoint_stats import attach_stat_boards, drop_absent_horses
from cashflow.checkpoint_store import CheckpointBoardStore
from cashflow.checkpoints import build_checkpoint_board
from cashflow.hit_rate import hit_counts, incomplete_odds, odds_baseline_ranks
from cashflow.hkjc_results import parse_local_results, withdrawn_horses
from cashflow.hypothetical_returns import (
    ensure_meeting_results,
    evaluate_hypothetical_returns,
    settle_and_store_meeting,
    settle_pool_bet,
)
from conftest import settle_day
from cashflow.models import OddsSnapshot, parse_fetched_at
from cashflow.rank_points import build_interval_rank_points
from cashflow.result_store import ResultStore
from cashflow.return_store import ReturnStore
from cashflow.store import JsonlSnapshotStore


def test_local_results_parse_withdrawn_and_odds(fixtures_dir):
    html = (fixtures_dir / "hkjc-localresults-st-20261226-r1.html").read_text(encoding="utf-8")
    runners = parse_local_results(html)
    assert len(runners) == 14
    assert runners[0]["horse"] == "9" and runners[0]["place_zh"] == "1"
    assert runners[0]["odds_win"] > 1
    assert withdrawn_horses(runners) == ["3"]
    assert withdrawn_horses([{"horse": "4", "place_zh": "PU"}]) == []


def test_withdrawn_bets_are_refunded():
    win = settle_pool_bet(["3", "1"], "WIN", {"1": 40.0}, ["3"])
    assert (win["payout"], win["hits"], win["refunds"], win["net"]) == (50.0, 1, 1, 30.0)
    q = settle_pool_bet(["3", "1", "2"], "QUINELLA", {"1,2": 50.0}, ["3"])
    assert (q["payout"], q["hits"], q["refunds"]) == (70.0, 1, 2)


def test_baseline_and_hit_counts():
    assert odds_baseline_ranks({"5": 3.0, "2": 3.0, "1": 999.0, "7": 2.0}) == ["7", "2", "5"]
    race = {"payouts": {"WIN": [{"combo": "2", "amount": 30}, {"combo": "4", "amount": 30}],
                        "PLACE": [{"combo": "2", "amount": 12}, {"combo": "4", "amount": 12}],
                        "QUINELLA": [{"combo": "2,4", "amount": 80}]},
            "withdrawn": ["9"]}
    assert hit_counts(["4", "1"], "WIN", race) == (1, 1)
    assert hit_counts(["9", "2", "1"], "PLACE", race) == (1, 2)
    assert hit_counts(["2"], "QUINELLA", race) is None
    assert hit_counts(["2", "4", "9"], "QUINELLA", race) == (1, 1)
    assert hit_counts([], "WIN", race) is None


def test_incomplete_odds():
    race = {"runners": [{"horse": "1", "odds_win": 4.2}, {"horse": "2", "odds_win": None}]}
    assert incomplete_odds({"1": 4.2}, race)["incomplete"] is False
    assert incomplete_odds({"1": 5.0}, race)["mismatched"] == ["1"]
    assert incomplete_odds({"1": 5.0}, {}) is None


def _meeting(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed_two_sealed_races(store, 574)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    results.save(574, {"date_id": 574, "race_date": "2026-12-26", "venue_zh": "沙田", "status": "ok",
                       "races": {"1": _official_race(1, "1", 40.0), "2": _official_race(2, "2", 40.0)}})
    return store, results, returns


def test_returns_report_hit_rate_baseline_and_incomplete(tmp_path, monkeypatch):
    store, results, returns = _meeting(tmp_path)
    settle_day(store, results, returns, 574)
    stored = returns.load(574)
    for rec in stored["races"].values():
        for key in ("odds_win", "seal_odds_win", "withdrawn"):
            rec.pop(key)
    returns.save(574, stored)

    def runners(_day, _venue, scene):
        first = 4.2 if scene == 1 else 9.9
        return [{"horse": "1", "place_zh": "1", "odds_win": first},
                {"horse": "2", "place_zh": "2", "odds_win": 6.1},
                {"horse": "3", "place_zh": "WV", "odds_win": None}]

    monkeypatch.setattr("cashflow.hypothetical_returns.fetch_race_runners", runners)
    ensure_meeting_results(store, results, 574, runners=True)
    settle_and_store_meeting(store, results, returns, 574, fetch=False)
    payload = evaluate_hypothetical_returns(store, results, returns, date_id=574, fetch=False)
    assert returns.load(574)["races"]["1"]["withdrawn"] == ["3"]
    assert payload["n_incomplete"] == 1 and payload["incomplete"][0]["scene_num"] == 2
    base = payload["baseline"]
    assert (base["hit_count"], base["hit_sample"], base["hit_rate"]) == (2, 2, 1.0)
    row = next(r for r in payload["rows"] if r["board"] == "latest_interval")
    assert row["hit_sample"] == 2 and row["baseline_hit_rate"] == 1.0
    assert row["vs_baseline"] == row["hit_rate"] - 1.0

    kept = evaluate_hypothetical_returns(
        store, results, returns, date_id=574, fetch=False, exclude_incomplete=True
    )
    assert kept["baseline"]["hit_sample"] == 1 and kept["n_incomplete"] == 1


def test_checkpoint_returns_carry_baseline(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(_series(sealed=True))
    results = ResultStore(tmp_path / "results")
    results.save(571, {"date_id": 571, "race_date": "2026-12-16", "races": {"5": _official_race(5, "7", 30.0)}})
    cp_returns = ReturnStore(tmp_path / "returns" / "checkpoints")
    checkpoints = CheckpointBoardStore(tmp_path / "checkpoints")
    returns = ReturnStore(tmp_path / "returns")
    settle_day(
        store, results, returns, 571,
        checkpoint_returns=cp_returns, checkpoints=checkpoints,
    )
    payload = evaluate_hypothetical_returns(
        store, results, returns, fetch=False, checkpoint="T-5",
        checkpoint_returns=cp_returns, checkpoints=checkpoints,
    )
    assert payload["baseline"]["hit_rate"] == 1.0
    rec = cp_returns.load(571)["checkpoints"]["T-5"]["races"]["5"]
    assert set(rec["odds_win"]) == {"1", "2", "7"} and rec["seal_odds_win"]


def _scratched_series():
    start = parse_fetched_at("2026-12-16T19:40:00+08:00")
    snaps = []
    for i in range(20):
        win = {"1": 3.0 - i * 0.01, "2": 5.0, "3": 8.0}
        if i >= 15:
            win.pop("1")
        snaps.append(OddsSnapshot(
            fetched_at=(start + timedelta(seconds=30 * i)).isoformat(), date_id=571, scene_num=5,
            win=win, pla={h: v / 2 for h, v in win.items()},
            pool={"WIN": 3_000_000.0 + i * 400_000, "PLA": 3_000_000.0 + i * 400_000},
            lifecycle="LATE", scene_status=1, raw_meta={"post_time": "2026-12-16T20:00:00+08:00"},
        ))
    return seal_tail(snaps)


def test_horses_without_odds_leave_boards():
    snaps = _scratched_series()
    early = [r["horse"] for r in build_anomaly_boards(snaps[:15])["count_board"]]
    assert "1" in early
    assert "1" not in [r["horse"] for r in build_anomaly_boards(snaps)["count_board"]]
    points = build_interval_rank_points(snaps)["leaderboard"]
    assert [r["horse"] for r in points] and "1" not in [r["horse"] for r in points]
    assert points[0]["rank"] == 1

    board = attach_stat_boards(build_checkpoint_board(snaps), snaps)
    stats = board.frames[-1].stat_boards
    for key in ("rank_points", "burst_count"):
        assert "1" not in [r["horse"] for r in stats[key]]
    stats["rank_points"].insert(0, {"rank": 1, "horse": "1", "points": 999, "odds_win": None})
    assert drop_absent_horses(board)
    assert "1" not in [r["horse"] for r in stats["rank_points"]]
    assert not drop_absent_horses(board)
