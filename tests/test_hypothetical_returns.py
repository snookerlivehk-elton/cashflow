"""Hypothetical returns settle official $10 dividends from frozen ranks."""

from __future__ import annotations

from conftest import seal_tail, settle_day

from cashflow.hypothetical_returns import (
    UNIT_STAKE,
    add_settle,
    empty_bucket,
    evaluate_hypothetical_returns,
    finalize_bucket,
    parse_race_date,
    quinella_picks,
    settle_and_store_meeting,
    settle_pool_bet,
    win_place_picks,
)
from cashflow.models import OddsSnapshot
from cashflow.result_store import ResultStore
from cashflow.return_store import ReturnStore
from cashflow.store import JsonlSnapshotStore


def test_parse_race_date_accepts_iso_and_compact():
    assert parse_race_date("2026-12-20").isoformat() == "2026-12-20"
    assert parse_race_date("20261220").isoformat() == "2026-12-20"
    assert parse_race_date("2026/12/20").isoformat() == "2026-12-20"
    assert parse_race_date("not-a-date") is None


def test_win_place_and_quinella_ticket_counts():
    assert win_place_picks(["13", "7", "2"]) == ["13", "7"]
    assert win_place_picks(["13"]) == ["13"]
    assert quinella_picks(["13", "7", "2"]) == ["7,13", "2,13", "2,7"]
    assert quinella_picks(["13", "7"]) == ["7,13"]
    assert quinella_picks(["13"]) == []


def test_place_adds_both_winning_tickets():
    payouts = {"13": 18.0, "7": 42.5, "2": 10.0}
    settled = settle_pool_bet(["13", "7", "2"], "PLACE", payouts)
    assert settled is not None
    assert settled["cost"] == 20.0
    assert settled["payout"] == 60.5
    assert settled["net"] == 40.5
    assert settled["hits"] == 2


def test_quinella_place_three_hits():
    payouts = {"7,13": 148.0, "2,13": 106.5, "2,7": 171.0}
    settled = settle_pool_bet(["13", "7", "2"], "QUINELLA PLACE", payouts)
    assert settled is not None
    assert settled["cost"] == 30.0
    assert settled["payout"] == 425.5
    assert settled["hits"] == 3


def test_miss_pays_zero_and_missing_pool_skips():
    miss = settle_pool_bet(["13", "7"], "WIN", {"1": 50.0})
    assert miss is not None
    assert miss["payout"] == 0.0
    assert miss["net"] == -20.0
    assert miss["hits"] == 0
    assert settle_pool_bet(["13", "7"], "WIN", None) is None
    assert settle_pool_bet(["13", "7"], "WIN", {}) is None


def test_combo_order_does_not_matter():
    settled = settle_pool_bet(["13", "7", "2"], "QUINELLA", {"7,13": 80.0})
    assert settled is not None
    assert settled["payout"] == 80.0
    assert settled["hits"] == 1


def test_short_field_uses_actual_ticket_count():
    settled = settle_pool_bet(["9"], "WIN", {"9": 23.0})
    assert settled is not None
    assert settled["n_bets"] == 1
    assert settled["cost"] == UNIT_STAKE
    assert settled["payout"] == 23.0


def test_aggregate_return_rate_is_total_net_over_total_cost():
    bucket = empty_bucket()
    add_settle(bucket, settle_pool_bet(["1", "2"], "WIN", {"1": 40.0}))
    add_settle(bucket, settle_pool_bet(["3", "4"], "WIN", {"9": 10.0}))
    finalize_bucket(bucket)
    assert bucket["cost"] == 40.0
    assert bucket["payout"] == 40.0
    assert bucket["net"] == 0.0
    assert bucket["return_rate"] == 0.0
    assert bucket["hits"] == 1
    assert bucket["n_races"] == 2


