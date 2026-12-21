"""Ranking tables list every horse with usable odds, not a top-12 slice."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from cashflow.anomalies import build_anomaly_boards
from cashflow.checkpoints import build_checkpoint_board, frame_by_label
from cashflow.leaderboard import build_leaderboard_from_delta, build_rolling_leaderboard
from cashflow.attribution import attribute_pla_delta, attribute_win_delta
from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore
from cashflow.web import AppState, leaderboard_payload, make_handler

HKT = timezone(timedelta(hours=8))
POST = datetime(2026, 12, 16, 20, 30, 0, tzinfo=HKT)
FIELD = [str(n) for n in range(1, 15)]


def _win_map(*, shortened: str | None = None, drifted: str | None = None) -> dict[str, float]:
    odds = {h: 4.0 + int(h) for h in FIELD}
    if shortened:
        odds[shortened] = round(odds[shortened] * 0.82, 2)
    if drifted:
        odds[drifted] = round(odds[drifted] * 1.18, 2)
    return odds


def _pla_map(win: dict[str, float]) -> dict[str, float]:
    return {h: max(1.1, round(o * 0.35, 2)) for h, o in win.items()}


def _snap(
    fetched_at: str,
    *,
    win: dict[str, float],
    pool_win: float,
    pool_pla: float,
    lifecycle: str = "LATE",
    scene_status: int = 1,
    scene_num: int = 5,
) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=fetched_at,
        date_id=571,
        scene_num=scene_num,
        win=win,
        pla=_pla_map(win),
        pool={"WIN": pool_win, "PLA": pool_pla},
        lifecycle=lifecycle,
        scene_status=scene_status,
    )


def _pair_snaps() -> list[OddsSnapshot]:
    t1_win = _win_map()
    t2_win = _win_map(shortened="1", drifted="14")
    return [
        _snap(
            "2026-12-16T20:17:17+08:00",
            win=t1_win,
            pool_win=4_000_000,
            pool_pla=1_200_000,
        ),
        _snap(
            "2026-12-16T20:17:37+08:00",
            win=t2_win,
            pool_win=4_080_000,
            pool_pla=1_240_000,
        ),
    ]


def _assert_full_field(rows, *, field=FIELD) -> None:
    horses = [str(r.horse if hasattr(r, "horse") else r["horse"]) for r in rows]
    assert horses, rows
    assert set(horses) == set(field)
    assert len(horses) == len(field)


def _assert_amount_sort(rows) -> None:
    amounts = []
    seen_missing = False
    for row in rows:
        amount = (
            row.delta_investment_est
            if hasattr(row, "delta_investment_est")
            else row["delta_investment_est"]
        )
        if amount is None:
            seen_missing = True
            continue
        assert not seen_missing
        amounts.append(amount)
    assert amounts == sorted(amounts, reverse=True)


def test_rolling_leaderboard_lists_fourteen_horse_field():
    board = build_rolling_leaderboard(
        _pair_snaps(), window_seconds=60, min_abs_delta_i=500, min_delta_p=1.0
    )
    assert board is not None
    _assert_full_field(board.leaderboard)
    _assert_amount_sort(board.leaderboard)
    amounts = [e.delta_investment_est for e in board.leaderboard]
    assert any(a is not None and a <= 0 for a in amounts)


def test_adjacent_leaderboard_puts_missing_amount_last():
    snaps = _pair_snaps()
    t2_win = dict(snaps[1].win)
    t2_win["15"] = 28.0
    t2 = _snap(
        snaps[1].fetched_at,
        win=t2_win,
        pool_win=snaps[1].pool_win,
        pool_pla=snaps[1].pool_pla,
    )
    win_d = attribute_win_delta(snaps[0], t2)
    pla_d = attribute_pla_delta(snaps[0], t2)
    assert win_d is not None
    board = build_leaderboard_from_delta(
        win_d,
        pla_delta=pla_d,
        field_horses=FIELD + ["15"],
        min_abs_delta_i=500,
        min_delta_p=1.0,
    )
    _assert_full_field(board.leaderboard, field=FIELD + ["15"])
    last = board.leaderboard[-1]
    assert last.horse == "15"
    assert last.delta_investment_est is None
    _assert_amount_sort(board.leaderboard)


def _checkpoint_snaps() -> list[OddsSnapshot]:
    snaps: list[OddsSnapshot] = []
    pool = 2_500_000.0
    pool_pla = 900_000.0
    minutes = [35 - i * 1.5 for i in range(0, 24)]
    step = 0
    for m in minutes:
        step += 1
        win = _win_map(shortened="1" if step > 4 else None, drifted="14")
        life = "NEAR" if m <= 5 else ("LATE" if m <= 30 else "OPEN")
        status = 2 if m <= 5 else (1 if m <= 30 else 0)
        if m <= 1.5:
            life = "AT_POST"
            status = 5
        pool += 18_000
        pool_pla += 6_000
        snaps.append(
            _snap(
                (POST - timedelta(minutes=m)).isoformat(),
                win=win,
                pool_win=pool,
                pool_pla=pool_pla,
                lifecycle=life,
                scene_status=status,
            )
        )
    for i, m in enumerate((0.2, 0.1, 0.0)):
        snaps.append(
            _snap(
                (POST - timedelta(minutes=m)).isoformat(),
                win=_win_map(shortened="1", drifted="14"),
                pool_win=pool,
                pool_pla=pool_pla,
                lifecycle="AT_POST" if i < 2 else "SEALED",
                scene_status=5,
            )
        )
    return snaps


def test_checkpoint_board_lists_full_field():
    board = build_checkpoint_board(_checkpoint_snaps(), late_window_sec=40 * 60)
    assert board is not None
    sealed = frame_by_label(board, "SEALED")
    assert sealed is not None
    _assert_full_field(sealed.leaderboard)
    _assert_amount_sort(sealed.leaderboard)
    t5 = frame_by_label(board, "T-5")
    assert t5 is not None
    _assert_full_field(t5.leaderboard)


def test_count_board_behavior_unchanged():
    """突發流入次數 still ranks by event count; this change does not rewrite it."""
    snaps = _pair_snaps()
    boards = build_anomaly_boards(snaps)
    assert boards["rank_basis"] == "sudden_inflow_event_count"
    assert boards["cumulative_amount_ranked"] is False
    assert isinstance(boards["count_board"], list)


def _serve(state: AppState):
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def test_ui_and_v1_return_full_field(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    for snap in _checkpoint_snaps():
        store.append(snap)
    payload = leaderboard_payload(store, scene=5, window=60, min_delta_i=100)
    _assert_full_field(payload["leaderboard"])
    _assert_amount_sort(payload["leaderboard"])

    state = AppState(
        store_path=str(store_path),
        scenes=[5],
        default_scene=5,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=100,
        min_delta_p=100,
    )
    httpd, port = _serve(state)
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        html = conn.getresponse().read().decode()
        assert "每一匹有可用賠率" in html
        assert "前 12" not in html
        assert "top 12" not in html.lower()
        assert "封盤" in html
        assert "密封" not in html
        assert "排名表仍列出全場" in html
        assert "預設只畫此圖旁邊排名的前 6 匹" in html

        conn.request("GET", "/api/leaderboard?scene=5&window=60")
        ui_board = json.loads(conn.getresponse().read())
        _assert_full_field(ui_board["leaderboard"])

        conn.request("GET", "/api/checkpoints?scene=5")
        ui_cp = json.loads(conn.getresponse().read())
        sealed = next(f for f in ui_cp["board"]["frames"] if f["label"] == "SEALED")
        _assert_full_field(sealed["leaderboard"])
        if sealed.get("cumulative_leaderboard"):
            _assert_full_field(sealed["cumulative_leaderboard"])

        conn.request("GET", "/api/v1/leaderboard?scene=5&window=60")
        v1_board = json.loads(conn.getresponse().read())
        _assert_full_field(v1_board["leaderboard"])
        _assert_amount_sort(v1_board["leaderboard"])

        conn.request("GET", "/api/v1/checkpoints?scene=5")
        v1_cp = json.loads(conn.getresponse().read())
        v1_sealed = next(f for f in v1_cp["board"]["frames"] if f["label"] == "SEALED")
        _assert_full_field(v1_sealed["leaderboard"])
        _assert_amount_sort(v1_sealed["leaderboard"])
        if v1_sealed.get("cumulative_leaderboard"):
            _assert_full_field(v1_sealed["cumulative_leaderboard"])
    finally:
        httpd.shutdown()
        state.stop_poller()
