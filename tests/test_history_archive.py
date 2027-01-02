"""History can read compressed snapshots after the 15-day working window."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from test_candles import _dense_series, _previous_series

from cashflow.candle_store import CandleStore, persist_sealed_candles
from cashflow.checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from cashflow.retention import apply_retention, archive_path
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, make_handler


def _server(state):
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


def _get(httpd, path):
    conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=12)
    conn.request("GET", path)
    response = conn.getresponse()
    payload = json.loads(response.read())
    conn.close()
    return response.status, payload


def _archived_state(tmp_path, *, keep_candle_file: bool = False, keep_checkpoint: bool = False):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.extend(_previous_series())
    store.extend(_dense_series(date_id=575, scene=2))
    store.extend(_dense_series(date_id=576, scene=2))
    candles = CandleStore(tmp_path / "candles")
    persist_sealed_candles(store, candles)
    ensure_checkpoints_for_scene(
        store, CheckpointBoardStore(tmp_path / "checkpoints"), 2, date_id=575
    )
    state = AppState(
        store_path=str(tmp_path / "snapshots.jsonl"),
        scenes=[1, 2],
        default_scene=2,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        fetch_hkjc_results=False,
        candle_dir=str(tmp_path / "candles"),
        retention_race_days=1,
    )
    assert not state.store.has_date(575)
    assert archive_path(state.store.path, 575).is_file()
    if not keep_candle_file:
        candle_path = tmp_path / "candles" / "575_scene2.json"
        if candle_path.exists():
            candle_path.unlink()
    if not keep_checkpoint:
        checkpoint_path = tmp_path / "checkpoints" / "575_scene2.json"
        if checkpoint_path.exists():
            checkpoint_path.unlink()
    return state


def test_history_lists_archived_day_without_changing_working_window(tmp_path):
    state = _archived_state(tmp_path, keep_candle_file=True, keep_checkpoint=True)
    try:
        payload = state.history_payload()
        assert payload["date_ids"] == [576]
        assert payload["keep_race_days"] == 1
        assert payload["archived_date_ids"] == [575]
        day = payload["archived_days"][0]
        assert day["archived"] is True
        assert 2 in [scene["scene_num"] for scene in day["scenes"]]
        assert archive_path(state.store.path, 575).is_file()
    finally:
        state.stop_poller()


def test_archived_day_rebuilds_candles_and_checkpoints(tmp_path):
    state = _archived_state(tmp_path)
    httpd = _server(state)
    try:
        status, candles = _get(httpd, "/api/candles?scene=2&date_id=575")
        assert status == 200
        assert candles["ready"] is True
        assert candles["source"] == "archive"
        assert candles["pools"]["WIN"]["horses"]
        status, checkpoints = _get(httpd, "/api/checkpoints?scene=2&date_id=575")
        assert status == 200
        assert checkpoints["board"]["frames"]
        labels = [frame["label"] for frame in checkpoints["board"]["frames"]]
        assert "SEALED" in labels
        assert archive_path(state.store.path, 575).is_file()
        assert state.store.load_scene(2, date_id=575) == []
    finally:
        httpd.shutdown()
        httpd.server_close()
        state.stop_poller()


def test_missing_archive_is_reported_and_not_invented(tmp_path):
    state = _archived_state(tmp_path)
    archive_path(state.store.path, 575).unlink()
    httpd = _server(state)
    try:
        _status, candles = _get(httpd, "/api/candles?scene=2&date_id=575")
        assert candles["ready"] is False
        assert "沒有已壓縮快照" in candles["message_zh"]
        _status, checkpoints = _get(httpd, "/api/checkpoints?scene=2&date_id=575")
        assert checkpoints["board"] is None
        assert "沒有已壓縮快照" in checkpoints["message_zh"]
    finally:
        httpd.shutdown()
        httpd.server_close()
        state.stop_poller()


def test_in_window_candle_request_still_reads_stored_file(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.extend(_previous_series())
    store.extend(_dense_series(date_id=575, scene=2))
    candles = CandleStore(tmp_path / "candles")
    persist_sealed_candles(store, candles)
    path = tmp_path / "candles" / "575_scene2.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["hint_zh"] = "MARKER-STORED-FILE"
    path.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
    state = AppState(
        store_path=str(tmp_path / "snapshots.jsonl"),
        scenes=[1, 2],
        default_scene=2,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        fetch_hkjc_results=False,
        candle_dir=str(tmp_path / "candles"),
    )
    httpd = _server(state)
    try:
        _status, payload = _get(httpd, "/api/candles?scene=2&date_id=575")
        assert payload["ready"] is True
        assert payload["hint_zh"] == "MARKER-STORED-FILE"
    finally:
        httpd.shutdown()
        httpd.server_close()
        state.stop_poller()


def test_history_page_mentions_archived_days():
    assert "archived_days" in PAGE_HTML
    assert "已壓縮" in PAGE_HTML
    assert "沒有壓縮快照時會寫明" in PAGE_HTML
    assert "checkpointButtonHtml(f, board, history)" in PAGE_HTML
    assert "封盤前 " in PAGE_HTML


def test_archived_day_serves_funds_and_interval_read_only(tmp_path):
    from cashflow import fund_frames as ff
    from cashflow.web import fund_board_payload

    state = _archived_state(tmp_path, keep_candle_file=True, keep_checkpoint=True)
    state.fund_frames = ff.FundFrames(state.store)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    httpd = _server(state)
    try:
        q = "?scene=2&date_id=575"
        board = _get(httpd, "/api/fund-board" + q)[1]
        assert board["rows"] and board["date_id"] == 575
        at = "&at=" + board["timeline"]["frames"][1].replace("+", "%2B")
        assert _get(httpd, "/api/fund-board" + q + at)[1]["replay"]
        assert _get(httpd, "/api/money-list" + q)[0] == 200
        assert _get(httpd, "/api/flow-trend" + q)[1]["trend"]
        assert _get(httpd, "/api/alerts" + q)[1]["as_of"]
        assert _get(httpd, "/api/index-step" + q)[1]["bars"]
        assert _get(httpd, "/api/index-step" + q + at)[1]["intervals"]
        assert _get(httpd, "/api/leaderboard" + q)[1]["snapshot_count"] > 1
        assert _get(httpd, "/api/rank-points" + q)[1]["snapshot_count"] > 1
        assert _get(httpd, "/api/pool-index" + q)[1]["as_of"]
        assert _get(httpd, "/api/anomalies" + q)[0] == 200
        assert _get(httpd, "/api/fund-horse" + q + "&horse=" + str(board["rows"][0]["horse"]))[1]["intervals"]
        assert _get(httpd, "/api/index-frames" + q)[1] == {"ready": False, "pending": False}
        assert not fund_board_payload(state.store, scene=2, date_id=575)["rows"]
    finally:
        httpd.shutdown()
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
