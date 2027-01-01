from cashflow.attribution import (
    allocate_interval_from_floor,
    attribute_pla_delta,
    attribute_win_delta,
    attribute_win_side_delta,
    implied_investments,
    implied_shares,
    priced_interval_deltas,
)
from cashflow.models import OddsSnapshot
from cashflow.parse import snapshot_from_flat


def _snap(d: dict) -> OddsSnapshot:
    return OddsSnapshot.from_dict(d)


def test_implied_shares_sum_to_one():
    shares = implied_shares({"1": 2.0, "2": 4.0})
    assert abs(sum(shares.values()) - 1.0) < 1e-9
    assert abs(shares["1"] - 2 / 3) < 1e-9


def test_retest2_scene5_inflow(load_fixture):
    retest = load_fixture("j18-live-retest-2-sample.json")
    s5 = retest["scene5"]
    t1 = snapshot_from_flat(
        fetched_at=retest["meta"]["test_window"]["t1"],
        scene_num=5,
        date_id=571,
        win=s5["t1"]["win"],
        pla=s5["t1"]["pla"],
        pool=s5["t1"]["pool"],
        scene_status=1,
        lifecycle="LATE",
    )
    t2 = snapshot_from_flat(
        fetched_at=retest["meta"]["test_window"]["t2"],
        scene_num=5,
        date_id=571,
        win=s5["t2"]["win"],
        pla=s5["t2"]["pla"],
        pool=s5["t2"]["pool"],
        scene_status=1,
        lifecycle="LATE",
    )
    delta = attribute_win_delta(t1, t2)
    assert delta is not None
    assert abs(delta.delta_pool - 33210) < 1.0
    by_horse = {h.horse: h for h in delta.horses}
    # Only horse 1 shortened (9.9→9.8); must show positive inflow
    assert by_horse["1"].delta_investment_est > 0
    assert by_horse["1"].odds_t1 == 9.9 and by_horse["1"].odds_t2 == 9.8
    # Share of ΔP for the shortened horse exceeds static-odds baseline roughly
    assert by_horse["1"].share_of_delta_pool is not None
    assert by_horse["1"].share_of_delta_pool > 0.1
    # Consistency: sum ΔI ≈ ΔP
    assert abs(delta.consistency_error or 0) < 1.0


def test_odds_lag_flag(load_fixture):
    syn = load_fixture("synthetic-attribution.json")["odds_lag"]
    delta = attribute_win_delta(_snap(syn["t1"]), _snap(syn["t2"]))
    assert delta is not None
    assert "odds_lag" in delta.flags
    assert "at_post" in delta.flags


def test_field_changed_flag(load_fixture):
    syn = load_fixture("synthetic-attribution.json")["field_changed"]
    delta = attribute_win_delta(_snap(syn["t1"]), _snap(syn["t2"]))
    assert delta is not None
    assert "field_changed" in delta.flags
    assert set(h.horse for h in delta.horses) == {"1", "2"}


def test_unchanged_returns_none(load_fixture):
    syn = load_fixture("synthetic-attribution.json")["normal_inflow"]
    t1 = _snap(syn["t1"])
    t2 = OddsSnapshot.from_dict({**syn["t1"], "fetched_at": "2026-12-16T20:17:20+08:00"})
    assert attribute_win_delta(t1, t2) is None


def test_normal_inflow_shortener_positive(load_fixture):
    syn = load_fixture("synthetic-attribution.json")["normal_inflow"]
    delta = attribute_win_delta(_snap(syn["t1"]), _snap(syn["t2"]))
    assert delta is not None
    by_horse = {h.horse: h for h in delta.horses}
    assert by_horse["1"].delta_investment_est > 0
    # Favorite with unchanged odds still absorbs pool growth; shortener is not
    # always #1 in absolute ΔI — assert relative edge vs a static longshot.
    assert by_horse["1"].delta_investment_est > by_horse["3"].delta_investment_est


def _win_snap(fetched_at: str, pool: float, win: dict[str, float]) -> OddsSnapshot:
    return OddsSnapshot.from_dict(
        {
            "fetched_at": fetched_at,
            "date_id": 571,
            "scene_num": 1,
            "win": win,
            "pla": {},
            "pool": {"WIN": pool},
            "scene_status": 1,
            "lifecycle": "LATE",
            "time_bar": {},
            "stagnant_win_frames": 0,
        }
    )


