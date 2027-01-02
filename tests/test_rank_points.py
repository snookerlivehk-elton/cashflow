"""Adjacent-interval rank points stay a reference board."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import timedelta
from http.client import HTTPConnection

from conftest import seal_tail
from http.server import ThreadingHTTPServer

from cashflow.leaderboard import build_live_leaderboard
from cashflow.models import OddsSnapshot, parse_fetched_at
from cashflow.rank_points import (
    HINT_ZH,
    build_interval_rank_points,
    points_for_rank,
)
from cashflow.ranking import PLA_SCORE_WEIGHT
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, leaderboard_payload, make_handler, rank_points_payload


def _snap(
    fetched_at: str,
    *,
    pool_win: float,
    pool_pla: float,
    win: dict[str, float] | None = None,
    pla: dict[str, float] | None = None,
    lifecycle: str = "LATE",
    scene_status: int = 1,
    date_id: int = 573,
    scene_num: int = 5,
) -> OddsSnapshot:
    horses = win or {"1": 3.0, "2": 6.0, "3": 8.0}
    return OddsSnapshot(
        fetched_at=fetched_at,
        date_id=date_id,
        scene_num=scene_num,
        win=horses,
        pla=pla or {h: max(v / 2.0, 1.1) for h, v in horses.items()},
        pool={"WIN": pool_win, "PLA": pool_pla},
        lifecycle=lifecycle,
        scene_status=scene_status,
        raw_meta={"post_time": fetched_at[:10] + "T18:20:00+08:00"},
    )


def _close(snaps):
    """End the last 30-second bucket with an unchanged frame."""
    last = snaps[-1]
    later = parse_fetched_at(last.fetched_at) + timedelta(seconds=30)
    return list(snaps) + [replace(last, fetched_at=later.isoformat())]


def test_points_for_rank_top_eight_only():
    assert [points_for_rank(r) for r in range(1, 13)] == [8, 7, 6, 5, 4, 3, 2, 1, 0, 0, 0, 0]
    assert points_for_rank(0) == 0
    assert PLA_SCORE_WEIGHT == 1.0


def test_unchanged_interval_is_not_scored():
    snaps = [
        _snap("2026-12-23T18:00:00+08:00", pool_win=1_000_000, pool_pla=400_000),
        _snap(
            "2026-12-23T18:00:30+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win={"1": 2.8, "2": 6.1, "3": 8.1},
        ),
        _snap(
            "2026-12-23T18:01:00+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win={"1": 2.8, "2": 6.1, "3": 8.1},
        ),
    ]
    payload = build_interval_rank_points(_close(snaps))
    assert payload["usable_intervals"] == 1
    assert payload["is_reference"] is True
    assert payload["replaces_latest_interval_rank"] is False
    assert payload["frozen"] is False
    assert payload["leaderboard"]
    assert sum(row["points"] for row in payload["leaderboard"]) == 8 + 7 + 6


def test_odds_lag_interval_still_scores_when_pool_changes():
    snaps = [
        _snap("2026-12-23T18:00:00+08:00", pool_win=1_000_000, pool_pla=400_000),
        _snap(
            "2026-12-23T18:00:30+08:00",
            pool_win=1_080_000,
            pool_pla=400_000,
            win={"1": 3.0, "2": 6.0, "3": 8.0},
        ),
    ]
    payload = build_interval_rank_points(_close(snaps))
    assert payload["usable_intervals"] == 1
    assert payload["leaderboard"][0]["points"] == 8


def test_equal_amount_ranks_smaller_horse_first_and_awards_split_points():
    snaps = [
        _snap(
            "2026-12-23T18:00:00+08:00",
            pool_win=1_000_000,
            pool_pla=400_000,
            win={"1": 5.0, "2": 5.0, "3": 10.0},
            pla={"1": 2.0, "2": 2.0, "3": 3.5},
        ),
        _snap(
            "2026-12-23T18:00:30+08:00",
            pool_win=1_200_000,
            pool_pla=480_000,
            win={"1": 5.0, "2": 5.0, "3": 10.0},
            pla={"1": 2.0, "2": 2.0, "3": 3.5},
        ),
    ]
    live = build_live_leaderboard(snaps, min_abs_delta_i=1.0, min_delta_p=1.0)
    assert live is not None
    assert [e.horse for e in live.leaderboard][:2] == ["1", "2"]
    assert live.leaderboard[0].delta_investment_est == live.leaderboard[1].delta_investment_est

    payload = build_interval_rank_points(_close(snaps))
    by_horse = {row["horse"]: row for row in payload["leaderboard"]}
    assert by_horse["1"]["points"] == 8
    assert by_horse["2"]["points"] == 7
    assert by_horse["1"]["rank"] < by_horse["2"]["rank"]


def test_ninth_and_later_horses_get_zero_points():
    horses = {str(i): 3.0 + i for i in range(1, 11)}
    snaps = [
        _snap(
            "2026-12-23T18:00:00+08:00",
            pool_win=1_000_000,
            pool_pla=400_000,
            win=horses,
        ),
        _snap(
            "2026-12-23T18:00:30+08:00",
            pool_win=1_050_000,
            pool_pla=420_000,
            win={h: (2.4 if h == "1" else odds) for h, odds in horses.items()},
        ),
    ]
    payload = build_interval_rank_points(_close(snaps))
    assert payload["usable_intervals"] == 1
    points = [row["points"] for row in payload["leaderboard"]]
    assert points[:8] == [8, 7, 6, 5, 4, 3, 2, 1]
    assert points[8:] == [0, 0]
    assert len(payload["leaderboard"]) == 10


def test_interval_ending_at_seal_anchor_counts_later_frames_do_not():
    base = seal_tail([
        _snap("2026-12-23T18:40:00+08:00", pool_win=2_000_000, pool_pla=800_000, lifecycle="AT_POST", scene_status=5),
        _snap(
            "2026-12-23T18:40:30+08:00",
            pool_win=2_040_000,
            pool_pla=810_000,
            win={"1": 2.9, "2": 6.0, "3": 8.0},
            lifecycle="AT_POST",
            scene_status=5,
        ),
        _snap(
            "2026-12-23T18:41:00+08:00",
            pool_win=2_090_000,
            pool_pla=830_000,
            win={"1": 2.7, "2": 6.1, "3": 8.2},
            lifecycle="SEALED",
            scene_status=5,
        ),
    ])
    before_extra = build_interval_rank_points(base)
    assert before_extra["usable_intervals"] == 2
    assert before_extra["frozen"] is True
    assert before_extra["sealed_zh"] == "封盤"
    assert before_extra["first_seal_at"] == "2026-12-23T18:41:00+08:00"

    after = base + [
        _snap(
            "2026-12-23T18:43:00+08:00",
            pool_win=2_090_000,
            pool_pla=830_000,
            win={"1": 2.2, "2": 7.0, "3": 9.0},
            lifecycle="SEALED",
            scene_status=5,
        ),
    ]
    frozen = build_interval_rank_points(after)
    assert frozen["usable_intervals"] == before_extra["usable_intervals"]
    assert [row["points"] for row in frozen["leaderboard"]] == [
        row["points"] for row in before_extra["leaderboard"]
    ]
    assert [row["horse"] for row in frozen["leaderboard"]] == [
        row["horse"] for row in before_extra["leaderboard"]
    ]


def test_cumulative_tie_ranks_smaller_horse_first():
    # Two usable intervals: first favours horse 2, second favours horse 1,
    # arranged so totals can tie and horse number breaks the board rank.
    snaps = [
        _snap(
            "2026-12-23T18:00:00+08:00",
            pool_win=1_000_000,
            pool_pla=400_000,
            win={"1": 4.0, "2": 4.0},
            pla={"1": 1.8, "2": 1.8},
        ),
        _snap(
            "2026-12-23T18:00:30+08:00",
            pool_win=1_100_000,
            pool_pla=440_000,
            win={"1": 4.2, "2": 3.6},
            pla={"1": 1.9, "2": 1.6},
        ),
        _snap(
            "2026-12-23T18:01:00+08:00",
            pool_win=1_200_000,
            pool_pla=480_000,
            win={"1": 3.6, "2": 4.2},
            pla={"1": 1.6, "2": 1.9},
        ),
    ]
    payload = build_interval_rank_points(_close(snaps))
    assert payload["usable_intervals"] == 2
    rows = payload["leaderboard"]
    if rows[0]["points"] == rows[1]["points"]:
        assert int(rows[0]["horse"]) < int(rows[1]["horse"])
    horses = [row["horse"] for row in rows]
    assert horses == sorted(horses, key=lambda h: (-next(r["points"] for r in rows if r["horse"] == h), int(h)))


def test_live_leaderboard_payload_stays_latest_interval(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    snaps = [
        _snap("2026-12-23T18:00:00+08:00", pool_win=1_000_000, pool_pla=400_000),
        _snap(
            "2026-12-23T18:00:30+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win={"1": 2.8, "2": 6.1, "3": 8.1},
        ),
        _snap(
            "2026-12-23T18:01:00+08:00",
            pool_win=1_100_000,
            pool_pla=440_000,
            win={"1": 2.7, "2": 6.2, "3": 8.2},
        ),
    ]
    snaps = _close(snaps)
    for snap in snaps:
        store.append(snap)
    live = leaderboard_payload(store, scene=5, min_delta_i=1, min_delta_p=1)
    assert live["window"]["kind"] == "rolling_60s"
    assert live["window"]["t2"] == snaps[-2].fetched_at
    assert live["delta_pool_win"] == 100_000
    points = rank_points_payload(store, scene=5)
    assert points["usable_intervals"] == 2
    assert points["is_reference"] is True
    assert "累計分數" not in json.dumps(live, ensure_ascii=False)


def test_rank_points_payload_does_not_cross_race_days(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.append(
        _snap(
            "2026-12-20T18:00:00+08:00",
            pool_win=9_000_000,
            pool_pla=3_000_000,
            date_id=572,
        )
    )
    store.append(
        _snap(
            "2026-12-20T18:00:30+08:00",
            pool_win=9_200_000,
            pool_pla=3_100_000,
            win={"1": 2.5, "2": 6.0, "3": 8.0},
            date_id=572,
        )
    )
    store.append(_snap("2026-12-23T18:00:00+08:00", pool_win=1_000_000, pool_pla=400_000))
    store.append(
        _snap(
            "2026-12-23T18:00:30+08:00",
            pool_win=1_050_000,
            pool_pla=420_000,
            win={"1": 2.9, "2": 6.0, "3": 8.0},
        )
    )
    for did in (572, 573):
        store.append(_close(store.load_scene(5, date_id=did))[-1])
    live = rank_points_payload(store, scene=5)
    hist = rank_points_payload(store, scene=5, date_id=572)
    assert live["date_id"] == 573
    assert live["usable_intervals"] == 1
    assert hist["date_id"] == 572
    assert hist["usable_intervals"] == 1
    assert live["window"]["t1"] == "2026-12-23T18:00:00+08:00"
    assert hist["window"]["t1"] == "2026-12-20T18:00:00+08:00"


def test_rank_points_http_and_ui_copy(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    store.append(_snap("2026-12-23T18:00:00+08:00", pool_win=1_000_000, pool_pla=400_000))
    store.append(
        _snap(
            "2026-12-23T18:00:30+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win={"1": 2.8, "2": 6.1, "3": 8.1},
        )
    )
    store.append(
        _snap(
            "2026-12-23T18:01:00+08:00",
            pool_win=1_080_000,
            pool_pla=430_000,
            win={"1": 2.8, "2": 6.1, "3": 8.1},
            lifecycle="SEALED",
            scene_status=5,
        )
    )
    store.extend(seal_tail(store.load_scene(5))[-2:])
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
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        html = conn.getresponse().read().decode()
        assert "累計名次指數" in html
        assert 'id="histIntervalTopPanel"' in html
        assert "參考用，不取代區間資金指數" in html
        assert "封盤後榜凍結在封盤時的累計" in html
        assert "/api/rank-points" in html
        assert "區間資金指數" in html
        assert "密封" not in html
        live_html = html[html.find('id="view-live"') : html.find('id="view-history"')]
        hist_html = html[html.find('id="view-history"') : html.find('id="view-ops"')]
        assert "累計名次指數" in live_html
        assert 'id="histIntervalTopPanel"' in hist_html

        conn.request("GET", "/api/rank-points?scene=5")
        payload = json.loads(conn.getresponse().read())
        assert payload["is_reference"] is True
        assert payload["frozen"] is True
        assert payload["usable_intervals"] == 1
        assert payload["leaderboard"]
        assert payload["pla_weight"] == 1.0
        assert "密封" not in json.dumps(payload, ensure_ascii=False)
        assert "封盤" in payload["hint_zh"]
        assert payload["hint_zh"] == HINT_ZH

        conn.request("GET", "/api/rank-points?scene=5&date_id=573")
        hist = json.loads(conn.getresponse().read())
        assert hist["date_id"] == 573
        assert hist["usable_intervals"] == 1

        conn.request("GET", "/api/leaderboard?scene=5")
        live = json.loads(conn.getresponse().read())
        assert live["window"]["kind"] == "rolling_60s"
        assert "points" not in live["leaderboard"][0]
    finally:
        httpd.shutdown()
        state.stop_poller()


def test_page_html_keeps_reference_label_and_fengpan():
    assert "累計名次指數" in PAGE_HTML
    assert 'id="histIntervalTopPanel"' in PAGE_HTML
    assert "參考用，不取代區間資金指數" in PAGE_HTML
    assert "密封" not in PAGE_HTML
    assert "封盤" in PAGE_HTML