def test_miss_races_still_count_cost_and_can_make_rate_negative():
    bucket = empty_bucket()
    hit = settle_pool_bet(["1", "2"], "WIN", {"1": 50.0})
    miss = settle_pool_bet(["3", "4"], "WIN", {"9": 10.0})
    assert miss is not None
    assert miss["payout"] == 0.0
    assert miss["cost"] == 20.0
    add_settle(bucket, hit)
    add_settle(bucket, miss)
    finalize_bucket(bucket)
    assert bucket["n_races"] == 2
    assert bucket["cost"] == 40.0
    assert bucket["payout"] == 50.0
    assert bucket["net"] == 10.0
    # If the miss cost were dropped, cost would be 20 and rate would be 150%.
    assert bucket["return_rate"] == 10.0 / 40.0

    all_miss = empty_bucket()
    add_settle(all_miss, miss)
    finalize_bucket(all_miss)
    assert all_miss["cost"] == 20.0
    assert all_miss["payout"] == 0.0
    assert all_miss["net"] == -20.0
    assert all_miss["return_rate"] == -1.0


def _snap(ts: str, *, sealed: bool = False, win=None, pla=None, pool_win=1000.0):
    horses = win or {"1": 5.0, "2": 6.0, "3": 8.0, "4": 10.0}
    return OddsSnapshot(
        fetched_at=ts,
        date_id=573,
        scene_num=1,
        win=horses,
        pla=pla or {h: max(1.2, v / 2) for h, v in horses.items()},
        pool={"WIN": pool_win, "PLA": pool_win * 0.6},
        lifecycle="SEALED" if sealed else "LATE",
        scene_status=5 if sealed else 1,
    )


def test_unsealed_or_missing_results_are_unsettled(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.append(_snap("2026-12-23T18:00:00+08:00", pool_win=1000))
    store.append(_snap("2026-12-23T18:00:20+08:00", pool_win=2000, win={"1": 4.0, "2": 6.0, "3": 8.0, "4": 10.0}))
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=573, fetch=False
    )
    assert "模擬投注回報" in payload["hint_zh"]
    assert "假設投注" not in payload["hint_zh"]
    assert "封盤" in payload["hint_zh"]
    assert payload["n_unsettled"] == 1
    assert payload["unsettled"][0]["status_zh"] == "未結算"
    assert all(row["n_races"] == 0 for row in payload["rows"])
    assert returns.load(573) is None

    store.append(
        _snap(
            "2026-12-23T18:40:00+08:00",
            sealed=True,
            pool_win=2000,
            win={"1": 4.0, "2": 6.0, "3": 8.0, "4": 10.0},
        )
    )
    store.extend(seal_tail(store.load_scene(1))[-2:])
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=573, fetch=False
    )
    assert payload["n_unsettled"] == 1
    results.save(
        573,
        {
            "date_id": 573,
            "race_date": "2026-12-23",
            "venue_zh": "跑馬地",
            "status": "ok",
            "races": {
                "1": {
                    "scene_num": 1,
                    "finish": [{"place": 1, "horse": "1"}],
                    "payouts": {
                        "WIN": [{"combo": "1", "amount": 40.0}],
                    },
                    "settled": True,
                }
            },
        },
    )
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=573, fetch=False
    )
    assert payload["n_unsettled"] == 1
    settle_day(store, results, returns, 573)
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=573, fetch=False
    )
    assert payload["n_unsettled"] == 0
    assert payload["source"] == "stored_returns"
    latest = next(row for row in payload["rows"] if row["board"] == "latest_interval")
    assert latest["n_valid"] == 1
    assert latest["n_races"] == 1
    assert latest["cost"] == 20.0
    assert {row["board_zh"] for row in payload["rows"]} == {
        "區間資金指數",
        "累計名次指數",
        "落飛指數",
        "位置追趕指數",
        "突發流入指數",
        "綜合指數",
    }
    stored = returns.load(573)
    assert stored is not None
    race = stored["races"]["1"]
    assert race["status"] == "settled"
    assert set(race["boards"]) == {
        "latest_interval",
        "rank_points",
        "odds_shorten",
        "pla_catchup",
        "burst_count",
        "consensus",
    }
    consensus = next(row for row in payload["rows"] if row["board"] == "consensus")
    assert consensus["board_zh"] == "綜合指數"
    assert set(race["boards"]["latest_interval"]["pools"]) == {
        "WIN",
        "PLACE",
        "QUINELLA",
        "QUINELLA PLACE",
    }

    # Refresh after snapshots and official results disappear must keep the settlement.
    store.path.write_text("", encoding="utf-8")
    store._by_scene.clear()
    store._date_ids.clear()
    store._offset = 0
    results.path_for(573).unlink()
    again = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=573, fetch=False
    )
    assert again["n_unsettled"] == 0
    latest_again = next(row for row in again["rows"] if row["board"] == "latest_interval")
    assert latest_again["cost"] == latest["cost"]
    assert latest_again["payout"] == latest["payout"]
    assert latest_again["n_races"] == 1