def test_no_negative_delta_keeps_holding_difference():
    t1 = _win_snap("2026-12-16T20:00:00+08:00", 1_000_000, {"1": 2.0, "2": 4.0})
    t2 = _win_snap("2026-12-16T20:00:10+08:00", 1_200_000, {"1": 2.0, "2": 4.0})
    delta = attribute_win_delta(t1, t2, skip_unchanged=False)
    assert delta is not None
    before = implied_investments(t1.win, t1.pool_win)
    after = implied_investments(t2.win, t2.pool_win)
    for horse in delta.horses:
        raw = after[horse.horse] - before[horse.horse]
        assert raw > 0
        assert abs(horse.delta_investment_est - raw) < 1e-6
        assert abs(horse.investment_t2 - after[horse.horse]) < 1e-6


def test_negative_delta_uses_lowest_horse_as_baseline():
    t1 = _win_snap(
        "2026-12-16T20:00:00+08:00",
        1_000_000,
        {"1": 3.0, "2": 5.0, "3": 12.0},
    )
    t2 = _win_snap(
        "2026-12-16T20:00:10+08:00",
        1_100_000,
        {"1": 3.4, "2": 5.6, "3": 6.0},
    )
    before = implied_investments(t1.win, t1.pool_win)
    after = implied_investments(t2.win, t2.pool_win)
    raw = {horse: after[horse] - before[horse] for horse in before}
    assert min(raw.values()) < 0
    assert abs(sum(raw.values()) - 100_000) < 1e-6

    delta = attribute_win_delta(t1, t2, skip_unchanged=False)
    assert delta is not None
    by_horse = {horse.horse: horse for horse in delta.horses}
    amounts = {horse: by_horse[horse].delta_investment_est for horse in by_horse}

    assert all(amount >= -1e-9 for amount in amounts.values())
    assert abs(sum(amounts.values()) - delta.delta_pool) < 1e-6
    assert abs(delta.consistency_error or 0) < 1e-6

    floor_horse = min(raw, key=raw.get)
    assert abs(amounts[floor_horse]) < 1e-6
    weights = {horse: raw[horse] - raw[floor_horse] for horse in raw}
    weight_sum = sum(weights.values())
    for horse, weight in weights.items():
        expected = delta.delta_pool * weight / weight_sum
        assert abs(amounts[horse] - expected) < 1e-6

    # 當刻持份不是區間差額，分配後仍是本幀估算持份。
    for horse in delta.horses:
        assert abs(horse.investment_t1 - before[horse.horse]) < 1e-6
        assert abs(horse.investment_t2 - after[horse.horse]) < 1e-6


def test_allocate_interval_from_floor_leaves_non_negative_raw():
    raw = {"1": 40_000.0, "2": 10_000.0, "3": 0.0}
    assert allocate_interval_from_floor(raw, 50_000.0) == raw


def test_confirmed_two_horse_example_allocates_pool_delta():
    t1 = _win_snap("2026-12-16T20:00:00+08:00", 1_000_000, {"1": 2.5, "2": 12.0})
    t2 = _win_snap("2026-12-16T20:00:10+08:00", 1_025_000, {"1": 3.0, "2": 10.0})
    before = implied_investments(t1.win, t1.pool_win)
    after = implied_investments(t2.win, t2.pool_win)
    raw = {horse: after[horse] - before[horse] for horse in before}
    assert abs(raw["1"] - (-39_124.67)) < 1.0
    assert abs(raw["2"] - 64_124.67) < 1.0

    delta = attribute_win_delta(t1, t2, skip_unchanged=False)
    assert delta is not None
    by_horse = {horse.horse: horse.delta_investment_est for horse in delta.horses}
    assert abs(by_horse["1"]) < 1e-6
    assert abs(by_horse["2"] - 25_000) < 1e-6
    assert abs(sum(by_horse.values()) - 25_000) < 1e-6
    assert all(horse.investment_t2 == after[horse.horse] for horse in delta.horses)


def test_implied_shares_exclude_999_and_do_not_invent_zero():
    odds = {"1": 2.0, "2": 4.0, "3": 999.0}
    shares = implied_shares(odds)
    assert set(shares) == {"1", "2"}
    assert "3" not in shares
    assert abs(sum(shares.values()) - 1.0) < 1e-9
    assert abs(shares["1"] - 2 / 3) < 1e-9
    money = implied_investments(odds, 1_000_000)
    assert "3" not in money
    assert abs(sum(money.values()) - 1_000_000) < 1e-6
    # Treating 999 as a real price would give horse 3 a tiny invented share.
    naive = 1 / 999
    naive_total = 1 / 2 + 1 / 4 + naive
    assert naive / naive_total > 0


