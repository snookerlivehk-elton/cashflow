"""T-5 入圍率 shown on the funds-table index cards."""

from __future__ import annotations

import gzip
import json

from conftest import settle_day
from test_checkpoint_stats import _series
from test_fund_replay_browser import _serve
from test_hypothetical_returns import _official_race

from cashflow import web
from cashflow.checkpoint_store import CheckpointBoardStore
from cashflow.consensus import METHOD_LABELS
from cashflow.hypothetical_returns import evaluate_hypothetical_returns
from cashflow.index_rates import CARD_BOARDS, build_index_rates
from cashflow.result_store import ResultStore
from cashflow.return_store import ReturnStore
from cashflow.store import JsonlSnapshotStore


def _settled(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(_series(sealed=True))
    results = ResultStore(tmp_path / "results")
    results.save(571, {"date_id": 571, "race_date": "2026-12-16", "races": {"5": _official_race(5, "7", 30.0)}})
    returns = ReturnStore(tmp_path / "returns")
    cp_returns = ReturnStore(tmp_path / "returns" / "checkpoints")
    checkpoints = CheckpointBoardStore(tmp_path / "checkpoints")
    settle_day(store, results, returns, 571, checkpoint_returns=cp_returns, checkpoints=checkpoints)
    return store, results, returns, cp_returns, checkpoints


def test_index_rates_match_stats_page_t5(tmp_path):
    store, results, returns, cp_returns, checkpoints = _settled(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    got = build_index_rates(results, cp_returns)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    stats = evaluate_hypothetical_returns(
        store, results, returns, fetch=False, checkpoint="T-5",
        checkpoint_returns=cp_returns, checkpoints=checkpoints,
    )["place_rates"]
    rows = {row["board"]: row["metrics"] for row in stats["rows"]}
    assert got["checkpoint"] == "T-5" and got["n_races"] == 1 and got["boards"]
    assert [m["id"] for m in got["metrics"]] == [m["id"] for m in stats["metrics"]]
    assert set(CARD_BOARDS.values()) == set(rows)
    assert set(CARD_BOARDS) == ({"consensus"} | set(METHOD_LABELS)) - {"cumulative"}
    for key, board in CARD_BOARDS.items():
        for mid, old in rows[board].items():
            new = got["boards"].get(key, {}).get(mid, {"hits": 0, "sample": 0, "rate": None})
            assert (new["hits"], new["sample"], new["rate"]) == (old["hit_count"], old["hit_sample"], old["hit_rate"])


def test_index_rates_include_old_versions_and_skip_unsettled(tmp_path):
    _, results, _, cp_returns, _ = _settled(tmp_path)
    doc = cp_returns.load(571)
    races = doc["checkpoints"]["T-5"]["races"]
    races["5"]["scoring_version"] = 4
    races["6"] = {"scene_num": 6, "status": "unsettled"}
    cp_returns.save(571, doc)
    got = build_index_rates(results, cp_returns)
    assert got["n_races"] == 1
    assert got["scoring_versions"] == [{"version": 4, "n_races": 1}]


def test_index_rates_empty(tmp_path):
    got = build_index_rates(ResultStore(tmp_path / "r"), ReturnStore(tmp_path / "c"))
    assert got["n_races"] == 0 and got["boards"] == {}


def test_index_rates_cached_until_data_changes(tmp_path, monkeypatch):
    httpd, state, store, _ = _serve(tmp_path)
    calls = []
    monkeypatch.setattr(web, "build_index_rates", lambda *a: calls.append(1) or {"n": len(calls)})
    try:
        assert json.loads(gzip.decompress(state.index_rates_body())) == {"n": 1}
        store.extend(store.load_scene(6, date_id=571)[-1:])
        assert json.loads(gzip.decompress(state.index_rates_body())) == {"n": 1}
        state.checkpoint_returns.save(571, {"checkpoints": {}})
        assert json.loads(gzip.decompress(state.index_rates_body())) == {"n": 2}
    finally:
        httpd.shutdown()
        state.stop_poller()
