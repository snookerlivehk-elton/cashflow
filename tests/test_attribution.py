from cashflow.attribution import attribute_win_delta, implied_shares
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