def test_parse_keeps_raw_999(load_fixture):
    from cashflow.parse import parse_odds_response

    raw = load_fixture("j18-live-calc-odds-raw-scene1.json")
    data = raw["data"] if isinstance(raw.get("data"), dict) else raw
    data = {**data, "win": {**data["win"], "99": 999}, "pla": {**data.get("pla", {}), "99": {"value": 999}}}
    snap = parse_odds_response({"data": data} if "data" in raw else data)
    assert snap.win["99"] == 999.0
    assert snap.pla["99"] == 999.0
    assert implied_shares(snap.win).get("99") is None


def test_win_pla_and_win_side_exclude_999_from_interval():
    t1 = OddsSnapshot.from_dict(
        {
            "fetched_at": "2026-12-16T20:00:00+08:00",
            "date_id": 571,
            "scene_num": 1,
            "win": {"1": 2.0, "2": 4.0, "3": 999.0},
            "pla": {"1": 1.5, "2": 2.5, "3": 999.0},
            "pool": {"WIN": 1_000_000, "PLA": 400_000, "DBL": 200_000},
            "scene_status": 1,
            "lifecycle": "LATE",
        }
    )
    t2 = OddsSnapshot.from_dict(
        {
            "fetched_at": "2026-12-16T20:00:10+08:00",
            "date_id": 571,
            "scene_num": 1,
            "win": {"1": 2.0, "2": 4.0, "3": 999.0},
            "pla": {"1": 1.5, "2": 2.5, "3": 999.0},
            "pool": {"WIN": 1_100_000, "PLA": 440_000, "DBL": 220_000},
            "scene_status": 1,
            "lifecycle": "LATE",
        }
    )
    assert t1.win["3"] == 999.0 and t2.pla["3"] == 999.0
    win = attribute_win_delta(t1, t2, skip_unchanged=False)
    pla = attribute_pla_delta(t1, t2, skip_unchanged=False)
    side = attribute_win_side_delta(t1, t2, skip_unchanged=False)
    assert win is not None and pla is not None and side is not None
    assert {h.horse for h in win.horses} == {"1", "2"}
    assert {h.horse for h in pla.horses} == {"1", "2"}
    assert {h.horse for h in side.horses} == {"1", "2"}
    assert abs(sum(h.delta_investment_est for h in win.horses) - 100_000) < 1e-6
    assert abs(sum(h.delta_investment_est for h in pla.horses) - 40_000) < 1e-6
    assert abs(sum(h.delta_investment_est for h in side.horses) - 120_000) < 1e-6
    for delta in (win, pla, side):
        for horse in delta.horses:
            assert horse.investment_t1 > 0
            assert horse.investment_t2 > 0
            assert horse.odds_t1 != 999.0
            assert horse.odds_t2 != 999.0


def test_leaving_999_does_not_write_previous_holding_as_zero():
    t1 = _win_snap("2026-12-16T20:00:00+08:00", 1_000_000, {"1": 3.0, "2": 8.0, "3": 999.0})
    t2 = _win_snap("2026-12-16T20:00:10+08:00", 1_050_000, {"1": 3.0, "2": 8.0, "3": 40.0})
    before = implied_investments(t1.win, t1.pool_win)
    after = implied_investments(t2.win, t2.pool_win)
    assert "3" not in before
    assert "3" in after
    assert t1.win["3"] == 999.0
    delta = attribute_win_delta(t1, t2, skip_unchanged=False)
    assert delta is not None
    by_horse = {h.horse: h for h in delta.horses}
    assert "3" not in by_horse
    assert set(by_horse) == {"1", "2"}
    allocated = priced_interval_deltas(before, after, 50_000)
    assert "3" not in allocated
    assert allocated == {h: by_horse[h].delta_investment_est for h in by_horse}


def test_negative_delta_floor_ignores_999():
    t1 = _win_snap(
        "2026-12-16T20:00:00+08:00",
        1_000_000,
        {"1": 3.0, "2": 5.0, "3": 12.0, "4": 999.0},
    )
    t2 = _win_snap(
        "2026-12-16T20:00:10+08:00",
        1_100_000,
        {"1": 3.4, "2": 5.6, "3": 6.0, "4": 999.0},
    )
    before = implied_investments(t1.win, t1.pool_win)
    after = implied_investments(t2.win, t2.pool_win)
    assert "4" not in before and "4" not in after
    raw = {horse: after[horse] - before[horse] for horse in before}
    assert min(raw.values()) < 0
    delta = attribute_win_delta(t1, t2, skip_unchanged=False)
    assert delta is not None
    amounts = {h.horse: h.delta_investment_est for h in delta.horses}
    assert "4" not in amounts
    assert all(amount >= -1e-9 for amount in amounts.values())
    assert abs(sum(amounts.values()) - delta.delta_pool) < 1e-6
    floor_horse = min(raw, key=raw.get)
    assert abs(amounts[floor_horse]) < 1e-6
