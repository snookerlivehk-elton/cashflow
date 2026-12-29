"""落飛指數 and 位置追趕指數 accumulate from the baseline frame."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.client import HTTPConnection

from conftest import seal_tail
from http.server import ThreadingHTTPServer

from cashflow.index_boards import (
    GAP_HINT_ZH,
    HIT_RATE_NOTE_ZH,
    SHORTEN_HINT_ZH,
    baseline_snapshot,
    build_index_boards,
    full_inflow,
    gap_widen_scores,
    implied_shares,
    positive_top6,
    rank_by_score,
    sample_indexes,
    shorten_ratios,
    shorten_scores,
)
from cashflow.leaderboard import build_live_leaderboard
from cashflow.models import OddsSnapshot
from cashflow.ranking import PLA_SCORE_WEIGHT
from cashflow.rank_points import build_interval_rank_points
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, index_boards_payload, leaderboard_payload, make_handler


def _snap(
    fetched_at: str,
    *,
    win: dict[str, float],
    pla: dict[str, float] | None = None,
    pool_win: float = 1_000_000,
    pool_pla: float = 400_000,
    lifecycle: str = "LATE",
    scene_status: int = 1,
    date_id: int = 573,
    scene_num: int = 1,
) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=fetched_at,
        date_id=date_id,
        scene_num=scene_num,
        win=win,
        pla=pla or {h: max(v / 2.0, 1.1) for h, v in win.items()},
        pool={"WIN": pool_win, "PLA": pool_pla},
        lifecycle=lifecycle,
        scene_status=scene_status,
    )


def _late(snaps, post="2026-12-23T18:20:00+08:00"):
    return [replace(s, raw_meta={"post_time": post}) for s in snaps]


def test_baseline_skips_placeholder_odds_and_small_pools():
    snaps = [
        _snap("2026-12-23T12:00:00+08:00", win={"1": 999.0, "2": 999.0}, pool_win=1_000, pool_pla=500),
        _snap("2026-12-23T12:10:00+08:00", win={"1": 4.0, "2": 6.0}, pool_win=250_000, pool_pla=150_000),
        _snap("2026-12-23T12:20:00+08:00", win={"1": 4.0, "2": 999.0}, pool_win=260_000, pool_pla=210_000),
        _snap("2026-12-23T12:30:00+08:00", win={"1": 5.0, "2": 6.0}, pool_win=270_000, pool_pla=220_000),
        _snap("2026-12-23T12:40:00+08:00", win={"1": 4.0, "2": 6.0}, pool_win=300_000, pool_pla=240_000),
    ]
    assert baseline_snapshot(snaps).fetched_at == "2026-12-23T12:30:00+08:00"
    payload = build_index_boards(snaps)
    assert payload["baseline"] == "pool_threshold"
    assert payload["baseline_fallback"] is False
    assert payload["first_at"] == "2026-12-23T12:30:00+08:00"
    row = next(r for r in payload["shorten"]["leaderboard"] if r["horse"] == "1")
    assert row["first_odds_win"] == 5.0
    assert abs(row["score"] - full_inflow(snaps[3], snaps[4])["1"]) < 1e-6


def test_boards_stay_empty_below_pool_threshold():
    snaps = [
        _snap("2026-12-23T12:00:00+08:00", win={"1": 4.0, "2": 6.0}, pool_win=100_000, pool_pla=80_000),
        _snap("2026-12-23T12:10:00+08:00", win={"1": 3.5, "2": 6.0}, pool_win=150_000, pool_pla=120_000),
    ]
    assert baseline_snapshot(snaps) is None
    payload = build_index_boards(_late(snaps))
    for key in ("shorten", "gap_widen"):
        assert payload[key]["empty"] is True
        assert payload[key]["leaderboard"] == []
        assert payload[key]["empty_reason"] == "彩池未達 $20 萬，暫不計分"


def test_baseline_falls_back_to_t30_frame():
    snaps = _late([
        _snap("2026-12-23T17:40:00+08:00", win={"1": 4.0, "2": 6.0}, pool_win=100_000, pool_pla=80_000),
        _snap("2026-12-23T17:50:00+08:00", win={"1": 3.8, "2": 6.0}, pool_win=120_000, pool_pla=90_000),
        _snap("2026-12-23T18:00:00+08:00", win={"1": 3.5, "2": 6.0}, pool_win=150_000, pool_pla=120_000),
    ])
    payload = build_index_boards(snaps)
    assert payload["baseline_fallback"] is True
    assert payload["first_at"] == "2026-12-23T17:50:00+08:00"
    assert payload["candidates"]["odds_shorten_late"][0]["horse"] == "1"


def test_placeholder_odds_are_invalid():
    assert set(implied_shares({"1": 2.0, "2": 999.0})) == {"1"}
    assert shorten_ratios({"1": 2.0}, {"1": 999.0}) == {}


def test_implied_shares_skip_odds_at_or_below_one():
    shares = implied_shares({"1": 2.0, "2": 1.0, "3": 0.8, "4": 4.0})
    assert set(shares) == {"1", "4"}
    assert abs(shares["1"] + shares["4"] - 1.0) < 1e-12
    assert shares["1"] > shares["4"]


def test_shorten_uses_first_frame_not_previous_or_25s_lookback():
    snaps = [
        _snap("2026-12-23T18:00:00+08:00", win={"1": 10.0, "2": 8.0}),
        _snap("2026-12-23T18:00:10+08:00", win={"1": 6.0, "2": 8.0}),
        _snap("2026-12-23T18:00:40+08:00", win={"1": 7.0, "2": 9.0}),
    ]
    payload = build_index_boards(snaps)
    assert payload["baseline"] == "pool_threshold"
    assert payload["first_at"] == "2026-12-23T18:00:00+08:00"
    horse1 = next(row for row in payload["shorten"]["leaderboard"] if row["horse"] == "1")
    horse2 = next(row for row in payload["shorten"]["leaderboard"] if row["horse"] == "2")
    # 7.0 is back up from 6.0, but still below the first-frame 10.0.
    assert abs(horse1["ratio"] - 0.7) < 1e-12
    inflow = full_inflow(snaps[0], snaps[-1])
    assert abs(horse1["score"] - inflow["1"]) < 1e-6
    assert horse1["ratio"] != 7.0 / 6.0
    # Horse 2 lost money versus the first frame, so it is deducted.
    assert abs(horse2["score"] - inflow["2"]) < 1e-6
    assert horse2["score"] < 0
    assert payload["shorten"]["top6"] == ["1"]


def test_shorten_unchanged_is_zero_unranked_rise_is_negative():
    ratios = shorten_ratios(
        {"1": 4.0, "2": 6.0, "5": 3.0},
        {"1": 5.0, "2": 5.0, "5": 3.0},
    )
    scores = shorten_scores(ratios)
    assert abs(scores["1"] - 0.2) < 1e-12
    assert scores["5"] == 0.0
    assert abs(scores["2"] - (-0.2)) < 1e-12
    ranked = rank_by_score(scores)
    assert [h for h, _ in ranked] == ["1", "2", "5"]
    assert positive_top6(ranked) == ["1"]


def test_zero_and_negative_shorten_rows():
    snaps = [
        _snap("2026-12-23T18:00:00+08:00", win={"1": 5.0, "2": 8.0, "3": 9.0, "4": 6.0}),
        _snap("2026-12-23T18:00:30+08:00", win={"1": 4.0, "2": 8.0, "3": 10.0, "4": 6.0}),
    ]
    payload = build_index_boards(snaps)
    rows = payload["shorten"]["leaderboard"]
    assert rows[0]["horse"] == "1" and rows[0]["rank"] == 1 and rows[0]["score"] > 0
    assert all(row["score"] < 0 for row in rows[1:])
    assert payload["shorten"]["top6"] == ["1"]
    gap = payload["gap_widen"]["leaderboard"]
    assert [row["horse"] for row in gap] == ["1", "2", "3", "4"]
    assert all(row["rank"] is None and row["score"] == 0 for row in gap[1:])


def test_gap_widen_scores_only_when_gap_expands_and_never_deducts():
    first_win = {"1": 4.0, "2": 4.0, "3": 4.0}
    first_pla = {"1": 2.0, "2": 2.0, "3": 2.0}
    # Horse 1 PLA shortens, so its place-minus-win gap widens.
    # Horses 2 and 3 narrow or stay flat after renormalizing, so they score 0.
    now_win = {"1": 4.0, "2": 4.0, "3": 4.0}
    now_pla = {"1": 1.4, "2": 2.0, "3": 2.0}
    scores = gap_widen_scores(now_win, now_pla, first_win, first_pla)
    assert scores["1"] > 0
    assert scores["2"] == 0.0
    assert scores["3"] == 0.0
    ranked = rank_by_score(scores)
    assert ranked[0][0] == "1"
    assert all(score >= 0 for _, score in ranked)
    assert positive_top6(ranked) == ["1"]


def test_gap_widen_skips_horse_missing_any_share():
    scores = gap_widen_scores(
        {"1": 3.0, "2": 6.0},
        {"1": 1.8, "2": 1.0},
        {"1": 3.2, "2": 5.5},
        {"1": 1.7, "2": 2.4},
    )
    assert set(scores) == {"1"}


def test_stats_use_frozen_cumulative_scores_and_positive_top6_counts():
    snaps = [
        _snap("2026-12-23T18:00:00+08:00", win={"1": 10.0, "2": 10.0, "3": 10.0}),
        _snap("2026-12-23T18:00:10+08:00", win={"1": 9.0, "2": 10.0, "3": 10.0}),
        _snap("2026-12-23T18:00:25+08:00", win={"1": 8.0, "2": 10.0, "3": 12.0}),
        _snap("2026-12-23T18:00:50+08:00", win={"1": 7.0, "2": 11.0, "3": 12.0}),
        _snap("2026-12-23T18:01:00+08:00", win={"1": 7.0, "2": 11.0, "3": 12.0}),
    ]
    snaps = _late(snaps)
    assert sample_indexes(snaps) == [0, 2, 3]
    payload = build_index_boards(snaps)
    stats = {row["horse"]: row for row in payload["shorten"]["stats"]}
    inflow = full_inflow(snaps[0], snaps[-1])
    for horse in ("1", "2", "3"):
        assert abs(stats[horse]["cum_score"] - inflow[horse]) < 1e-6
    assert stats["1"]["pick_count"] >= 1
    assert payload["shorten"]["top6"] == ["1"]
    board_score = next(row["score"] for row in payload["shorten"]["leaderboard"] if row["horse"] == "1")
    assert abs(stats["1"]["cum_score"] - board_score) < 1e-12
    # Summing the sampled scores would not equal the freeze score.
    summed = sum(full_inflow(snaps[0], snaps[i])["1"] for i in (2, 3))
    assert abs(stats["1"]["cum_score"] - summed) > 1


def test_pick_counts_use_one_frame_per_time_bucket():
    snaps = [
        _snap("2026-12-23T18:00:00+08:00", win={"1": 10.0, "2": 10.0, "3": 10.0}),
        _snap("2026-12-23T18:00:05+08:00", win={"1": 8.0, "2": 10.0, "3": 10.0}),
        _snap("2026-12-23T18:00:10+08:00", win={"1": 8.0, "2": 10.0, "3": 10.0}),
        _snap("2026-12-23T18:00:15+08:00", win={"1": 8.0, "2": 10.0, "3": 10.0}),
        _snap("2026-12-23T18:00:20+08:00", win={"1": 8.0, "2": 10.0, "3": 10.0}),
        _snap("2026-12-23T18:00:25+08:00", win={"1": 8.0, "2": 10.0, "3": 10.0}),
        _snap("2026-12-23T18:00:30+08:00", win={"1": 8.0, "2": 10.0, "3": 10.0}),
    ]
    snaps = _late(snaps)
    assert sample_indexes(snaps) == [0, 5]
    payload = build_index_boards(snaps)
    stats = {row["horse"]: row for row in payload["shorten"]["stats"]}
    assert payload["shorten"]["sampled_frames"] == 2
    assert payload["shorten"]["scoring_snapshot_count"] == 7
    # Horse 1 is positive only on the 25-second sample, not on the skipped dense frames.
    assert stats["1"]["pick_count"] == 1
    assert abs(stats["1"]["cum_score"] - full_inflow(snaps[0], snaps[-1])["1"]) < 1e-6


def test_zero_cum_score_stats_stay_unranked_at_bottom_even_with_prior_picks():
    snaps = [
        _snap(
            "2026-12-23T18:00:00+08:00",
            win={"1": 4.0, "2": 4.0, "3": 4.0},
            pla={"1": 2.0, "2": 2.0, "3": 2.0},
        ),
        _snap(
            "2026-12-23T18:00:30+08:00",
            win={"1": 4.0, "2": 4.0, "3": 4.0},
            pla={"1": 1.4, "2": 2.0, "3": 2.0},
        ),
        _snap(
            "2026-12-23T18:01:00+08:00",
            win={"1": 4.0, "2": 4.0, "3": 4.0},
            pla={"1": 2.0, "2": 2.0, "3": 2.0},
        ),
    ]
    payload = build_index_boards(_late(snaps))
    rows = payload["gap_widen"]["stats"]
    assert payload["gap_widen"]["top6"] == []
    assert all(row["cum_score"] == 0 for row in rows)
    assert all(row["rank"] is None for row in rows)
    # Horse 1 was in the positive top 6 at 18:00:30, then returned to 0.
    horse1 = next(row for row in rows if row["horse"] == "1")
    assert horse1["pick_count"] >= 1
    assert rows[-1]["rank"] is None


def test_boards_freeze_at_first_seal_and_ignore_later_frames():
    base = [
        _snap("2026-12-23T18:00:00+08:00", win={"1": 6.0, "2": 8.0, "3": 9.0}),
        _snap("2026-12-23T18:00:30+08:00", win={"1": 5.0, "2": 8.2, "3": 9.1}),
        _snap(
            "2026-12-23T18:01:00+08:00",
            win={"1": 4.8, "2": 8.3, "3": 9.2},
            lifecycle="SEALED",
            scene_status=5,
        ),
    ]
    base = seal_tail(base)
    before = build_index_boards(base)
    after = build_index_boards(
        base
        + [
            _snap(
                "2026-12-23T18:03:00+08:00",
                win={"1": 20.0, "2": 2.0, "3": 3.0},
                lifecycle="SEALED",
                scene_status=5,
            )
        ]
    )
    assert before["frozen"] is True
    assert after["frozen"] is True
    assert after["now_at"] == "2026-12-23T18:01:00+08:00"
    assert after["shorten"]["top6"] == before["shorten"]["top6"]
    assert after["gap_widen"]["top6"] == before["gap_widen"]["top6"]
    assert after["shorten"]["stats"] == before["shorten"]["stats"]
    assert after["shorten"]["leaderboard"] == before["shorten"]["leaderboard"]


def test_hit_rate_is_absent_and_copy_says_places_are_required():
    payload = build_index_boards(
        [
            _snap("2026-12-23T18:00:00+08:00", win={"1": 5.0, "2": 7.0}),
            _snap("2026-12-23T18:00:30+08:00", win={"1": 4.5, "2": 7.2}),
        ]
    )
    assert payload["hit_rate_available"] is False
    assert "歷史命中率見" in payload["hit_rate_note_zh"]
    assert payload["is_reference"] is True
    assert payload["replaces_latest_interval_rank"] is False
    assert "密封" not in SHORTEN_HINT_ZH
    assert "密封" not in GAP_HINT_ZH
    assert "封盤" in SHORTEN_HINT_ZH
    assert "不扣分" in GAP_HINT_ZH
    assert HIT_RATE_NOTE_ZH in SHORTEN_HINT_ZH
    dumped = json.dumps(payload, ensure_ascii=False)
    assert '"hit_rate":' not in dumped.replace('"hit_rate_available"', "").replace(
        '"hit_rate_note_zh"', ""
    )


def test_index_boards_do_not_change_live_rank_or_rank_points_or_pla_weight(tmp_path):
    snaps = [
        _snap("2026-12-23T18:00:00+08:00", win={"1": 5.0, "2": 7.0, "3": 9.0}, pool_win=1_000_000),
        _snap(
            "2026-12-23T18:00:30+08:00",
            win={"1": 4.6, "2": 7.1, "3": 9.2},
            pool_win=1_080_000,
        ),
    ]
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    for snap in snaps:
        store.append(snap)
    live = leaderboard_payload(store, scene=1, min_delta_i=1, min_delta_p=1)
    points = build_interval_rank_points(snaps)
    boards = index_boards_payload(store, scene=1)
    built = build_live_leaderboard(snaps, min_abs_delta_i=1, min_delta_p=1)
    assert PLA_SCORE_WEIGHT == 1.0
    assert live["window"]["kind"] == "adjacent"
    assert live["leaderboard"]
    assert points["rank_basis"] == "interval_rank_points"
    assert boards["shorten"]["top6"]
    assert "ratio" not in live["leaderboard"][0]
    assert built is not None


def test_index_boards_payload_does_not_cross_race_days(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.append(_snap("2026-12-20T18:00:00+08:00", win={"1": 5.0, "2": 8.0}, date_id=572))
    store.append(_snap("2026-12-20T18:00:30+08:00", win={"1": 4.0, "2": 8.0}, date_id=572))
    store.append(_snap("2026-12-23T18:00:00+08:00", win={"1": 6.0, "2": 9.0}))
    store.append(_snap("2026-12-23T18:00:30+08:00", win={"1": 5.5, "2": 9.1}))
    live = index_boards_payload(store, scene=1)
    hist = index_boards_payload(store, scene=1, date_id=572)
    assert live["date_id"] == 573
    assert hist["date_id"] == 572
    assert live["shorten"]["top6"] == ["1"]
    assert hist["shorten"]["top6"] == ["1"]
    live_ratio = next(row["ratio"] for row in live["shorten"]["leaderboard"] if row["horse"] == "1")
    hist_ratio = next(row["ratio"] for row in hist["shorten"]["leaderboard"] if row["horse"] == "1")
    assert abs(live_ratio - (5.5 / 6.0)) < 1e-12
    assert abs(hist_ratio - (4.0 / 5.0)) < 1e-12


def test_index_boards_http_and_ui_copy(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    store.append(_snap("2026-12-23T18:00:00+08:00", win={"1": 5.0, "2": 8.0, "3": 9.0}))
    store.append(_snap("2026-12-23T18:00:30+08:00", win={"1": 4.4, "2": 8.1, "3": 9.2}))
    store.append(
        _snap(
            "2026-12-23T18:01:00+08:00",
            win={"1": 4.2, "2": 8.2, "3": 9.3},
            lifecycle="SEALED",
            scene_status=5,
        )
    )
    store.extend(seal_tail(store.load_scene(1))[-2:])
    state = AppState(
        store_path=str(store_path),
        scenes=[1],
        default_scene=1,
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
        assert "落飛指數" in html
        assert "位置追趕指數" in html
        assert "歷史落飛指數" in html
        assert "歷史位置追趕指數" in html
        assert "不取代區間資金指數" in html
        assert "基準" in html
        assert "/api/index-boards" in html
        assert "密封" not in html
        assert "封盤" in html
        assert "赔率缩短" not in html
        live_html = html[html.find('id="view-live"') : html.find('id="view-history"')]
        hist_html = html[html.find('id="view-history"') : html.find('id="view-ops"')]
        assert "落飛指數" in live_html
        assert "位置追趕指數" in live_html
        assert "歷史落飛指數" in hist_html
        assert "區間資金指數" in live_html
        assert "累計名次指數" in live_html

        conn.request("GET", "/api/index-boards?scene=1")
        payload = json.loads(conn.getresponse().read())
        assert payload["is_reference"] is True
        assert payload["frozen"] is True
        assert payload["baseline"] == "pool_threshold"
        assert payload["shorten"]["leaderboard"]
        assert payload["shorten"]["leaderboard"][0]["score"] is not None
        assert payload["hit_rate_available"] is False
        assert "密封" not in json.dumps(payload, ensure_ascii=False)

        conn.request("GET", "/api/index-boards?scene=1&date_id=573")
        hist = json.loads(conn.getresponse().read())
        assert hist["date_id"] == 573
        assert hist["shorten"]["top6"] == payload["shorten"]["top6"]

        conn.request("GET", "/api/leaderboard?scene=1")
        live = json.loads(conn.getresponse().read())
        assert live["window"]["kind"] == "adjacent"
        assert "ratio" not in live["leaderboard"][0]
    finally:
        httpd.shutdown()
        state.stop_poller()


def test_page_html_uses_traditional_index_names():
    assert "落飛指數" in PAGE_HTML
    assert "位置追趕指數" in PAGE_HTML
    assert "歷史落飛指數" in PAGE_HTML
    assert "歷史位置追趕指數" in PAGE_HTML
    assert "赔率缩短" not in PAGE_HTML
    assert "位置钱追上来" not in PAGE_HTML
    assert "歷史命中率見" in PAGE_HTML
    assert "正分前6次數" in PAGE_HTML
    assert "基準" in PAGE_HTML
    assert "密封" not in PAGE_HTML
    assert "比較幀是時間不晚於現在減 25 秒" not in PAGE_HTML