def _scene_snap(scene: int, ts: str, *, sealed: bool, pool_win: float, win: dict):
    return OddsSnapshot(
        fetched_at=ts,
        date_id=572,
        scene_num=scene,
        win=win,
        pla={h: max(1.2, v / 2) for h, v in win.items()},
        pool={"WIN": pool_win, "PLA": pool_win * 0.6},
        lifecycle="SEALED" if sealed else "LATE",
        scene_status=5 if sealed else 1,
    )


def test_stored_history_counts_miss_race_cost(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    win_a = {"1": 5.0, "2": 6.0, "3": 8.0}
    win_b = {"1": 4.2, "2": 6.1, "3": 8.2}
    for scene in (1, 2):
        store.append(_scene_snap(scene, "2026-12-20T12:00:00+08:00", sealed=False, pool_win=1000, win=win_a))
        store.append(_scene_snap(scene, "2026-12-20T12:00:20+08:00", sealed=False, pool_win=1800, win=win_b))
        store.append(_scene_snap(scene, "2026-12-20T12:30:00+08:00", sealed=True, pool_win=1800, win=win_b))
        store.extend(seal_tail(store.load_scene(scene))[-2:])
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    results.save(
        572,
        {
            "date_id": 572,
            "race_date": "2026-12-20",
            "venue_zh": "沙田",
            "status": "ok",
            "races": {
                "1": {
                    "scene_num": 1,
                    "finish": [{"place": 1, "horse": "1"}],
                    "payouts": {"WIN": [{"combo": "1", "amount": 50.0}]},
                    "settled": True,
                },
                "2": {
                    "scene_num": 2,
                    "finish": [{"place": 1, "horse": "9"}],
                    "payouts": {"WIN": [{"combo": "9", "amount": 80.0}]},
                    "settled": True,
                },
            },
        },
    )
    settle_day(store, results, returns, 572)
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=572, fetch=False
    )
    latest = next(row for row in payload["rows"] if row["board"] == "latest_interval")
    stored = returns.load(572)
    race1 = stored["races"]["1"]["boards"]["latest_interval"]["pools"]["WIN"]
    race2 = stored["races"]["2"]["boards"]["latest_interval"]["pools"]["WIN"]
    assert race1["status"] == "settled"
    assert race2["status"] == "settled"
    assert race2["hits"] == 0
    assert race2["payout"] == 0.0
    assert race2["cost"] == 20.0
    assert latest["n_races"] == 2
    assert latest["cost"] == race1["cost"] + race2["cost"]
    assert latest["payout"] == race1["payout"] + race2["payout"]
    assert latest["net"] == latest["payout"] - latest["cost"]
    assert latest["return_rate"] == latest["net"] / latest["cost"]
    # Scene 2 missed, so cost is two races, not only the hitting race.
    assert latest["cost"] == 40.0
    assert latest["n_races"] != latest["hits"]


