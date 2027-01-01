"""Display-only funds table scores."""

from __future__ import annotations

from dataclasses import replace

from conftest import seal_tail
from test_candidates import _series

from cashflow.combo_store import ComboStore, default_combo_dir
from cashflow.fund_board import (
    SCORE_DIVISOR,
    build_fund_board,
    build_fund_horse,
    format_fund_score,
    minute_snapshots,
    money_to_score,
)
from cashflow.scoring_version import SCORING_VERSION
from cashflow.store import JsonlSnapshotStore
from cashflow.web import fund_board_payload, fund_horse_payload


def test_score_caliber_and_rounding():
    assert SCORE_DIVISOR == 100_000.0
    assert money_to_score(10_000) == 0.1
    assert format_fund_score(0.1) == "0.1"
    assert format_fund_score(8.44) == "8.4"
    assert format_fund_score(8.45) == "8.5"
    assert format_fund_score(9.96) == "10"
    assert format_fund_score(12.4) == "12"
    assert format_fund_score(12.5) == "13"
    assert format_fund_score(-3.24) == "-3.2"
    assert format_fund_score(None) == "—"


def test_board_one_row_per_horse_without_combo_split():
    snaps = seal_tail(_series())
    out = build_fund_board(snaps)
    assert out["rows"]
    assert [row["horse"] for row in out["rows"]] == sorted(
        (row["horse"] for row in out["rows"]), key=lambda h: int(h)
    )
    assert not out["has_combos"]
    assert all(row["qin"] is None and row["qpl"] is None for row in out["rows"])
    row = out["rows"][0]
    assert row["win"]["score"] == money_to_score(row["win"]["money"])
    assert row["combined"]["money"] == row["win"]["money"] + row["pla"]["money"]
    assert "DBL" not in out["pools"]
    assert SCORING_VERSION == 4


def test_combo_split_only_when_stored(tmp_path):
    snaps = _series()
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(snaps)
    combos = ComboStore(default_combo_dir(store.path))
    q = {"1_2": 4.0, "1_3": 4.0, "2_3": 4.0}
    for snap in snaps:
        combos.append({
            "fetched_at": snap.fetched_at,
            "date_id": 571,
            "scene_num": 5,
            "pool": {"QIN": 1_000_000 + snap.pool_win, "QPL": 1_000_000 + snap.pool_pla},
            "qin": q,
            "qpl": q,
        })
    out = fund_board_payload(store, scene=5, date_id=571)
    assert out["has_combos"]
    row = next(item for item in out["rows"] if item["horse"] == "1")
    assert row["qin"] is not None and row["qpl"] is not None
    assert row["qin"]["money"] > 0
    detail = fund_horse_payload(store, scene=5, horse="1", date_id=571)
    assert detail["intervals"]
    last = detail["intervals"][-1]
    assert last["qin"]["money"] == row["qin"]["money"]
    assert last["odds_win"] == row["odds_win"]


def test_horse_detail_lists_interval_scores():
    snaps = seal_tail(_series())
    detail = build_fund_horse(snaps, "1")
    assert detail["intervals"]
    assert all("odds_win" in item and "win" in item for item in detail["intervals"])
    assert detail["intervals"][-1]["win"]["score_text"]


def test_fly_and_chase_use_existing_boards():
    snaps = _series()
    # Shorten horse 2 and widen horse 1 place gap versus the first usable frame.
    last = snaps[-1]
    snaps[-1] = replace(
        last,
        win={"1": 3.1, "2": 3.2, "3": 8.0},
        pla={"1": 1.2, "2": 2.5, "3": 4.0},
        pool={"WIN": last.pool_win + 80_000, "PLA": last.pool_pla + 80_000},
    )
    out = build_fund_board(snaps)
    by_horse = {row["horse"]: row for row in out["rows"]}
    assert by_horse["2"]["fly"] is True
    assert by_horse["1"]["chase"] is True


def test_replay_minute_matches_live_cumulative_snapshot():
    snaps = _series()
    minutes = minute_snapshots(snaps)
    assert len(minutes) >= 3
    mid = minutes[len(minutes) // 2]
    live_then = build_fund_board([s for s in snaps if s.fetched_at <= mid["fetched_at"]])
    replay = build_fund_board(snaps, at=mid["fetched_at"])
    assert replay["replay"] is True
    assert replay["pools"] == live_then["pools"]
    assert replay["as_of"] == live_then["as_of"]
    live_rows = {row["horse"]: row for row in live_then["rows"]}
    for row in replay["rows"]:
        live = live_rows[row["horse"]]
        assert row["win"]["money"] == live["win"]["money"]
        assert row["win"]["score"] == live["win"]["score"]
        assert row["pla"]["money"] == live["pla"]["money"]
        assert row["combined"]["score_text"] == live["combined"]["score_text"]
        assert row["odds_win"] == live["odds_win"]
    later = build_fund_board(seal_tail(snaps))
    replay_sealed = build_fund_board(seal_tail(snaps), at=mid["fetched_at"])
    assert later["sealed"] is True
    assert replay_sealed["sealed"] is True
    assert replay_sealed["replay"] is True
    assert later["pools"]["WIN"] != replay["pools"]["WIN"]
    detail = build_fund_horse(snaps, "1", at=mid["fetched_at"])
    assert detail["intervals"]
    assert detail["intervals"][-1]["fetched_at"] == replay["as_of"]
    assert detail["intervals"][-1]["win"]["money"] == live_rows["1"]["win"]["money"]
