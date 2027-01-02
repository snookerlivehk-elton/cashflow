"""Board fixes and market context."""

from __future__ import annotations

from test_checkpoint_stats import _series

from cashflow.anomalies import (
    BURST_THRESHOLDS_ZH,
    LATE_BUCKET_THRESHOLDS,
    scaled_threshold,
)
from cashflow.checkpoint_stats import overview_pick_horses
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, consensus_payload


def _state(tmp_path):
    path = tmp_path / "s.jsonl"
    JsonlSnapshotStore(path).extend(_series(sealed=True))
    return AppState(
        store_path=str(path), scenes=[5], default_scene=5, window=0,
        base_url="https://example.invalid", enable_poller=False, min_interval=0.0,
        fetch_hkjc_results=False,
    )


def test_shorten_picks_are_positive_only():
    rows = [{"horse": "1", "live_rank": 1, "live_score": 0.2},
            {"horse": "2", "live_rank": 2, "live_score": -0.1}]
    assert overview_pick_horses({"id": "odds_shorten", "rows": rows}) == [1]
    assert overview_pick_horses({"id": "latest_interval", "rows": rows}) == [1, 2]


def test_consensus_carries_market_rank(tmp_path):
    payload = consensus_payload(_state(tmp_path), scene=5, date_id=571)
    ranks = {row["horse"]: row["market_rank"] for row in payload["horses"]}
    assert ranks["7"] == 1 and ranks["2"] == 2


def test_results_payload_reads_stored_finish(tmp_path):
    state = _state(tmp_path)
    assert state.results_payload(5, date_id=571)["finish"] == []
    race = {"finish": [{"place": 1, "horse": "7"}]}
    state.results.save(571, {"races": {"5": race}})
    assert state.results_payload(5, date_id=571)["finish"] == [{"horse": "7", "place_zh": "1"}]
    assert state.results_payload(5, date_id=571)["places"] == {"7": 1}
    race["runners"] = [{"horse": "7", "place_zh": "1", "odds_win": 99.0}]
    state.results.save(571, {"races": {"5": race}})
    payload = state.results_payload(5, date_id=571)
    assert payload["complete"] and payload["incomplete"]


def test_page_copy_and_thresholds():
    assert "賽果來源" not in PAGE_HTML and "<th>信心</th>" not in PAGE_HTML
    assert "<th>賠率動向</th>" in PAGE_HTML
    assert "if (b < a) return { zh: '落飛'" in PAGE_HTML
    assert "if (b > a) return { zh: '回飛'" in PAGE_HTML
    assert "封盤（最後一幀）" in PAGE_HTML and "封盤（前1分鐘）" in PAGE_HTML
    assert PAGE_HTML.count(BURST_THRESHOLDS_ZH) == 2
    for amount in (scaled_threshold(300, 300), scaled_threshold(120, 120), scaled_threshold(15, 30),
                   *LATE_BUCKET_THRESHOLDS.values(), scaled_threshold(2, 30)):
        assert f"${amount:,.0f}" in BURST_THRESHOLDS_ZH