def test_date_range_keeps_period_cumulative_rate(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    for date_id, race_date, win_amount in (
        (572, "2026-12-20", 50.0),
        (573, "2026-12-23", 0.0),
    ):
        store.append(
            OddsSnapshot(
                fetched_at=race_date + "T12:00:00+08:00",
                date_id=date_id,
                scene_num=1,
                win={"1": 5.0, "2": 6.0, "3": 8.0},
                pla={"1": 2.0, "2": 2.2, "3": 2.4},
                pool={"WIN": 1000, "PLA": 600},
                lifecycle="LATE",
                scene_status=1,
            )
        )
        store.append(
            OddsSnapshot(
                fetched_at=race_date + "T12:00:20+08:00",
                date_id=date_id,
                scene_num=1,
                win={"1": 4.2, "2": 6.1, "3": 8.2},
                pla={"1": 1.8, "2": 2.3, "3": 2.5},
                pool={"WIN": 1800, "PLA": 900},
                lifecycle="SEALED",
                scene_status=5,
            )
        )
        store.extend(seal_tail(store.load_scene(1, date_id=date_id))[-2:])
        payouts = {"WIN": [{"combo": "1", "amount": win_amount}]} if win_amount else {
            "WIN": [{"combo": "9", "amount": 80.0}]
        }
        results.save(
            date_id,
            {
                "date_id": date_id,
                "race_date": race_date,
                "venue_zh": "沙田",
                "status": "ok",
                "races": {
                    "1": {
                        "scene_num": 1,
                        "finish": [{"place": 1, "horse": "1"}],
                        "payouts": payouts,
                        "settled": True,
                    }
                },
            },
        )
        settle_day(store, results, returns, date_id)
    only_first = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_from="2026-12-20",
        date_to="2026-12-20",
        fetch=False,
    )
    both = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_from="2026-12-20",
        date_to="2026-12-23",
        fetch=False,
    )
    first = next(row for row in only_first["rows"] if row["board"] == "latest_interval")
    period = next(row for row in both["rows"] if row["board"] == "latest_interval")
    assert only_first["date_ids"] == [572]
    assert both["available_dates"] == ["2026-12-20", "2026-12-23"]
    assert first["n_races"] == 1
    assert period["n_races"] == 2
    assert period["cost"] == 40.0
    assert period["net"] == period["payout"] - period["cost"]
    assert period["return_rate"] == period["net"] / period["cost"]
    # The second day missed, so its cost stays in the period total.
    assert period["cost"] > first["cost"]
    compact = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_from="20261220",
        date_to="20261220",
        fetch=False,
    )
    assert compact["date_from"] == "2026-12-20"
    assert compact["date_to"] == "2026-12-20"
    assert compact["date_ids"] == [572]


def _day_snap(
    date_id: int,
    scene: int,
    ts: str,
    *,
    sealed: bool,
    pool_win: float,
    win: dict,
):
    return OddsSnapshot(
        fetched_at=ts,
        date_id=date_id,
        scene_num=scene,
        win=win,
        pla={h: max(1.2, v / 2) for h, v in win.items()},
        pool={"WIN": pool_win, "PLA": pool_win * 0.6},
        lifecycle="SEALED" if sealed else "LATE",
        scene_status=5 if sealed else 1,
    )


def _official_race(scene: int, horse: str, amount: float) -> dict:
    return {
        "scene_num": scene,
        "finish": [{"place": 1, "horse": horse}],
        "payouts": {"WIN": [{"combo": horse, "amount": amount}]},
        "settled": True,
    }


def _seed_two_sealed_races(store: JsonlSnapshotStore, date_id: int) -> None:
    win_a = {"1": 5.0, "2": 6.0, "3": 8.0}
    win_b = {"1": 4.2, "2": 6.1, "3": 8.2}
    for scene in (1, 2):
        store.append(
            _day_snap(
                date_id,
                scene,
                "2026-12-26T12:00:00+08:00",
                sealed=False,
                pool_win=1000,
                win=win_a,
            )
        )
        store.append(
            _day_snap(
                date_id,
                scene,
                "2026-12-26T12:00:20+08:00",
                sealed=False,
                pool_win=1800,
                win=win_b,
            )
        )
        store.append(
            _day_snap(
                date_id,
                scene,
                "2026-12-26T12:30:00+08:00",
                sealed=True,
                pool_win=1800,
                win=win_b,
            )
        )
        store.extend(seal_tail(store.load_scene(scene, date_id=date_id))[-2:])


