"""Stable /api/v1 JSON contract + optional API-key auth for J18."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection

from cashflow.api import check_api_key, wrap_leaderboard
from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore
from cashflow.web import AppState, make_handler
from http.server import ThreadingHTTPServer


def _seed(store: JsonlSnapshotStore) -> None:
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:17:17+08:00",
            date_id=571,
            scene_num=5,
            win={"1": 9.9, "2": 6.4, "7": 2.9},
            pla={"1": 2.5, "2": 2.0, "7": 1.4},
            pool={"WIN": 3997295, "PLA": 1_200_000},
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
            pla={"1": 2.4, "2": 2.0, "7": 1.4},
            pool={"WIN": 4030505, "PLA": 1_230_000},
            lifecycle="LATE",
            scene_status=1,
        )
    )


def _serve(state: AppState):
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def test_check_api_key_header_and_query():
    ok, err = check_api_key({}, {}, expected="secret")
    assert ok is False and err
    ok, _ = check_api_key({"X-API-Key": "secret"}, {}, expected="secret")
    assert ok is True
    ok, _ = check_api_key(
        {"Authorization": "Bearer secret"}, {}, expected="secret"
    )
    assert ok is True
    ok, _ = check_api_key({}, {"api_key": ["secret"]}, expected="secret")
    assert ok is True
    ok, _ = check_api_key({"X-API-Key": "nope"}, {}, expected="secret")
    assert ok is False
    # Auth disabled when expected is None
    ok, _ = check_api_key({}, {}, expected=None)
    assert ok is True


def test_wrap_leaderboard_envelope():
    raw = {
        "scene_num": 5,
        "lifecycle": "SEALED",
        "race_state": "sealed",
        "message": "已開賽／已封盤（彩池已靜止）",
        "pool": "WIN+PLA",
        "delta_pool": 100.0,
        "delta_pool_win": 80.0,
        "delta_pool_pla": 20.0,
        "leaderboard": [
            {
                "rank": 1,
                "horse": "1",
                "delta_investment_est": 100.0,
                "delta_win": 80.0,
                "delta_pla": 20.0,
            }
        ],
        "flags": [],
        "window": {"kind": "rolling_60s"},
        "snapshot_count": 4,
    }
    out = wrap_leaderboard(raw, scene=5, window=60)
    assert out["api_version"] == "v1"
    assert out["sealed"] is True
    assert out["sealed_zh"] == "封盤"
    assert out["ranking"]["pla_weight"] == 1.0
    assert out["leaderboard"][0]["delta_win"] == 80.0
    assert out["leaderboard"][0]["delta_pla"] == 20.0


def test_v1_endpoints_without_auth(tmp_path):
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
        api_key=None,
    )
    httpd, port = _serve(state)
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)

        conn.request("GET", "/api/v1/health")
        health = json.loads(conn.getresponse().read())
        assert health["ok"] is True
        assert health["api_version"] == "v1"
        assert health["auth_required"] is False

        conn.request("GET", "/api/v1/meeting")
        meeting = json.loads(conn.getresponse().read())
        assert meeting["api_version"] == "v1"
        assert meeting["date_id"] == 571
        assert meeting["ranking"]["sealed_label_zh"] == "封盤"
        by = {s["scene_num"]: s for s in meeting["scenes"]}
        assert by[5]["lifecycle"] == "LATE"
        assert by[5]["sealed"] is False
        assert by[6]["race_state"] == "unknown"

        conn.request("GET", "/api/v1/scenes")
        scenes = json.loads(conn.getresponse().read())
        assert len(scenes["scenes"]) == 2

        conn.request("GET", "/api/v1/leaderboard?scene=5&window=60")
        board = json.loads(conn.getresponse().read())
        assert board["api_version"] == "v1"
        assert board["pool"] == "WIN+PLA"
        assert isinstance(board["leaderboard"], list)
        assert board["leaderboard"]
        row = board["leaderboard"][0]
        assert "delta_win" in row and "delta_pla" in row
        assert "delta_investment_est" in row
        assert board["sealed"] is False

        conn.request("GET", "/api/v1/curves?scene=5")
        curves = json.loads(conn.getresponse().read())
        assert curves["api_version"] == "v1"
        assert curves["series"]
        assert curves["series"]["points"]
        pt = curves["series"]["points"][-1]
        assert "cum_win" in pt and "cum_pla" in pt

        conn.request("GET", "/api/v1/checkpoints?scene=5")
        cps = json.loads(conn.getresponse().read())
        assert cps["api_version"] == "v1"
        assert cps["board"]
        assert any(f["label"] == "SEALED" for f in cps["board"]["frames"])
        assert cps["sealed_frame"] is not None

        conn.request("GET", "/api/v1/checkpoints?scene=5&label=SEALED")
        sealed_only = json.loads(conn.getresponse().read())
        assert len(sealed_only["board"]["frames"]) == 1
        assert sealed_only["board"]["frames"][0]["label"] == "SEALED"

        conn.request("GET", "/api/v1/anomalies?scene=5")
        anomalies = json.loads(conn.getresponse().read())
        assert anomalies["api_version"] == "v1"
        assert anomalies["rank_basis"] == "sudden_inflow_event_count"
        assert anomalies["cumulative_amount_ranked"] is False
        assert isinstance(anomalies["count_board"], list)
        assert isinstance(anomalies["live_board"], list)
        assert "封盤" in (anomalies.get("count_hint_zh") or "")
        assert isinstance(anomalies.get("events"), list)
        assert "密封" not in (anomalies.get("count_hint_zh") or "")
        assert "密封" not in (anomalies.get("live_hint_zh") or "")

        conn.request("GET", "/api/v1/candles?scene=5")
        res = conn.getresponse()
        candles = json.loads(res.read())
        assert res.status == 200
        assert candles["api_version"] == "v1"
        assert candles["ready"] is False
        assert "封盤" in (candles.get("message_zh") or "")

        conn.request("GET", "/api/v1/index-step?scene=5")
        res = conn.getresponse()
        step = json.loads(res.read())
        assert res.status == 200
        assert step["api_version"] == "v1"

        conn.request("GET", "/api/v1/flow-trend?scene=5")
        res = conn.getresponse()
        trend = json.loads(res.read())
        assert res.status == 200
        assert trend["api_version"] == "v1"
        assert "trend" in trend

        conn.request("GET", "/api/v1/alerts?scene=5")
        res = conn.getresponse()
        alerts = json.loads(res.read())
        assert res.status == 200
        assert alerts["api_version"] == "v1"

        conn.request("GET", "/api/v1/stake-calc?scene=5")
        res = conn.getresponse()
        calc = json.loads(res.read())
        assert res.status == 200
        assert calc["api_version"] == "v1"

        conn.request("GET", "/api/v1/pool-index?scene=5")
        res = conn.getresponse()
        pools = json.loads(res.read())
        assert res.status == 200
        assert pools["api_version"] == "v1"

        conn.request("GET", "/api/v1/fund-frames?scene=5")
        res = conn.getresponse()
        frames = json.loads(res.read())
        assert res.status == 200
        assert frames["api_version"] == "v1"
        assert "ready" in frames

        conn.request("GET", "/api/v1/fund-board?scene=5")
        res = conn.getresponse()
        fund = json.loads(res.read())
        assert res.status == 200
        assert fund["api_version"] == "v1"
        assert isinstance(fund.get("rows"), list)

        conn.request("GET", "/api/v1/fund-horse?scene=5&horse=1")
        res = conn.getresponse()
        horse = json.loads(res.read())
        assert res.status == 200
        assert horse["api_version"] == "v1"

        conn.request("GET", "/api/v1/fund-horse?scene=5")
        res = conn.getresponse()
        res.read()
        assert res.status == 400

        conn.request("GET", "/api/v1/money-list?scene=5")
        res = conn.getresponse()
        money = json.loads(res.read())
        assert res.status == 200
        assert money["api_version"] == "v1"
        assert money["scene_num"] == 5
        assert {row["horse"] for row in money["rows"]} == {"1", "2", "7"}
        assert all({"win", "pla", "total", "qin", "qpl"} <= set(row) for row in money["rows"])
        assert isinstance(money["sealed"], bool)
        assert "has_combos" in money
        assert "封盤" in money["hint_zh"]
        assert "合計全彩池流入" in money["hint_zh"]
        assert all("market_rank" in row for row in money["rows"])
        conn.request("GET", "/api/v1/money-list?scene=x")
        res = conn.getresponse()
        res.read()
        assert res.status == 400

        conn.request("GET", "/api/v1/rank-points?scene=5")
        points = json.loads(conn.getresponse().read())
        assert points["api_version"] == "v1"
        assert points["rank_basis"] == "interval_rank_points"
        assert points["is_reference"] is True
        assert points["replaces_latest_interval_rank"] is False
        assert isinstance(points["leaderboard"], list)
        assert points["points_by_rank"]["1"] == 8
        assert all("late_points" in row for row in points["leaderboard"])
        assert "封盤" in (points.get("hint_zh") or "")
        assert "密封" not in (points.get("hint_zh") or "")

        conn.request("GET", "/api/v1/index-boards?scene=5")
        boards = json.loads(conn.getresponse().read())
        assert boards["api_version"] == "v1"
        assert boards["is_reference"] is True
        assert boards["replaces_latest_interval_rank"] is False
        assert boards["baseline"] == "pool_threshold"
        assert boards["baseline_min_pool"] == 200_000
        assert isinstance(boards["shorten"]["leaderboard"], list)
        assert isinstance(boards["gap_widen"]["leaderboard"], list)
        assert "封盤" in (boards["shorten"].get("hint_zh") or "")
        assert "密封" not in (boards["shorten"].get("hint_zh") or "")
        assert "密封" not in (boards["gap_widen"].get("hint_zh") or "")

        conn.request("GET", "/api/v1/consensus?scene=5")
        consensus = json.loads(conn.getresponse().read())
        assert consensus["api_version"] == "v1"
        assert consensus["title"] == "綜合指數"
        assert consensus["weights"]["interval"] == 30
        assert isinstance(consensus["horses"], list)
        assert len(consensus["horses"]) <= 6
        assert all("market_rank" in row for row in consensus["horses"])
        assert consensus["overlap"]["top"] == 3

        conn.request("GET", "/api/v1/replay?scene=5&index=0")
        replay = json.loads(conn.getresponse().read())
        assert replay["api_version"] == "v1"
        assert "cum" in replay or "cum_win" in replay

        conn.request("GET", "/api/v1/history")
        history = json.loads(conn.getresponse().read())
        assert history["api_version"] == "v1"
        assert 571 in history["date_ids"]

        conn.request("GET", "/api/v1/ops")
        ops = json.loads(conn.getresponse().read())
        assert ops["api_version"] == "v1"
        assert "events" in ops and "gaps" in ops

        # Legacy UI routes still work without a key
        conn.request("GET", "/api/leaderboard?scene=5&window=60")
        legacy = json.loads(conn.getresponse().read())
        assert "leaderboard" in legacy
        assert "api_version" not in legacy
    finally:
        httpd.shutdown()
        state.stop_poller()


def _overview_horses(stats: dict, board: str) -> list[int]:
    rows = [
        row
        for row in ((stats.get("boards") or {}).get(board) or {}).get("rows") or []
        if row.get("live_rank") is not None and 1 <= int(row["live_rank"]) <= 6
        and (board != "odds_shorten" or float(row.get("live_score") or 0) > 0)
    ]
    rows.sort(key=lambda row: int(row["live_rank"]))
    return [int(row["horse"]) for row in rows[:6]]


def test_v1_picks_match_overview_and_follow_scene(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    _seed(store)
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:18:10+08:00",
            date_id=571,
            scene_num=6,
            win={"3": 4.2, "8": 7.1, "9": 11.0},
            pla={"3": 1.6, "8": 2.2, "9": 3.1},
            pool={"WIN": 2100000, "PLA": 800000},
            lifecycle="LATE",
            scene_status=1,
        )
    )
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:18:30+08:00",
            date_id=571,
            scene_num=6,
            win={"3": 3.8, "8": 7.4, "9": 11.0},
            pla={"3": 1.5, "8": 2.3, "9": 3.1},
            pool={"WIN": 2140000, "PLA": 830000},
            lifecycle="LATE",
            scene_status=1,
        )
    )
    # Older day must not win when the address omits date_id.
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-13T14:00:00+08:00",
            date_id=570,
            scene_num=5,
            win={"1": 2.1, "2": 8.0},
            pla={"1": 1.2, "2": 2.4},
            pool={"WIN": 900000, "PLA": 300000},
            lifecycle="SEALED",
            scene_status=5,
        )
    )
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
        api_key=None,
    )
    httpd, port = _serve(state)
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=8)
        boards = (
            "consensus",
            "latest_interval",
            "odds_shorten",
            "pla_catchup",
            "rank_points",
            "burst_count",
        )
        for scene in (5, 6):
            conn.request("GET", f"/api/stats?scene={scene}")
            stats = json.loads(conn.getresponse().read())
            assert stats["date_id"] == 571
            for board in boards:
                conn.request("GET", f"/api/v1/picks?board={board}&scene={scene}")
                res = conn.getresponse()
                payload = json.loads(res.read())
                assert res.status == 200
                assert payload["api_version"] == "v1"
                assert payload["board"] == board
                assert payload["scene"] == scene
                assert payload["date_id"] == 571
                assert payload["horses"] == _overview_horses(stats, board)

        conn.request("GET", "/api/v1/picks?board=latest_interval&scene=5")
        scene5 = json.loads(conn.getresponse().read())
        conn.request("GET", "/api/v1/picks?board=latest_interval&scene=6")
        scene6 = json.loads(conn.getresponse().read())
        assert scene5["horses"]
        assert scene6["horses"]
        assert scene5["horses"] != scene6["horses"]

        conn.request("GET", "/api/v1/picks?board=nope&scene=5")
        bad = conn.getresponse()
        assert bad.status == 400
        bad.read()
    finally:
        httpd.shutdown()
        state.stop_poller()


def _live_overview_horses(rows, *, positive_only=False):
    ranked = []
    for row in rows or []:
        if row.get("horse") is None or row.get("rank") is None:
            continue
        rank = int(row["rank"])
        if rank < 1 or rank > 6:
            continue
        if positive_only and float(row.get("score") or 0) <= 0:
            continue
        ranked.append((rank, row["horse"]))
    ranked.sort(key=lambda item: (item[0], int(item[1]) if str(item[1]).isdigit() else str(item[1])))
    horses = []
    for _, horse in ranked[:6]:
        horses.append(int(horse) if str(horse).isdigit() else horse)
    return horses


def _ui_live_rows(conn, scene, board):
    if board == "consensus":
        conn.request("GET", f"/api/consensus?scene={scene}")
        return json.loads(conn.getresponse().read()).get("horses") or []
    if board == "interval":
        conn.request("GET", f"/api/leaderboard?scene={scene}")
        return json.loads(conn.getresponse().read()).get("leaderboard") or []
    if board == "rank":
        conn.request("GET", f"/api/rank-points?scene={scene}")
        return json.loads(conn.getresponse().read()).get("leaderboard") or []
    if board in {"shorten", "gap"}:
        conn.request("GET", f"/api/index-boards?scene={scene}")
        payload = json.loads(conn.getresponse().read())
        key = "shorten" if board == "shorten" else "gap_widen"
        return ((payload.get(key) or {}).get("leaderboard") or [])
    if board == "cum":
        conn.request("GET", f"/api/checkpoints?scene={scene}")
        checkpoint = json.loads(conn.getresponse().read()).get("board") or {}
        frames = checkpoint.get("frames") or []
        chosen = None
        if checkpoint.get("sealed"):
            chosen = next((frame for frame in frames if frame.get("label") == "SEALED"), None)
        latest = checkpoint.get("latest_label")
        if chosen is None and latest:
            chosen = next((frame for frame in frames if frame.get("label") == latest), None)
        if chosen is None and frames:
            chosen = frames[-1]
        return (chosen or {}).get("cumulative_leaderboard") or []
    conn.request("GET", f"/api/anomalies?scene={scene}")
    payload = json.loads(conn.getresponse().read())
    if board == "burst":
        return [
            row
            for row in (payload.get("count_board") or [])
            if float(row.get("event_count") or 0) > 0
        ]
    rows = []
    for index, row in enumerate(payload.get("live_board") or [], start=1):
        item = dict(row)
        item["rank"] = index
        rows.append(item)
    return rows


def test_v1_live_picks_match_live_overview_and_follow_scene(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    _seed(store)
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:18:10+08:00",
            date_id=571,
            scene_num=6,
            win={"3": 4.2, "8": 7.1, "9": 11.0},
            pla={"3": 1.6, "8": 2.2, "9": 3.1},
            pool={"WIN": 2100000, "PLA": 800000},
            lifecycle="LATE",
            scene_status=1,
        )
    )
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:18:30+08:00",
            date_id=571,
            scene_num=6,
            win={"3": 3.8, "8": 7.4, "9": 11.0},
            pla={"3": 1.5, "8": 2.3, "9": 3.1},
            pool={"WIN": 2140000, "PLA": 830000},
            lifecycle="LATE",
            scene_status=1,
        )
    )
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
        api_key=None,
    )
    httpd, port = _serve(state)
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=8)
        boards = (
            "consensus",
            "interval",
            "rank",
            "shorten",
            "gap",
            "cum",
            "burst",
            "anomaly",
        )
        for scene in (5, 6):
            for board in boards:
                expected = _live_overview_horses(
                    _ui_live_rows(conn, scene, board),
                    positive_only=board in {"shorten", "gap"},
                )
                conn.request("GET", f"/api/v1/live-picks?board={board}&scene={scene}")
                res = conn.getresponse()
                payload = json.loads(res.read())
                assert res.status == 200
                assert payload["api_version"] == "v1"
                assert payload["board"] == board
                assert payload["scene"] == scene
                assert payload["date_id"] == 571
                assert payload["horses"] == expected

        conn.request("GET", "/api/v1/live-picks?board=interval&scene=5")
        scene5 = json.loads(conn.getresponse().read())
        conn.request("GET", "/api/v1/live-picks?board=interval&scene=6")
        scene6 = json.loads(conn.getresponse().read())
        assert scene5["scene"] == 5
        assert scene6["scene"] == 6
        assert scene5["horses"] != scene6["horses"]

        conn.request("GET", "/api/v1/live-picks?board=consensus")
        defaulted = json.loads(conn.getresponse().read())
        assert defaulted["scene"] == 5

        conn.request("GET", "/api/v1/live-picks?board=nope&scene=5")
        bad = conn.getresponse()
        assert bad.status == 400
        bad.read()

        conn.request("GET", "/api/v1/picks?board=latest_interval&scene=5")
        stats = conn.getresponse()
        assert stats.status == 200
        stats.read()
    finally:
        httpd.shutdown()
        state.stop_poller()


def test_v1_requires_api_key_when_configured(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    _seed(store)
    state = AppState(
        store_path=str(store_path),
        scenes=[5],
        default_scene=5,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=100,
        min_delta_p=1000,
        api_key="j18-test-key",
    )
    httpd, port = _serve(state)
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)

        conn.request("GET", "/api/v1/health")
        health = json.loads(conn.getresponse().read())
        assert health["auth_required"] is True

        conn.request("GET", "/api/v1/meeting")
        res = conn.getresponse()
        body = json.loads(res.read())
        assert res.status == 401
        assert "api key" in (body.get("error") or "").lower()

        conn.request(
            "GET",
            "/api/v1/leaderboard?scene=5",
            headers={"X-API-Key": "wrong"},
        )
        res = conn.getresponse()
        assert res.status == 401
        res.read()

        conn.request(
            "GET",
            "/api/v1/leaderboard?scene=5&window=60",
            headers={"X-API-Key": "j18-test-key"},
        )
        res = conn.getresponse()
        board = json.loads(res.read())
        assert res.status == 200
        assert board["api_version"] == "v1"
        assert board["leaderboard"]

        conn.request(
            "GET",
            "/api/v1/scenes?api_key=j18-test-key",
        )
        res = conn.getresponse()
        scenes = json.loads(res.read())
        assert res.status == 200
        assert scenes["scenes"]

        # UI routes remain open even when v1 key is configured
        conn.request("GET", "/")
        assert conn.getresponse().status == 200
        conn.request("GET", "/api/config")
        cfg = json.loads(conn.getresponse().read())
        assert cfg["auth_required"] is True
        assert cfg["default_scene"] == 5
    finally:
        httpd.shutdown()
        state.stop_poller()


def test_j18_docs_cover_anomaly_pull():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "docs" / "j18-moneyflow-api.zh-CN.md").read_text(
        encoding="utf-8"
    )
    assert "/api/v1/anomalies" in text
    assert "/api/v1/rank-points" in text
    assert "/api/v1/money-list" in text
    assert "/api/v1/fund-board" in text
    assert "/api/v1/pool-index" in text
    assert "/api/v1/index-step" in text
    assert "/api/v1/flow-trend" in text
    assert "/api/v1/stake-calc" in text
    assert "/api/v1/alerts" in text
    assert "/api/v1/fund-frames" in text
    assert "/api/v1/fund-horse" in text
    assert "1万＝0.1分" in text
    assert "/api/v1/candles" in text
    assert "资金阴阳烛" in text
    assert "综合资金列表" in text
    assert "赔率缩短" not in text
    assert "/api/v1/index-boards" in text
    assert "/api/v1/consensus" in text
    assert "/api/v1/picks" in text
    assert "排序保持上一轮" in text
    assert "滚动时间窗" in text
    assert "count_board" in text
    assert "live_board" in text
    assert "突发流入指数" in text
    assert "即时流入异常" in text
    assert "累计名次指数" in text
    assert "落飞指数" in text
    assert "位置追赶指数" in text
    assert "综合指数" in text
    assert "100000" in text
    assert "675000" in text
    assert "pool_threshold" in text
    assert "scoring_version" in text
    assert "market_rank" in text
    assert "late_points" in text
    assert "overlap" in text
    assert "delta_combo" in text
    assert "全彩池流入" in text
    assert "market_rank" in text
    assert "`events`" in text
    assert "delta_win + pla_weight" not in text
    assert "封盤" in text
    assert "密封" not in text
    assert "10000、2 分钟" not in text

def test_v1_live_picks_anomaly_follows_amount_order(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    horses = [str(i) for i in range(1, 8)]
    win1 = {horse: 8.0 for horse in horses}
    win2 = {
        "1": 6.4,
        "2": 6.0,
        "3": 5.6,
        "4": 5.2,
        "5": 4.8,
        "6": 4.4,
        "7": 4.0,
    }
    pla1 = {horse: max(1.2, round(odds * 0.45, 2)) for horse, odds in win1.items()}
    pla2 = {horse: max(1.2, round(odds * 0.45, 2)) for horse, odds in win2.items()}
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-20T10:00:00+08:00",
            date_id=572,
            scene_num=5,
            win=win1,
            pla=pla1,
            pool={"WIN": 5_000_000, "PLA": 2_000_000},
            lifecycle="OPEN",
            scene_status=0,
        )
    )
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-20T10:05:00+08:00",
            date_id=572,
            scene_num=5,
            win=win2,
            pla=pla2,
            pool={"WIN": 8_000_000, "PLA": 3_200_000},
            lifecycle="OPEN",
            scene_status=0,
        )
    )
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-20T10:10:00+08:00",
            date_id=572,
            scene_num=5,
            win=win2,
            pla=pla2,
            pool={"WIN": 8_000_000, "PLA": 3_200_000},
            lifecycle="OPEN",
            scene_status=0,
        )
    )
    state = AppState(
        store_path=str(store_path),
        scenes=[5],
        default_scene=5,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=100,
        min_delta_p=1000,
        api_key=None,
    )
    httpd, port = _serve(state)
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=8)
        conn.request("GET", "/api/anomalies?scene=5")
        anomalies = json.loads(conn.getresponse().read())
        live_horses = [row["horse"] for row in anomalies["live_board"]]
        assert live_horses == ["7", "6", "5", "4", "3", "2", "1"]
        assert live_horses[:6] != ["1", "2", "3", "4", "5", "6"]

        conn.request("GET", "/api/v1/live-picks?board=anomaly&scene=5")
        res = conn.getresponse()
        payload = json.loads(res.read())
        assert res.status == 200
        assert payload["horses"] == [7, 6, 5, 4, 3, 2]
        assert payload["horses"] != [1, 2, 3, 4, 5, 6]
    finally:
        httpd.shutdown()
        state.stop_poller()
