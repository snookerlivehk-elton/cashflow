from __future__ import annotations

import json
import threading
from http.client import HTTPConnection

from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore
from cashflow.web import AppState, leaderboard_payload, make_handler
from http.server import ThreadingHTTPServer


def test_root_main_entrypoint_importable():
    """Railway Railpack detects root main.py as start command."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("cashflow_main_entry", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(mod.main)


def _seed(store: JsonlSnapshotStore) -> None:
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:17:17+08:00",
            date_id=571,
            scene_num=5,
            win={"1": 9.9, "2": 6.4, "7": 2.9},
            pla={},
            pool={"WIN": 3997295},
            lifecycle="LATE",
            scene_status=1,
        )
    )
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:17:37+08:00",
            date_id=571,
            scene_num=5,
            win={"1": 9.8, "2": 6.4, "7": 2.9},
            pla={},
            pool={"WIN": 4030505},
            lifecycle="LATE",
            scene_status=1,
        )
    )


def test_leaderboard_payload_from_store(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed(store)
    payload = leaderboard_payload(store, scene=5, window=60, min_delta_i=100)
    assert payload["scene_num"] == 5
    assert payload["snapshot_count"] == 2
    assert payload["leaderboard"]
    assert payload["leaderboard"][0]["horse"] in {"1", "2", "7"}
    assert payload["lifecycle"] == "LATE"
    assert payload["delta_pool"] > 0


def test_render_contract_leaderboard_is_array(tmp_path):
    """UI must treat payload.leaderboard as a list, not as the whole board object."""
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed(store)
    payload = leaderboard_payload(store, scene=5, window=60, min_delta_i=100)
    assert isinstance(payload["leaderboard"], list)
    assert "lifecycle" in payload and not isinstance(payload.get("lifecycle"), list)
    # Simulate the old buggy client path — would hide meta/rows
    wrong = payload["leaderboard"] or payload
    assert isinstance(wrong, list)
    assert not getattr(wrong, "get", lambda *_: None)("lifecycle")


def test_http_endpoints(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    _seed(store)
    state = AppState(
        store_path=str(store_path),
        scenes=[5, 6],
        default_scene=5,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=100,
        min_delta_p=1000,
        default_refresh_mode="auto",
    )
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/health")
        assert json.loads(conn.getresponse().read())["ok"] is True

        conn.request("GET", "/")
        html = conn.getresponse().read().decode()
        assert "臨場大額流入" in html
        assert "refreshMode" in html
        assert "setInterval" in html

        conn.request("GET", "/api/config")
        cfg = json.loads(conn.getresponse().read())
        assert cfg["default_scene"] == 5
        assert 5 in cfg["scenes"]
        assert cfg["default_refresh_mode"] == "auto"
        assert "auto" in cfg["refresh_presets"]

        conn.request("GET", "/api/leaderboard?scene=5&window=60")
        board = json.loads(conn.getresponse().read())
        assert board["snapshot_count"] == 2
        assert isinstance(board["leaderboard"], list)
        assert "disclaimer" in board
        assert board["suggested_refresh_sec"] == 8  # LATE
        assert board["allow_live_refresh"] is True
    finally:
        httpd.shutdown()
        state.stop_poller()
