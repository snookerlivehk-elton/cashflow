from cashflow.parse import parse_odds_response, parse_rank_lifecycle, parse_timely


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