def test_partial_stored_results_refetch_and_settle_new_races(tmp_path, monkeypatch):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed_two_sealed_races(store, 574)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    results.save(
        574,
        {
            "date_id": 574,
            "race_date": "2026-12-26",
            "venue_zh": "沙田",
            "status": "ok",
            "fetched_at": "2026-12-26T13:04:01+08:00",
            "races": {"1": _official_race(1, "1", 40.0)},
        },
    )
    settle_and_store_meeting(store, results, returns, 574, fetch=False)
    first = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=574, fetch=False
    )
    assert first["n_unsettled"] == 1
    race1_before = returns.load(574)["races"]["1"]
    assert race1_before["status"] == "settled"

    calls: list[object] = []

    def fake_fetch(race_date):
        calls.append(race_date)
        return {
            "race_date": "2026-12-26",
            "venue_zh": "沙田",
            "source_url": "https://example.test/resultsall",
            "fetched_at": "2026-12-26T18:00:00+08:00",
            "races": {
                "1": _official_race(1, "1", 40.0),
                "2": _official_race(2, "2", 55.0),
            },
            "race_count": 2,
        }

    monkeypatch.setattr(
        "cashflow.hypothetical_returns.fetch_and_parse_meeting", fake_fetch
    )
    page = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=574, fetch=True
    )
    assert calls == []
    assert page["n_unsettled"] == 1
    settle_and_store_meeting(store, results, returns, 574, fetch=True)
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=574, fetch=True
    )
    assert calls
    stored_results = results.load(574)
    assert stored_results is not None
    assert set(stored_results["races"]) == {"1", "2"}
    assert payload["n_unsettled"] == 0
    latest = next(row for row in payload["rows"] if row["board"] == "latest_interval")
    assert latest["n_races"] == 2
    stored_returns = returns.load(574)
    assert stored_returns["races"]["1"]["status"] == "settled"
    assert stored_returns["races"]["2"]["status"] == "settled"
    assert stored_returns["races"]["1"]["settled_at"] == race1_before["settled_at"]
    assert stored_returns["races"]["1"]["boards"] == race1_before["boards"]


def test_complete_stored_results_do_not_refetch(tmp_path, monkeypatch):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed_two_sealed_races(store, 574)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    results.save(
        574,
        {
            "date_id": 574,
            "race_date": "2026-12-26",
            "venue_zh": "沙田",
            "status": "ok",
            "fetched_at": "2026-12-26T18:00:00+08:00",
            "races": {
                "1": _official_race(1, "1", 40.0),
                "2": _official_race(2, "2", 55.0),
            },
        },
    )

    def boom(race_date):
        raise AssertionError(f"complete stored results must not refetch ({race_date})")

    monkeypatch.setattr(
        "cashflow.hypothetical_returns.fetch_and_parse_meeting", boom
    )
    settle_day(store, results, returns, 574)
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=574, fetch=True
    )
    assert payload["n_unsettled"] == 0
    latest = next(row for row in payload["rows"] if row["board"] == "latest_interval")
    assert latest["n_races"] == 2
    stored_results = results.load(574)
    assert stored_results is not None
    assert stored_results["fetched_at"] == "2026-12-26T18:00:00+08:00"


