"""Candidate indices, evaluate and form data."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import timedelta

from conftest import seal_tail

from cashflow.candidates import CANDIDATE_DEFS, IntervalWindow, candidate_ranks, gap_widen_scores_v2, has_candidates
from cashflow.checkpoint_stats import PICK_BOARD_IDS, attach_stat_boards, fill_candidates
from cashflow.checkpoint_store import CheckpointBoardStore
from cashflow.checkpoints import build_checkpoint_board
from cashflow.cli import main
from cashflow.consensus import WEIGHTS, board_overlap
from cashflow.form_store import merge_result_form, save_helper_form
from cashflow.hypothetical_returns import BOARD_DEFS, CHECKPOINT_BOARD_DEFS
from cashflow.index_boards import gap_widen_scores
from cashflow.models import OddsSnapshot, parse_fetched_at
from cashflow.rank_points import build_interval_rank_points
from cashflow.result_store import ResultStore
from cashflow.store import JsonlSnapshotStore

POST = "2026-12-16T20:00:00+08:00"


def _snap(minutes: float, pool: float, win=None, pla=None) -> OddsSnapshot:
    t = parse_fetched_at(POST) - timedelta(minutes=minutes)
    win = win or {"1": 3.0, "2": 5.0, "3": 8.0}
    return OddsSnapshot(
        fetched_at=t.isoformat(), date_id=571, scene_num=5, win=win,
        pla=pla or {h: v / 2 for h, v in win.items()},
        pool={"WIN": pool, "PLA": pool}, lifecycle="LATE", scene_status=1,
        raw_meta={"post_time": POST},
    )


def _series():
    return [_snap(60 - i, 1_000_000.0 + i * 100_000, {"1": 3.0 + (i % 2) * 0.1, "2": 5.0, "3": 8.0}) for i in range(60)]


def test_candidates_stay_out_of_official_outputs():
    ids = {c["id"] for c in CANDIDATE_DEFS}
    assert not ids & set(PICK_BOARD_IDS) and not ids & set(WEIGHTS)
    assert not ids & {b["id"] for b in BOARD_DEFS + CHECKPOINT_BOARD_DEFS}


def test_five_minute_window_sums_inflow():
    from cashflow.seal import resolve_seal

    snaps = _series()
    end = parse_fetched_at(snaps[-1].fetched_at)
    scores = IntervalWindow(snaps, resolve_seal(snaps), end).scores(end)
    assert abs(sum(scores.values()) - 1_000_000.0) < 1e-6


def test_gated_place_catchup():
    first = _snap(10, 1_000_000.0, {"1": 4.0, "2": 4.0}, {"1": 2.0, "2": 2.0})
    drift = _snap(5, 2_000_000.0, {"1": 6.0, "2": 3.0}, {"1": 2.0, "2": 2.0})
    assert gap_widen_scores(drift.win, drift.pla, first.win, first.pla)["1"] > 0
    assert gap_widen_scores_v2(drift, first)["1"] == 0
    rise = _snap(5, 2_000_000.0, {"1": 4.0, "2": 4.0}, {"1": 1.6, "2": 2.6})
    assert gap_widen_scores_v2(rise, first)["1"] > 0
    assert gap_widen_scores_v2(replace(rise, pool=first.pool), first)["1"] == 0


def test_late_points_only_after_t30():
    snaps = _series()
    early = build_interval_rank_points(snaps[:25])["leaderboard"]
    assert early and all(r["late_points"] == 0 and r["points"] > 0 for r in early)
    late = build_interval_rank_points(snaps)["leaderboard"]
    assert all(0 < r["late_points"] < r["points"] for r in late)


def test_fill_candidates_matches_and_keeps_official():
    snaps = seal_tail(_series())
    board = attach_stat_boards(build_checkpoint_board(snaps), snaps)
    assert has_candidates(board)
    before = copy.deepcopy(board.to_dict())
    for frame in board.frames:
        frame.stat_boards.pop("candidate_version")
        frame.stat_boards["candidates"] = {}
    assert fill_candidates(board, snaps)
    assert board.to_dict() == before
    assert candidate_ranks(board.frames[-1].stat_boards, "interval_5m")[0] == "1"


def test_overlap():
    out = board_overlap({"interval": {"1": 1, "2": 2, "3": 3}, "shorten": {"3": 1, "4": 2}}, ["1", "2", "5"])
    row = out["rows"][0]
    assert row["market"] == 2 and row["with"]["shorten"] == 1


def test_evaluate_is_read_only(tmp_path, capsys):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.extend(seal_tail(_series()))
    cps = CheckpointBoardStore(tmp_path / "checkpoints")
    board = cps.upsert_from_snapshots(store.load_scene(5))
    for frame in board.frames:
        frame.stat_boards.pop("candidate_version")
    cps.save(board)
    ResultStore(tmp_path / "results").save(571, {"race_date": "2026-12-16", "races": {"5": {
        "finish": [{"place": 1, "horse": "1"}],
        "payouts": {"WIN": [{"combo": "1", "amount": 30.0}], "PLACE": [{"combo": "1", "amount": 15.0}]},
    }}})
    files = lambda: {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}  # noqa: E731
    before = files()
    assert main(["evaluate", "--store", str(store.path), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert files() == before
    assert report["races"] == 1
    row = next(b for b in report["boards"] if b["id"] == "interval_5m")
    assert row["WIN"]["hit_rate"] == 1.0 and row["WIN"]["vs_baseline"] == 0.0
    assert main(["evaluate", "--store", str(store.path)]) == 0
    assert "市場熱門對照" in capsys.readouterr().out


def test_form_store(tmp_path):
    helper = {"data": {"1": {"title": "2026年12月16日 18:40 跑馬地 草地 第一場 2200米", "horse": [
        {"num": "1", "name": "甲", "jockey": "乙", "trainer": "丙", "handicapWeight": "135",
         "runnerRating": "40", "match_all": "6(0-0-0)", "lastMatch": {"date": "29/11/26", "scene": "6"}}]}}}
    assert not save_helper_form(tmp_path, 571, helper, "2026-12-20")
    assert save_helper_form(tmp_path, 571, helper, "2026-12-16")
    meeting = {"races": {"1": {"runners": [{"horse": "1", "draw": "7", "jockey": "丁", "weight": "---"}]}}}
    assert merge_result_form(tmp_path, 571, meeting)
    assert not merge_result_form(tmp_path, 571, meeting)
    assert not save_helper_form(tmp_path, 571, helper)
    horse = ResultStore(tmp_path).load(571)["races"]["1"]["horses"]["1"]
    assert (horse["draw"], horse["jockey"], horse["weight"], horse["rating"]) == ("7", "丁", "135", "40")
    assert horse["last_run_date"] == "29/11/26"
