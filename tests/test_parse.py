from datetime import datetime

from cashflow.parse import (
    HKT,
    odds_are_usable,
    parse_helper_schedule,
    parse_helper_title,
    parse_odds_response,
    parse_rank_lifecycle,
    parse_timely,
)


def test_parse_raw_odds_fixture(load_fixture):
    raw = load_fixture("j18-live-calc-odds-raw-scene1.json")
    snap = parse_odds_response(raw)
    assert snap.scene_num == 1
    assert snap.date_id == 571
    assert snap.win["2"] == 3.7
    assert snap.pool["WIN"] == 9211653
    assert "PLA" in snap.pool


def test_parse_rank_sample(load_fixture):
    # rank sample is flattened (no data wrapper)
    rank = load_fixture("j18-live-rank-sample.json")
    info = parse_rank_lifecycle(rank)
    assert info["scene_status"] == 2
    assert info["time_bar"]["4"] == 1
    assert info["time_bar"]["start"] == 1


def test_parse_timely_nested(load_fixture):
    retest = load_fixture("j18-live-retest-2-sample.json")
    timely = parse_timely({"data": {"data": retest["meta"]["timely"]}})
    assert timely["running_status"] == 1
    assert timely["focus_scene"] == 4
    assert timely["focus_type"] == 5
    assert timely["result_scene"] == 3


def test_parse_timely_idle_lists_and_running_times():
    timely = parse_timely(
        {
            "data": {
                "data": {
                    "running_status": 0,
                    "date_id": 572,
                    "date_val": "2026-12-20",
                    "scene_count": 11,
                    "scene_status": [],
                    "scene_result": [],
                    "first_running_time": 1797741000,
                    "last_running_time": 1797760200,
                }
            }
        }
    )
    assert timely["running_status"] == 0
    assert timely["date_id"] == 572
    assert timely["focus_scene"] is None
    assert timely["result_scene"] is None
    assert timely["first_running_time"] == 1797741000
    assert timely["last_running_time"] == 1797760200


def test_odds_are_usable_requires_win_pla_pool_and_date(load_fixture):
    snap = parse_odds_response(load_fixture("j18-live-calc-odds-raw-scene1.json"))
    assert odds_are_usable(snap, date_id=571) is True
    assert odds_are_usable(snap, date_id=572) is False
    empty = parse_odds_response(
        {
            "data": {
                "date_id": 571,
                "scene_num": 1,
                "win": {},
                "pla": {},
                "pool": {},
            }
        }
    )
    assert odds_are_usable(empty, date_id=571) is False


def test_parse_helper_title_happy_valley():
    post = parse_helper_title("2026年12月16日 18:40 跑馬地 草地 第一場 2200米")
    assert post == datetime(2026, 12, 16, 18, 40, tzinfo=HKT)


def test_parse_helper_title_sha_tin():
    post = parse_helper_title("2026年12月13日 12:25 沙田 草地 第一場 1200米")
    assert post == datetime(2026, 12, 13, 12, 25, tzinfo=HKT)


def test_parse_helper_title_invalid():
    assert parse_helper_title(None) is None
    assert parse_helper_title("") is None
    assert parse_helper_title("no date here") is None


def test_parse_helper_schedule(load_fixture):
    raw = load_fixture("j18-helper-titles.json")
    sched = parse_helper_schedule(raw)
    assert sched[1] == datetime(2026, 12, 16, 18, 40, tzinfo=HKT)
    assert sched[2].hour == 19 and sched[2].minute == 15
    assert sched[5].hour == 20 and sched[5].minute == 40