def test_force_refetches_complete_stored_results(tmp_path, monkeypatch):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed_two_sealed_races(store, 574)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    results.save(
        574,
        {
            "date_id": 574,
            "race_date": "2026-12-26",
            "venue_zh": "沙田",
            "status": "ok",
            "fetched_at": "2026-12-26T18:00:00+08:00",
            "races": {
                "1": _official_race(1, "1", 40.0),
                "2": _official_race(2, "2", 55.0),
            },
        },
    )
    calls: list[object] = []

    def fake_fetch(race_date):
        calls.append(race_date)
        return {
            "race_date": "2026-12-26",
            "venue_zh": "沙田",
            "source_url": "https://example.test/resultsall",
            "fetched_at": "2026-12-26T19:00:00+08:00",
            "races": {
                "1": _official_race(1, "1", 40.0),
                "2": _official_race(2, "2", 55.0),
            },
            "race_count": 2,
        }

    monkeypatch.setattr(
        "cashflow.hypothetical_returns.fetch_and_parse_meeting", fake_fetch
    )
    settle_day(store, results, returns, 574)
    page = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_id=574,
        fetch=True,
        force_fetch=True,
    )
    assert calls == []
    assert page["n_unsettled"] == 0
    settle_and_store_meeting(
        store, results, returns, 574, fetch=True, force_fetch=True
    )
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=574, fetch=False
    )
    assert calls
    assert payload["n_unsettled"] == 0
    stored_results = results.load(574)
    assert stored_results is not None
    assert stored_results["fetched_at"] == "2026-12-26T19:00:00+08:00"


def test_settled_returns_resettle_when_seal_anchor_moves(tmp_path):
    from dataclasses import replace

    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed_two_sealed_races(store, 574)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    results.save(574, {"date_id": 574, "race_date": "2026-12-26", "status": "ok",
                       "races": {"1": _official_race(1, "1", 40.0), "2": _official_race(2, "1", 40.0)}})
    settle_day(store, results, returns, 574)
    before = returns.load(574)["races"]["1"]
    assert before["scoring_version"] == 5

    last = store.load_scene(1)[-1]
    moved = replace(last, fetched_at="2026-12-26T12:40:00+08:00", pool={"WIN": 5000.0, "PLA": 3000.0})
    store.extend(seal_tail([moved]))
    evaluate_hypothetical_returns(store, results, returns, date_id=574, fetch=False)
    assert returns.load(574)["races"]["1"]["first_seal_at"] == before["first_seal_at"]
    settle_day(store, results, returns, 574)
    assert returns.load(574)["races"]["1"]["first_seal_at"] == moved.fetched_at


def test_legacy_returns_are_kept_marked_and_filterable(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed_two_sealed_races(store, 574)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    results.save(574, {"date_id": 574, "race_date": "2026-12-26", "status": "ok",
                       "races": {"1": _official_race(1, "1", 40.0), "2": _official_race(2, "1", 40.0)}})
    settle_day(store, results, returns, 574)
    stored = returns.load(574)
    legacy = stored["races"]["1"]
    legacy.pop("scoring_version")
    legacy["first_seal_at"] = "2026-12-26T12:00:00+08:00"
    returns.save(574, stored)

    payload = evaluate_hypothetical_returns(store, results, returns, date_id=574, fetch=False)
    assert returns.load(574)["races"]["1"] == legacy
    assert payload["n_legacy_scoring"] == 1
    assert payload["legacy_scoring"][0]["label_zh"] == "舊版計分"
    assert payload["meetings"][0]["legacy_races"] == 1

    current = evaluate_hypothetical_returns(
        store, results, returns, date_id=574, fetch=False, current_only=True
    )
    latest = next(row for row in current["rows"] if row["board"] == "latest_interval")
    assert latest["n_races"] == 1


def test_page_read_does_not_load_snapshots_or_fetch(tmp_path, monkeypatch):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed_two_sealed_races(store, 574)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    results.save(
        574,
        {
            "date_id": 574,
            "race_date": "2026-12-26",
            "status": "ok",
            "races": {
                "1": _official_race(1, "1", 40.0),
                "2": _official_race(2, "2", 55.0),
            },
        },
    )
    settle_day(store, results, returns, 574)

    def boom(*_args, **_kwargs):
        raise AssertionError("page request must not load snapshots or fetch results")

    monkeypatch.setattr(store, "load_scene", boom)
    monkeypatch.setattr(
        "cashflow.hypothetical_returns.fetch_and_parse_meeting", boom
    )
    payload = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=574, fetch=True
    )
    latest = next(row for row in payload["rows"] if row["board"] == "latest_interval")
    assert latest["n_races"] == 2
    assert payload["n_unsettled"] == 0
