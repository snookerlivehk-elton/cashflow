"""Display-only funds table scores."""

from __future__ import annotations

from dataclasses import replace

from conftest import seal_tail
from test_candidates import _series

from cashflow.combo_store import ComboStore, default_combo_dir
from cashflow.fund_board import (
    SCORE_DIVISOR,
    build_fund_board,
    build_fund_horse,
    format_fund_score,
    minute_snapshots,
    money_to_score,
)
from cashflow.attribution import implied_investments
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
    assert SCORING_VERSION == 4


def test_fund_board_excludes_999_without_writing_zero():
    snaps = _series()
    last = snaps[-1]
    snaps[-1] = replace(
        last,
        win={**last.win, "3": 999.0},
        pla={**last.pla, "2": 999.0},
    )
    snaps = seal_tail(snaps)
    now = snaps[-1]
    out = build_fund_board(snaps)
    by_horse = {row["horse"]: row for row in out["rows"]}
    assert "3" not in by_horse
    assert now.win["3"] == 999.0
    assert now.pla["2"] == 999.0
    assert by_horse["2"]["odds_pla"] == 999.0
    assert by_horse["2"]["pla"] is None
    assert by_horse["2"]["win"]["money"] > 0
    win_money = implied_investments(now.win, now.pool_win)
    pla_money = implied_investments(now.pla, now.pool_pla)
    assert "3" not in win_money
    assert "2" not in pla_money
    assert abs(sum(win_money.values()) - now.pool_win) < 1e-6
    listed_win = sum(row["win"]["money"] for row in out["rows"])
    assert abs(listed_win - now.pool_win) < 1e-6
    assert by_horse["1"]["combined"]["money"] == (
        by_horse["1"]["win"]["money"] + by_horse["1"]["pla"]["money"]
    )
    assert by_horse["2"]["combined"]["money"] == by_horse["2"]["win"]["money"]
    assert SCORING_VERSION == 4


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


def test_fly_and_chase_use_existing_boards():
    snaps = _series()
    # Shorten horse 2 and widen horse 1 place gap versus the first usable frame.
    last = snaps[-1]
    snaps[-1] = replace(
        last,
        win={"1": 3.1, "2": 3.2, "3": 8.0},
        pla={"1": 1.2, "2": 2.5, "3": 4.0},
        pool={"WIN": last.pool_win + 80_000, "PLA": last.pool_pla + 80_000},
    )
    out = build_fund_board(snaps)
    by_horse = {row["horse"]: row for row in out["rows"]}
    assert by_horse["2"]["fly"] is True
    assert by_horse["1"]["chase"] is True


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
        PAGE_HTML.find("const slider = box.querySelector('[data-fund-replay]')")
        : PAGE_HTML.find("function fundDetailScore")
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
