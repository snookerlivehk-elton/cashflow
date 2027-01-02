"""Display-only funds table scores."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from conftest import seal_tail
from test_candidates import _series

from cashflow.combo_store import ComboStore, default_combo_dir
from cashflow.fund_board import (
    SCORE_DIVISOR,
    attach_fund_display,
    build_fund_board,
    build_fund_horse,
    comparison_lookback_sec,
    format_fund_score,
    fund_timeline,
    minute_snapshots,
    money_to_score,
    odds_move,
    reference_snapshot,
    rise_mark,
)
from cashflow.models import OddsSnapshot, parse_fetched_at
from cashflow.scoring_version import SCORING_VERSION
from cashflow.store import JsonlSnapshotStore
from cashflow.form_store import save_helper_form
from cashflow.horse_cards import parse_rank_runners, save_rank_runners, default_runner_dir
from cashflow.result_store import ResultStore, default_results_dir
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
    assert row["combined"]["score"] == money_to_score(row["combined"]["money"])
    assert row["combined"]["score_text"] == format_fund_score(row["combined"]["score"])
    assert "dbl" not in row
    assert row["dbl_up"] is None and row["dbl_down"] is None
    assert row["combined"]["money"] == row["win"]["money"] + row["pla"]["money"]
    assert "孖寶先不加" in (out.get("combined_rule_zh") or "")
    assert "熱錢" in (out.get("combined_rule_zh") or "")
    assert "綜合分數" not in (out.get("combined_rule_zh") or "")
    assert "熱錢" in (out.get("hint_zh") or "")
    assert "綜合分數" not in (out.get("hint_zh") or "")
    assert "綜合指數" in (out.get("hint_zh") or "")
    assert "向上箭頭" not in (out.get("hint_zh") or "")
    assert "rise" not in row["combined"]
    assert "rise" not in row["win"]
    assert "rise" not in row["pla"]
    assert "DBL" not in out["pools"]
    assert SCORING_VERSION == 6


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
    assert row["combined"]["money"] == (
        row["win"]["money"] + row["pla"]["money"] + row["qin"]["money"] + row["qpl"]["money"]
    )
    assert row["combined"]["score_text"] == format_fund_score(money_to_score(row["combined"]["money"]))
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


def test_odds_move_triangles_and_flat():
    assert odds_move(3.0, 3.2) == "fly"
    assert odds_move(3.4, 3.2) == "back"
    assert odds_move(3.2, 3.2) == "flat"
    assert odds_move(999, 3.2) is None
    assert odds_move(3.2, None) is None


def _dense_series(*, minutes_before: float, count: int, step_sec: float, post: str = "2026-12-16T20:00:00+08:00"):
    snaps = []
    start = parse_fetched_at(post) - timedelta(minutes=minutes_before)
    pool = 1_200_000.0
    for i in range(count):
        t = start + timedelta(seconds=i * step_sec)
        win = {"1": 3.0 - i * 0.02, "2": 5.0 + (0.05 if i == count - 1 else 0.0), "3": 8.0}
        snaps.append(
            OddsSnapshot(
                fetched_at=t.isoformat(),
                date_id=571,
                scene_num=5,
                win=win,
                pla={h: max(1.2, v / 2) for h, v in win.items()},
                pool={"WIN": pool + i * 25_000, "PLA": pool + i * 25_000},
                lifecycle="NEAR" if minutes_before <= 5 else "LATE",
                scene_status=2 if minutes_before <= 5 else 1,
                raw_meta={"post_time": post},
            )
        )
    return snaps


def test_reference_uses_three_minutes_before_t5_and_thirty_seconds_after():
    early = _dense_series(minutes_before=20, count=40, step_sec=10)
    early_board = build_fund_board(early)
    assert comparison_lookback_sec(early[-1], early) == 180
    assert early_board["ref_lookback_sec"] == 180
    ref = reference_snapshot(early, early[-1], 180)
    assert ref is not None
    assert early_board["ref_at"] == ref.fetched_at
    assert parse_fetched_at(ref.fetched_at) <= parse_fetched_at(early[-1].fetched_at) - timedelta(minutes=3)
    later = [snap for snap in early if parse_fetched_at(snap.fetched_at) > parse_fetched_at(ref.fetched_at)]
    if later:
        assert parse_fetched_at(later[0].fetched_at) > parse_fetched_at(early[-1].fetched_at) - timedelta(minutes=3)

    late = _dense_series(minutes_before=4.5, count=20, step_sec=5)
    late_board = build_fund_board(late)
    assert comparison_lookback_sec(late[-1], late) == 30
    assert late_board["ref_lookback_sec"] == 30
    late_ref = reference_snapshot(late, late[-1], 30)
    assert late_ref is not None
    assert late_board["ref_at"] == late_ref.fetched_at
    gap = (parse_fetched_at(late[-1].fetched_at) - parse_fetched_at(late_ref.fetched_at)).total_seconds()
    assert gap >= 30


def test_missing_reference_shows_empty_columns():
    snaps = _dense_series(minutes_before=20, count=8, step_sec=10)
    out = build_fund_board(snaps)
    assert out["rows"]
    assert out["ref_at"] is None
    assert all(row["odds_win_ref"] is None and row["combined_ref"] is None for row in out["rows"])
    assert all(row["win_move"] is None and row["pla_move"] is None for row in out["rows"])


def test_list_marks_fly_back_and_flat_against_reference():
    snaps = _dense_series(minutes_before=20, count=40, step_sec=10)
    out = build_fund_board(snaps)
    by_horse = {row["horse"]: row for row in out["rows"]}
    assert by_horse["1"]["odds_win_ref"] is not None
    assert by_horse["1"]["combined_ref"] is not None
    assert by_horse["1"]["win_move"] == "fly"
    assert by_horse["2"]["win_move"] == "back"
    assert by_horse["3"]["win_move"] == "flat"
    assert by_horse["1"]["pla_move"] in {"fly", "back", "flat"}
    assert "fly" not in by_horse["1"]
    assert "chase" not in by_horse["1"]
    assert "pla" + "_ref" not in by_horse["1"]


def test_rise_mark_needs_percent_and_amount():
    # 3-minute window: 20% abnormal, 80% very abnormal. Amount must meet threshold.
    assert rise_mark(119_000, 100_000, 40_000, 180) is None
    assert rise_mark(120_000, 100_000, 40_000, 180) is None  # 20% but only +20,000
    assert rise_mark(140_000, 100_000, 40_000, 180) == "burst"
    assert rise_mark(180_000, 100_000, 40_000, 180) == "large"
    assert rise_mark(100_000, 100_000, 40_000, 180) is None
    assert rise_mark(90_000, 100_000, 40_000, 180) is None
    # 30-second window: 30% abnormal, 80% very abnormal.
    assert rise_mark(129_000, 100_000, 40_000, 30) is None
    assert rise_mark(130_000, 100_000, 60_000, 30) is None
    assert rise_mark(160_000, 100_000, 60_000, 30) == "burst"
    assert rise_mark(180_000, 100_000, 60_000, 30) == "large"
    assert rise_mark(200_000, 100_000, None, 30) is None


def test_period_threshold_does_not_use_twenty_thousand():
    early = _dense_series(minutes_before=20, count=40, step_sec=10)
    early_board = build_fund_board(early)
    assert early_board["threshold"] == 40_000
    assert early_board["threshold"] != 20_000
    late = _dense_series(minutes_before=4.5, count=12, step_sec=5)
    late_board = build_fund_board(late)
    assert late_board["ref_lookback_sec"] == 30
    assert late_board["threshold"] == 60_000
    assert late_board["threshold"] != 20_000
    close = _dense_series(minutes_before=4.5, count=20, step_sec=5)
    close_board = build_fund_board(close)
    assert close_board["threshold"] == 675_000
    assert close_board["threshold"] != 20_000


def test_alert_window_uses_reference_and_keeps_absolute_threshold():
    snaps = _dense_series(minutes_before=20, count=40, step_sec=10)
    # Large late jump on horse 1 versus the 3-minute reference.
    last = snaps[-1]
    snaps[-1] = replace(
        last,
        win={"1": 1.8, "2": 6.5, "3": 12.0},
        pla={"1": 1.15, "2": 3.2, "3": 5.5},
        pool={"WIN": last.pool_win + 400_000, "PLA": last.pool_pla + 400_000},
    )
    out = build_fund_board(snaps)
    assert out["threshold"] == 40_000
    assert out["threshold"] != 20_000
    assert out["window"]["lookback_sec"] == 180
    horse = next(row for row in out["rows"] if row["horse"] == "1")
    ref_money = horse["combined_ref"]["money"]
    now_money = horse["combined"]["money"]
    assert horse["combined"]["mark"] == rise_mark(now_money, ref_money, out["threshold"], 180)
    if now_money <= ref_money:
        assert horse["combined"]["mark"] is None
    marked = [row for row in out["rows"] if (row["combined"] or {}).get("mark")]
    assert marked


def test_gap_over_twelve_minutes_does_not_mark():
    post = "2026-12-16T20:00:00+08:00"
    first = _dense_series(minutes_before=40, count=4, step_sec=30, post=post)[0]
    later_t = parse_fetched_at(first.fetched_at) + timedelta(minutes=13)
    later = replace(
        first,
        fetched_at=later_t.isoformat(),
        win={"1": 2.4, "2": 5.0, "3": 8.0},
        pool={"WIN": first.pool_win + 800_000, "PLA": first.pool_pla + 800_000},
    )
    out = build_fund_board([first, later])
    assert out["rows"]
    assert out["ref_at"] == first.fetched_at
    assert out["threshold"] is None
    assert all((row["combined"] or {}).get("mark") is None for row in out["rows"])
    assert all((row["win"] or {}).get("mark") is None for row in out["rows"])


def test_reference_columns_keep_alerts_from_that_frame():
    snaps = _dense_series(minutes_before=20, count=40, step_sec=10)
    ref = reference_snapshot(snaps, snaps[-1], 180)
    assert ref is not None
    jump_i = next(i for i, snap in enumerate(snaps) if snap.fetched_at == ref.fetched_at)
    jump_at = snaps[jump_i]
    snaps[jump_i] = replace(
        jump_at,
        win={"1": 1.7, "2": 7.0, "3": 13.0},
        pla={"1": 1.12, "2": 3.4, "3": 6.0},
        pool={"WIN": jump_at.pool_win + 500_000, "PLA": jump_at.pool_pla + 500_000},
    )
    # Keep later frames quiet so the current window can cool off.
    quiet_pool = snaps[jump_i].pool_win
    quiet_win = dict(snaps[jump_i].win)
    quiet_pla = dict(snaps[jump_i].pla)
    for i in range(jump_i + 1, len(snaps)):
        snaps[i] = replace(
            snaps[i],
            win=quiet_win,
            pla=quiet_pla,
            pool={"WIN": quiet_pool, "PLA": quiet_pool},
        )
    past = build_fund_board(snaps[: jump_i + 1])
    now = build_fund_board(snaps)
    assert now["ref_at"] == past["as_of"]
    past_rows = {row["horse"]: row for row in past["rows"]}
    now_rows = {row["horse"]: row for row in now["rows"]}
    kept = False
    for horse, row in now_rows.items():
        past_row = past_rows[horse]
        if past_row["combined"] and past_row["combined"].get("mark"):
            assert row["combined_ref"]["mark"] == past_row["combined"]["mark"]
            kept = True
        assert row["odds_win_ref_move"] == past_row["win_move"]
    assert kept


def test_replay_reference_matches_live_at_same_snapshot():
    snaps = _dense_series(minutes_before=20, count=40, step_sec=10)
    mid = snaps[30]
    live_then = build_fund_board([s for s in snaps if s.fetched_at <= mid.fetched_at])
    replay = build_fund_board(snaps, at=mid.fetched_at)
    assert replay["ref_at"] == live_then["ref_at"]
    assert replay["ref_lookback_sec"] == live_then["ref_lookback_sec"]
    live_rows = {row["horse"]: row for row in live_then["rows"]}
    for row in replay["rows"]:
        live = live_rows[row["horse"]]
        assert row["odds_win_ref"] == live["odds_win_ref"]
        assert row["combined_ref"]["score_text"] == live["combined_ref"]["score_text"]
        assert row["win_move"] == live["win_move"]
        assert row["pla_move"] == live["pla_move"]
        assert (row["combined"] or {}).get("mark") == (live["combined"] or {}).get("mark")


def test_sudden_index_picks_include_event_count(tmp_path):
    snaps = seal_tail(_series())
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(snaps)
    out = attach_fund_display(
        build_fund_board(snaps),
        snaps,
        store_path=str(store.path),
        scene=5,
        date_id=571,
    )
    sudden = next(board for board in out["index_summary"]["boards"] if board["key"] == "sudden")
    assert sudden["picks"]
    assert all("event_count" in item and item["event_count"] > 0 for item in sudden["picks"])
    consensus = next(board for board in out["index_summary"]["boards"] if board["key"] == "consensus")
    assert all("event_count" not in item for item in consensus["picks"])


def test_rank_runners_keep_draw_and_skip_blank():
    parsed = parse_rank_runners({
        "data": {
            "horse_list": {
                "normal": [
                    {"num": 1, "name_ch": "甲", "barDraw": "9", "jockey_name_full": "乙", "trainer_name_full": "丙"},
                    {"num": 2, "name_ch": "丁", "barDraw": "", "jockey_name": "戊"},
                ],
                "alternate": [{"num": 1, "name_ch": "後備", "barDraw": "1"}],
            }
        }
    })
    assert parsed["1"]["draw"] == "9"
    assert "draw" not in parsed["2"]
    assert "1" in parsed and parsed["1"]["name"] == "甲"


def test_fund_board_attaches_stored_horse_cards(tmp_path):
    snaps = _series()
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(snaps)
    helper = {"data": {"5": {"title": "2026年12月16日 20:00 沙田 第一場 1200米", "horse": [
        {"num": "1", "name": "甲馬", "jockey": "乙騎", "trainer": "丙練"},
    ]}}}
    assert save_helper_form(tmp_path / "form", 571, helper, "2026-12-16")
    save_rank_runners(default_runner_dir(store.path), 571, 5, {
        "horse_list": {"normal": [
            {"num": 1, "name_ch": "不應覆蓋", "barDraw": "4", "jockey_name_full": "其他", "trainer_name_full": "其他"},
            {"num": 2, "name_ch": "丁馬", "barDraw": "7"},
        ]}
    })
    out = fund_board_payload(store, scene=5, date_id=571)
    by_horse = {row["horse"]: row for row in out["rows"]}
    assert by_horse["1"]["name"] == "甲馬"
    assert by_horse["1"]["draw"] == "4"
    assert by_horse["1"]["jockey"] == "乙騎"
    assert by_horse["1"]["trainer"] == "丙練"
    assert by_horse["2"]["name"] == "丁馬"
    assert by_horse["2"]["draw"] == "7"
    assert by_horse["2"]["jockey"] is None
    assert by_horse["3"]["name"] is None
    assert by_horse["3"]["draw"] is None
    detail = fund_horse_payload(store, scene=5, horse="1", date_id=571)
    assert detail["name"] == "甲馬" and detail["draw"] == "4"
    assert detail["jockey"] == "乙騎" and detail["trainer"] == "丙練"


def test_history_fund_replay_keeps_scene_seq():
    from cashflow.web import PAGE_HTML

    slider = PAGE_HTML[
        PAGE_HTML.find("function bindFundTimeline(")
        : PAGE_HTML.find("function renderFundBoard")
    ]
    assert "loadHistMoneyList(null," not in PAGE_HTML
    assert "loadHistMoneyList(state.histSceneSeq, state.histDateId, state.histScene)" in slider
    assert "loadMoneyList(state.loadSeq, state.scene)" in slider
    hist_fn = PAGE_HTML[
        PAGE_HTML.find("function histMoneyListCurrent(")
        : PAGE_HTML.find("function candlePoolSpec")
    ]
    assert "histLoadCurrent(seq, dateId, scene)" in hist_fn
    assert "histMoneyListCurrent(seq, dateId, scene)" in hist_fn
    assert "state.histFundReplayAt" in hist_fn
    assert "&at=" in hist_fn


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


def test_fund_board_payload_replay_at_minute_changes_scores(tmp_path):
    snaps = seal_tail(_series())
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(snaps)
    minutes = minute_snapshots(snaps)
    early = fund_board_payload(store, scene=5, date_id=571, at=minutes[2]["fetched_at"])
    late = fund_board_payload(store, scene=5, date_id=571, at=minutes[-3]["fetched_at"])
    close = fund_board_payload(store, scene=5, date_id=571)
    assert early["replay"] is True
    assert early["as_of"] == minutes[2]["fetched_at"]
    assert late["as_of"] == minutes[-3]["fetched_at"]
    assert early["pools"]["WIN"] != late["pools"]["WIN"]
    early_hot = {row["horse"]: row["combined"]["score_text"] for row in early["rows"]}
    late_hot = {row["horse"]: row["combined"]["score_text"] for row in late["rows"]}
    assert early_hot != late_hot
    assert close["sealed"] is True
    assert close["pools"]["WIN"] != early["pools"]["WIN"]


def test_fund_board_payload_adds_display_fields_without_changing_scores(tmp_path):
    snaps = seal_tail(_series())
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(snaps)
    before = build_fund_board(snaps)
    ResultStore(default_results_dir(store.path)).save(571, {
        "races": {"5": {"runners": [
            {"horse": "1", "place_zh": "2"},
            {"horse": "2", "place_zh": "1"},
            {"horse": "3", "place_zh": "4"},
        ]}}
    })
    out = fund_board_payload(store, scene=5, date_id=571)
    assert out["index_summary"]["consensus_zh"] == "綜合指數前 6"
    assert out["index_summary"]["shorten_zh"] == "落飛指數"
    assert out["index_summary"]["has_results"] is True
    board_keys = [item["key"] for item in out["index_summary"]["boards"]]
    assert board_keys == [
        "consensus", "interval", "rank_points", "shorten", "gap", "cumulative", "sudden",
    ]
    assert out["index_summary"]["boards"][0]["title"] == "綜合指數"
    assert out["index_summary"]["boards"][3]["title"] == "落飛指數"
    assert [item["horse"] for item in out["index_summary"]["boards"][0]["picks"]] == [
        item["horse"] for item in out["index_summary"]["consensus"]
    ]
    assert [item["horse"] for item in out["index_summary"]["boards"][3]["picks"]] == [
        item["horse"] for item in out["index_summary"]["shorten"]
    ]
    assert "熱錢不加孖寶" in (out.get("dbl_rule_zh") or "")
    before_rows = {row["horse"]: row for row in before["rows"]}
    for row in out["rows"]:
        assert row["dbl_up"] is None and row["dbl_down"] is None
        assert isinstance(row["burst_count"], int)
        assert row["combined"]["score"] == before_rows[row["horse"]]["combined"]["score"]
        assert row["combined"]["money"] == (
            row["win"]["money"] + row["pla"]["money"]
            + ((row["qin"] or {}).get("money") or 0)
            + ((row["qpl"] or {}).get("money") or 0)
        )
    places = {item["horse"]: item["finish_place"] for item in out["index_summary"]["consensus"]}
    assert places.get("2") == 1
    bare = fund_board_payload(store, scene=5, date_id=571)
    # Results stay attached; scores stay the classified holdings.
    assert bare["rows"][0]["combined"]["score"] == out["rows"][0]["combined"]["score"]


def _nodes(timeline):
    return {node["label"]: node for node in timeline["nodes"]}


def test_timeline_nodes_count_back_from_seal():
    snaps = seal_tail(_series())
    board = build_fund_board(snaps)
    timeline = board["timeline"]
    assert [n["label"] for n in timeline["nodes"]] == ["T30", "T15", "T10", "T5", "T3", "T2", "T1", "封盤"]
    assert timeline["anchor"] == "sealed"
    nodes = _nodes(timeline)
    seal_at = parse_fetched_at(board["as_of"])
    assert nodes["封盤"]["fetched_at"] == board["as_of"] == timeline["frames"][-1]
    assert parse_fetched_at(nodes["T30"]["target_at"]) == seal_at - timedelta(minutes=30)
    assert nodes["T5"]["fetched_at"] == (seal_at - timedelta(minutes=5)).isoformat()
    replay = build_fund_board(snaps, at=nodes["T5"]["fetched_at"])
    assert replay["timeline"] == timeline


def test_timeline_live_nodes_wait_for_scheduled_time():
    snaps = [s for s in _series() if s.fetched_at <= "2026-12-16T19:52:00+08:00"]
    timeline = fund_timeline(snaps)
    nodes = _nodes(timeline)
    assert timeline["anchor"] == "scheduled"
    assert nodes["T10"]["fetched_at"] == "2026-12-16T19:50:00+08:00"
    assert nodes["T5"]["status"] == nodes["封盤"]["status"] == "pending"
    assert nodes["T5"]["fetched_at"] is None
    unknown = fund_timeline([replace(s, raw_meta={}) for s in snaps])
    assert unknown["frames"] and all(n["status"] == "pending" for n in unknown["nodes"])


def test_timeline_skips_unchanged_frames_and_marks_missing():
    snaps = _series()[-13:]
    quiet = replace(snaps[3], fetched_at=(parse_fetched_at(snaps[3].fetched_at) + timedelta(seconds=20)).isoformat())
    series = seal_tail(snaps[:4] + [quiet] + snaps[4:])
    timeline = fund_timeline(series)
    assert timeline["frames"] == [s.fetched_at for s in snaps]
    nodes = _nodes(timeline)
    assert nodes["T30"]["status"] == nodes["T15"]["status"] == "missing"
    assert nodes["T10"]["status"] == "ready"
    assert fund_timeline([])["frames"] == []


def test_replay_detail_ends_on_selected_frame():
    snaps = _series()
    extra = replace(snaps[10], fetched_at=(parse_fetched_at(snaps[10].fetched_at) + timedelta(seconds=30)).isoformat())
    detail = build_fund_horse(snaps[:11] + [extra] + snaps[11:], "1", at=snaps[10].fetched_at)
    assert detail["intervals"][-1]["fetched_at"] == snaps[10].fetched_at


def test_replay_detail_starts_at_baseline_like_sealed():
    snaps = _dense_series(minutes_before=40, count=60, step_sec=30)
    first = parse_fetched_at(snaps[0].fetched_at)
    early = [replace(snaps[0], fetched_at=(first - timedelta(days=1, minutes=-i)).isoformat(),
                     win={"1": 999.0, "2": 5.0, "3": 8.0}, pool={"WIN": 5000.0, "PLA": 5000.0}) for i in range(3)]
    series = seal_tail(early + snaps)
    sealed = [r["fetched_at"] for r in build_fund_horse(series, "1")["intervals"]]
    at = snaps[45].fetched_at
    board = build_fund_board(series, at=at, with_timeline=False)
    rows = build_fund_horse(series, "1", at=at)["intervals"]
    times = [r["fetched_at"] for r in rows]
    assert times[0] == board["baseline_at"] == sealed[0] and times[-1] == at
    assert times[:-1] == sealed[: len(times) - 1]
    row = next(r for r in board["rows"] if r["horse"] == "1")
    assert (rows[-1]["odds_win"], rows[-1]["odds_pla"]) == (row["odds_win"], row["odds_pla"])
    for key in ("win", "pla", "combined"):
        assert rows[-1][key]["money"] == row[key]["money"]


def test_draw_falls_back_to_result_form():
    from cashflow.horse_cards import horse_card

    assert horse_card("1", form={"draw": "10"}, rank=None)["draw"] == "10"
    assert horse_card("1", form={"draw": "10"}, rank={"draw": "4"})["draw"] == "4"
