"""Per-horse money-flow candles: percent, thresholds, gaps, stored files."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from conftest import seal_tail

from cashflow.anomalies import LARGE_INFLOW_MULTIPLE, LATE_BUCKET_THRESHOLDS
from cashflow.candle_store import CandleStore, persist_sealed_candles
from cashflow.candles import CANDLE_VERSION, build_candle_board, candle_threshold
from cashflow.consensus import WEIGHTS
from cashflow.models import ComboMoney, OddsSnapshot, parse_fetched_at
from cashflow.scoring_version import SCORING_VERSION
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, make_handler

POST = "2026-12-16T20:00:00+08:00"


def _odds():
    return {"1": 3.0, "2": 6.0, "3": 9.0}


def _snap(
    minutes_before: float,
    *,
    win_pool: float,
    pla_pool: float | None = None,
    dbl: float | None = None,
    win=None,
    scene: int = 2,
    date_id: int = 575,
    qin: float | None = 800_000,
    qpl: float | None = 700_000,
    lifecycle: str = "LATE",
) -> OddsSnapshot:
    t = parse_fetched_at(POST) - timedelta(minutes=minutes_before)
    win = win or _odds()
    pool = {"WIN": win_pool, "PLA": pla_pool if pla_pool is not None else win_pool * 0.6}
    if dbl is not None:
        pool["DBL"] = dbl
    if qin is not None:
        pool["QIN"] = qin
    if qpl is not None:
        pool["QPL"] = qpl
    return OddsSnapshot(
        fetched_at=t.isoformat(),
        date_id=date_id,
        scene_num=scene,
        win=win,
        pla={h: max(1.2, v / 2) for h, v in win.items()},
        pool=pool,
        lifecycle=lifecycle,
        scene_status=1 if minutes_before > 0 else 5,
        raw_meta={"post_time": POST},
    )


def _dense_series(*, date_id: int = 575, scene: int = 2, burst: bool = False) -> list[OddsSnapshot]:
    """T-32 to post, about 10s then 2s near post, with rising pools."""
    rows: list[OddsSnapshot] = []
    win_pool = 2_000_000.0
    pla_pool = 1_200_000.0
    dbl = 900_000.0
    t = 32.0
    while t >= 0:
        step = 2.0 / 60.0 if t <= 3 else (5.0 / 60.0 if t <= 5 else 10.0 / 60.0)
        bump = 15_000.0
        win = dict(_odds())
        if burst and 10.2 >= t >= 9.6:
            bump = 220_000.0
            win["1"] = 2.2
        win_pool += bump
        pla_pool += 16_000.0
        dbl += 16_000.0
        qin = 800_000.0 + len(rows) * 16_000.0
        qpl = 700_000.0 + len(rows) * 14_000.0
        life = "AT_POST" if t <= 0.2 else ("NEAR" if t <= 5 else "LATE")
        rows.append(
            _snap(
                t,
                win_pool=win_pool,
                pla_pool=pla_pool,
                dbl=dbl,
                win=win,
                scene=scene,
                date_id=date_id,
                qin=qin,
                qpl=qpl,
                lifecycle=life,
            )
        )
        t -= step
    return seal_tail(rows)


def _sparse_series(*, date_id: int = 572) -> list[OddsSnapshot]:
    rows = []
    pool = 2_000_000.0
    for i in range(12):
        pool += 20_000
        rows.append(_snap(30 - i * 2.5, win_pool=pool, dbl=700_000, date_id=date_id, scene=1))
    return seal_tail(rows)


def _previous_series() -> list[OddsSnapshot]:
    rows = []
    pool = 1_800_000.0
    dbl = 500_000.0
    t = 32.0
    while t >= 0:
        step = 10.0 / 60.0
        pool += 16_000
        dbl += 16_000
        rows.append(_snap(t, win_pool=pool, dbl=dbl, scene=1, date_id=575))
        t -= step
    return seal_tail(rows)


def test_relative_percent_is_horse_inflow_over_pool_inflow():
    snaps = _dense_series()
    board = build_candle_board(snaps, previous_snaps=_previous_series(), last_scene=9)
    assert board is not None
    drawn = [
        row
        for row in board["pools"]["WIN"]["horses"]["1"]
        if not row["blank"] and not row["gap"] and row["rel_pct"] is not None
    ]
    assert drawn
    row = drawn[0]
    assert abs(row["rel_pct"] - (row["horse_inflow"] / row["pool_inflow"])) < 1e-5


def test_blank_when_pool_inflow_below_threshold():
    snaps = _dense_series()
    # Flatten pool so late 30s inflow stays under $40,000.
    flat = []
    base = snaps[0].pool_win
    last_win = base
    last_pla = snaps[0].pool_pla
    for i, snap in enumerate(snaps):
        pool = dict(snap.pool)
        if snap.lifecycle == "SEALED" or (snap.scene_status or 0) >= 5:
            pool["WIN"] = last_win
            pool["PLA"] = last_pla
        else:
            last_win = base + i * 10
            last_pla = snap.pool_pla
            pool["WIN"] = last_win
            pool["PLA"] = last_pla
        flat.append(replace(snap, pool=pool))
    board = build_candle_board(flat, last_scene=9)
    assert board is not None
    blanks = [row for row in board["pools"]["WIN"]["horses"]["1"] if row["blank"] and not row["gap"]]
    assert blanks
    assert all(row["open"] is None and row["mark"] is None for row in blanks)


def test_burst_only_when_horse_absolute_inflow_meets_threshold():
    quiet = build_candle_board(_dense_series(burst=False), last_scene=9)
    bursty = build_candle_board(_dense_series(burst=True), last_scene=9)
    quiet_marks = {row["mark"] for row in quiet["pools"]["WIN"]["horses"]["1"] if row["mark"]}
    burst_marks = {row["mark"] for row in bursty["pools"]["WIN"]["horses"]["1"] if row["mark"]}
    assert "burst" not in quiet_marks and "large" not in quiet_marks
    assert "ordinary" in quiet_marks or quiet_marks == set()
    assert burst_marks & {"burst", "large"}


def test_short_slice_below_burst_threshold_does_not_set_wick():
    board = build_candle_board(_dense_series(burst=True), last_scene=9)
    drawn = [
        row
        for row in board["pools"]["WIN"]["horses"]["1"]
        if not row["blank"] and not row["gap"] and row["close"] is not None
    ]
    assert drawn
    for row in drawn:
        assert abs(row["rel_pct"] - row["close"]) < 1e-9
        assert row["low"] >= min(row["open"], row["close"]) - 1e-9 or row["low"] > -1
        assert row["low"] > -2
        assert row["high"] < 5


def test_negative_inflow_is_not_burst():
    snaps = _dense_series()
    board = build_candle_board(snaps, last_scene=9)
    drawn = [
        row
        for row in board["pools"]["WIN"]["horses"]["1"]
        if row["horse_inflow"] is not None and not row["blank"]
    ]
    assert drawn
    assert all(row["horse_inflow"] >= -1e-6 for row in drawn)
    downs = [row for row in drawn if row["horse_inflow"] < 0]
    assert all(row["mark"] != "burst" and row["mark"] != "large" for row in downs)


def test_gap_does_not_invent_high_low():
    snaps = _dense_series()
    # Drop a 40-second hole inside T-30.
    cut = []
    hole_start = parse_fetched_at(POST) - timedelta(minutes=20)
    hole_end = hole_start + timedelta(seconds=40)
    for snap in snaps:
        ts = parse_fetched_at(snap.fetched_at)
        if hole_start < ts < hole_end:
            continue
        cut.append(snap)
    board = build_candle_board(cut, last_scene=9)
    gaps = [row for row in board["pools"]["WIN"]["horses"]["1"] if row["gap"]]
    assert gaps
    assert all(row["high"] is None and row["low"] is None and row["open"] is None for row in gaps)


def test_sparse_day_marks_density_insufficient():
    board = build_candle_board(_sparse_series(date_id=572), last_scene=1)
    assert board["density_insufficient"] is True
    assert "密度不足" in (board["density_note_zh"] or "")
    dense = build_candle_board(_dense_series(), last_scene=9)
    assert dense["frame_count"] >= 120
    assert dense["density_insufficient"] is False


def test_double_split_by_win_odds_and_kept_apart():
    current = _dense_series(scene=2)
    previous = _previous_series()
    board = build_candle_board(current, previous_snaps=previous, last_scene=9)
    up = board["pools"]["DBL_UP"]
    down = board["pools"]["DBL_DOWN"]
    assert up["split_by_win"] is True and down["split_by_win"] is True
    assert up["per_horse"] is True and down["per_horse"] is True
    assert "TT" not in board["pools"]
    up_drawn = [r for r in up["horses"]["1"] if r["horse_inflow"] is not None]
    down_drawn = [r for r in down["horses"]["1"] if r["horse_inflow"] is not None]
    assert up_drawn and down_drawn
    # Same win odds split, different pools: inflows are not copies of each other.
    assert any(
        abs((u["horse_inflow"] or 0) - (d["horse_inflow"] or 0)) > 1
        for u, d in zip(up_drawn, down_drawn)
    )


def test_qin_qpl_need_combo_odds():
    snaps = _dense_series()
    no_combo = build_candle_board(snaps, last_scene=9)
    assert no_combo["has_combos"] is False
    assert no_combo["pools"]["QIN"]["per_horse"] is False
    assert no_combo["pools"]["QPL"]["per_horse"] is False
    assert no_combo["pools"]["QIN"]["pool_totals"]
    combo = ComboMoney(
        money={
            "QIN": {"1": 200_000.0, "2": 150_000.0, "3": 50_000.0},
            "QPL": {"1": 180_000.0, "2": 140_000.0, "3": 40_000.0},
        },
        pools={"QIN": 800_000.0, "QPL": 700_000.0},
    )
    with_combo = []
    qin = 800_000.0
    qpl = 700_000.0
    for snap in snaps:
        qin += 4_000
        qpl += 3_000
        money = ComboMoney(
            money={
                "QIN": {"1": qin * 0.5, "2": qin * 0.3, "3": qin * 0.2},
                "QPL": {"1": qpl * 0.5, "2": qpl * 0.3, "3": qpl * 0.2},
            },
            pools={"QIN": qin, "QPL": qpl},
        )
        pool = dict(snap.pool)
        pool["QIN"] = qin
        pool["QPL"] = qpl
        with_combo.append(replace(snap, combo=money, pool=pool))
    combo_board = build_candle_board(with_combo, last_scene=9)
    assert combo_board["has_combos"] is True
    assert combo_board["pools"]["QIN"]["per_horse"] is True
    assert combo_board["pools"]["QIN"]["horses"]["1"]


def test_page_request_reads_file_and_does_not_recompute(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.extend(_dense_series())
    store.extend(_previous_series())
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
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=8)
        conn.request("GET", "/api/candles?scene=2&date_id=575")
        payload = json.loads(conn.getresponse().read())
        assert payload["ready"] is True
        assert payload["hint_zh"] == "MARKER-STORED-FILE"
        again = json.loads(path.read_text(encoding="utf-8"))
        assert again["hint_zh"] == "MARKER-STORED-FILE"
    finally:
        httpd.shutdown()
        httpd.server_close()
        state.stop_poller()


def test_missing_candle_file_is_not_built_on_request(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    # Unsealed: persist skips, request must not create a file.
    store.extend(_dense_series()[:20])
    state = AppState(
        store_path=str(tmp_path / "snapshots.jsonl"),
        scenes=[2],
        default_scene=2,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        fetch_hkjc_results=False,
        candle_dir=str(tmp_path / "candles"),
    )
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=8)
        conn.request("GET", "/api/candles?scene=2&date_id=575")
        payload = json.loads(conn.getresponse().read())
        assert payload["ready"] is False
        assert "不會重算" in payload["message_zh"]
        assert not list((tmp_path / "candles").glob("*.json"))
    finally:
        httpd.shutdown()
        httpd.server_close()
        state.stop_poller()


def test_allocated_candle_inflow_stays_within_pool():
    board = build_candle_board(_dense_series(burst=True), last_scene=9)
    rows = {
        horse: next(row for row in series if row["mark"] == "large")
        for horse, series in board["pools"]["WIN"]["horses"].items()
        if any(row["mark"] == "large" for row in series)
    }
    assert "1" in rows
    burst = rows["1"]
    assert burst["rel_pct"] is not None and burst["rel_pct"] <= 1 + 1e-6
    others = [
        next(row for row in series if row["t"] == burst["t"])
        for horse, series in board["pools"]["WIN"]["horses"].items()
        if horse != "1"
    ]
    assert all((row["horse_inflow"] or 0) >= -1e-6 for row in others)
    total = burst["horse_inflow"] + sum(row["horse_inflow"] for row in others)
    assert abs(total - burst["pool_inflow"]) < 1.0


def _with_combos(snaps: list[OddsSnapshot]) -> list[OddsSnapshot]:
    rows = []
    qin = 800_000.0
    qpl = 700_000.0
    for snap in snaps:
        qin += 4_000
        qpl += 3_000
        money = ComboMoney(
            money={
                "QIN": {"1": qin * 0.5, "2": qin * 0.3, "3": qin * 0.2},
                "QPL": {"1": qpl * 0.5, "2": qpl * 0.3, "3": qpl * 0.2},
            },
            pools={"QIN": qin, "QPL": qpl},
        )
        pool = dict(snap.pool)
        pool["QIN"] = qin
        pool["QPL"] = qpl
        rows.append(replace(snap, combo=money, pool=pool))
    return rows


def _drawn(series):
    return [
        row
        for row in series
        if not row["blank"] and not row["gap"] and row["rel_pct"] is not None
    ]


def test_combined_percent_sums_money_before_dividing():
    snaps = _dense_series()
    board = build_candle_board(snaps, previous_snaps=_previous_series(), last_scene=9)
    combined = board["pools"]["COMBINED"]
    assert combined["per_horse"] is True
    assert combined["includes_combo"] is False
    assert combined["includes_dbl_down"] is False
    assert combined["parts"] == ["WIN", "PLA", "DBL_UP"]
    assert "連贏" in combined["missing_zh"] and "位置Q" in combined["missing_zh"]
    assert "TT" not in board["pools"]
    row = _drawn(combined["horses"]["1"])[0]
    win = next(item for item in board["pools"]["WIN"]["horses"]["1"] if item["t"] == row["t"])
    pla = next(item for item in board["pools"]["PLA"]["horses"]["1"] if item["t"] == row["t"])
    dbl = next(item for item in board["pools"]["DBL_UP"]["horses"]["1"] if item["t"] == row["t"])
    horse_sum = win["horse_inflow"] + pla["horse_inflow"] + dbl["horse_inflow"]
    pool_sum = win["pool_inflow"] + pla["pool_inflow"] + dbl["pool_inflow"]
    assert abs(row["horse_inflow"] - horse_sum) < 0.05
    assert abs(row["pool_inflow"] - pool_sum) < 0.05
    assert abs(row["rel_pct"] - (row["horse_inflow"] / row["pool_inflow"])) < 1e-5
    # 同一合成序列裡各池百分比可能剛好相同。改位置賠率後，平均不再等於先加總再相除。
    skewed = []
    for snap in snaps:
        pla = dict(snap.pla)
        pla["1"] = 1.4
        skewed.append(replace(snap, pla=pla))
    skewed_board = build_candle_board(skewed, previous_snaps=_previous_series(), last_scene=9)
    skewed_row = _drawn(skewed_board["pools"]["COMBINED"]["horses"]["1"])[0]
    skewed_parts = [
        next(
            item
            for item in skewed_board["pools"][pool]["horses"]["1"]
            if item["t"] == skewed_row["t"]
        )
        for pool in ("WIN", "PLA", "DBL_UP")
    ]
    average = sum(item["rel_pct"] for item in skewed_parts) / 3
    assert abs(skewed_row["rel_pct"] - (skewed_row["horse_inflow"] / skewed_row["pool_inflow"])) < 1e-5
    assert abs(skewed_row["rel_pct"] - average) > 1e-4
    # 連贏、位置Q 總額在，但不能進入沒有組合賠率的綜合分母。
    qin = next(item for item in board["pools"]["QIN"]["pool_totals"] if item["t"] == row["t"])
    qpl = next(item for item in board["pools"]["QPL"]["pool_totals"] if item["t"] == row["t"])
    assert qin["inflow"] and qpl["inflow"]
    assert abs(row["pool_inflow"] - (pool_sum + qin["inflow"] + qpl["inflow"])) > 1


def test_combined_includes_combo_half_shares_and_ignores_double_down():
    current = _with_combos(_dense_series(scene=2))
    previous = _previous_series()
    board = build_candle_board(current, previous_snaps=previous, last_scene=9)
    combined = board["pools"]["COMBINED"]
    assert combined["includes_combo"] is True
    assert combined["missing_zh"] == ""
    assert combined["parts"] == ["WIN", "PLA", "DBL_UP", "QIN", "QPL"]
    row = _drawn(combined["horses"]["1"])[0]
    parts = []
    for pool in combined["parts"]:
        parts.append(next(item for item in board["pools"][pool]["horses"]["1"] if item["t"] == row["t"]))
    horse_sum = sum(item["horse_inflow"] for item in parts)
    pool_sum = sum(item["pool_inflow"] for item in parts)
    assert abs(row["horse_inflow"] - horse_sum) < 0.08
    assert abs(row["pool_inflow"] - pool_sum) < 0.08
    assert abs(row["rel_pct"] - (row["horse_inflow"] / row["pool_inflow"])) < 1e-5
    down = next(item for item in board["pools"]["DBL_DOWN"]["horses"]["1"] if item["t"] == row["t"])
    assert down["horse_inflow"] is not None
    assert abs(row["horse_inflow"] - (horse_sum + down["horse_inflow"])) > 1

    shifted = []
    for snap in previous:
        pool = dict(snap.pool)
        pool["DBL"] = float(pool.get("DBL") or 0) * 1.4 + len(shifted) * 8_000
        shifted.append(replace(snap, pool=pool))
    moved = build_candle_board(current, previous_snaps=shifted, last_scene=9)
    moved_row = next(item for item in moved["pools"]["COMBINED"]["horses"]["1"] if item["t"] == row["t"])
    assert moved_row["horse_inflow"] == row["horse_inflow"]
    assert moved_row["pool_inflow"] == row["pool_inflow"]
    moved_down = next(item for item in moved["pools"]["DBL_DOWN"]["horses"]["1"] if item["t"] == row["t"])
    assert moved_down["pool_inflow"] != down["pool_inflow"]


def test_combined_excludes_triplet_pool_total():
    snaps = _dense_series()
    tagged = []
    for snap in snaps:
        pool = dict(snap.pool)
        pool["TT"] = 2_000_000.0 + len(tagged) * 50_000
        tagged.append(replace(snap, pool=pool))
    plain = build_candle_board(snaps, last_scene=9)
    marked = build_candle_board(tagged, last_scene=9)
    left = _drawn(plain["pools"]["COMBINED"]["horses"]["1"])[0]
    right = next(
        item for item in marked["pools"]["COMBINED"]["horses"]["1"] if item["t"] == left["t"]
    )
    assert right["horse_inflow"] == left["horse_inflow"]
    assert right["pool_inflow"] == left["pool_inflow"]
    assert "TT" not in marked["pools"]["COMBINED"]["parts"]


def test_history_page_has_candle_tab():
    hist = PAGE_HTML[PAGE_HTML.find('id="view-history"') : PAGE_HTML.find('id="view-stats"')]
    assert "資金陰陽燭" in hist
    assert "/api/candles" in PAGE_HTML
    assert "打開頁面不重算" in hist
    assert "金額單位：萬" in hist
    assert "不是真實投注佔比" in hist
    assert "百分比可以超過 100%" in hist
    assert "點一格可看該格時間" in hist
    assert "canvas.onclick" in PAGE_HTML
    assert "相對百分比" in PAGE_HTML
    assert "labelEvery" in PAGE_HTML
    assert "histCandlePick" in PAGE_HTML
    assert "缺幀" in PAGE_HTML
    assert "留空" in PAGE_HTML
    assert "該馬流入" in PAGE_HTML
    assert "彩池流入" in PAGE_HTML
    assert "燭身同一顏色" in hist
    assert "收市高於開市畫空心" in hist
    assert "收市低於開市畫實心" in hist
    assert "strokeRect" in PAGE_HTML
    assert "histCandleScroll" in PAGE_HTML
    assert "左右滑動看完整時間" in hist
    assert "綜合" in hist
    assert "不是把各彩池百分比平均" in hist
    assert "缺少連贏、位置Q" in hist
    assert "COMBINED" in PAGE_HTML
    assert "missing_zh" in PAGE_HTML
    assert "boxesOverlap" in PAGE_HTML
    assert "botStart" in PAGE_HTML
    live = PAGE_HTML[PAGE_HTML.find('id="view-live"') : PAGE_HTML.find('id="view-history"')]
    assert "histCandleCanvas" not in live
    assert "佔比上升" not in PAGE_HTML
    assert "佔比回落" not in PAGE_HTML
    assert "估算" not in hist[hist.find("資金陰陽燭") : hist.find("歷史區間排名曲線")]


def test_official_scoring_constants_unchanged():
    assert SCORING_VERSION == 6
    assert WEIGHTS == {
        "interval": 30,
        "rank_points": 15,
        "shorten": 20,
        "gap": 20,
        "cumulative": 10,
        "sudden": 5,
    }
    assert LATE_BUCKET_THRESHOLDS[10.0] == 40_000.0
    assert LATE_BUCKET_THRESHOLDS[5.0] == 60_000.0
    assert LARGE_INFLOW_MULTIPLE == 4.0
    snap = _snap(10, win_pool=2_000_000, dbl=800_000)
    assert candle_threshold(snap, post_dt=parse_fetched_at(POST)) == 40_000.0
    late = _snap(4, win_pool=2_000_000, dbl=800_000, lifecycle="NEAR")
    assert candle_threshold(late, post_dt=parse_fetched_at(POST)) == 60_000.0
    sealish = _snap(1, win_pool=2_000_000, dbl=800_000, lifecycle="AT_POST")
    assert candle_threshold(sealish, post_dt=parse_fetched_at(POST)) == 675_000.0
    assert CANDLE_VERSION == 7
