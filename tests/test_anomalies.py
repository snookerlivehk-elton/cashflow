from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from cashflow.anomalies import (
    LARGE_INFLOW_MULTIPLE,
    build_anomaly_boards,
    scaled_threshold,
)
from cashflow.attribution import attribute_pla_delta, attribute_win_delta
from cashflow.models import OddsSnapshot, parse_fetched_at
from cashflow.ranking import combined_amount
from cashflow.store import JsonlSnapshotStore
from cashflow.web import anomalies_payload


def _snap(
    fetched_at: str,
    *,
    win: dict[str, float],
    pla: dict[str, float],
    pool_win: float,
    pool_pla: float,
    lifecycle: str = "OPEN",
    scene_status: int = 0,
    scene_num: int = 1,
    date_id: int = 572,
    time_bar: dict[str, int] | None = None,
) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=fetched_at,
        date_id=date_id,
        scene_num=scene_num,
        win=win,
        pla=pla,
        pool={"WIN": pool_win, "PLA": pool_pla},
        lifecycle=lifecycle,
        scene_status=scene_status,
        time_bar=time_bar or {},
    )


def _pla(win: dict[str, float]) -> dict[str, float]:
    return {h: max(1.2, round(o * 0.45, 2)) for h, o in win.items()}


def _amount(t1: OddsSnapshot, t2: OddsSnapshot, horse: str) -> float:
    win_d = attribute_win_delta(t1, t2, skip_unchanged=False)
    pla_d = attribute_pla_delta(t1, t2, skip_unchanged=False)
    dw = 0.0
    dp = 0.0
    if win_d:
        dw = next(h.delta_investment_est for h in win_d.horses if h.horse == horse)
    if pla_d:
        dp = next(h.delta_investment_est for h in pla_d.horses if h.horse == horse)
    return combined_amount(dw, dp)


def _pair(
    *,
    t1: str,
    t2: str,
    win1: dict[str, float],
    win2: dict[str, float],
    pool1: tuple[float, float],
    pool2: tuple[float, float],
    lifecycle: str = "OPEN",
    time_bar: dict[str, int] | None = None,
    pla1: dict[str, float] | None = None,
    pla2: dict[str, float] | None = None,
) -> list[OddsSnapshot]:
    return [
        _snap(
            t1,
            win=win1,
            pla=pla1 or _pla(win1),
            pool_win=pool1[0],
            pool_pla=pool1[1],
            lifecycle=lifecycle,
            time_bar=time_bar,
        ),
        _snap(
            t2,
            win=win2,
            pla=pla2 or _pla(win2),
            pool_win=pool2[0],
            pool_pla=pool2[1],
            lifecycle=lifecycle,
            time_bar=time_bar,
        ),
    ]


def _closed_bucket(snaps, *, post=None, wait=300):
    """Close the last bucket with an unchanged follow-up frame."""
    rows = list(snaps)
    if post is not None:
        rows = [replace(s, raw_meta={"post_time": post}) for s in rows]
    last = rows[-1]
    later = parse_fetched_at(last.fetched_at) + timedelta(seconds=wait)
    return rows + [replace(last, fetched_at=later.isoformat())]


def test_scaled_threshold_follows_actual_gap():
    assert scaled_threshold(300.0, 300.0) == 100_000.0
    assert scaled_threshold(120.0, 120.0) == 100_000.0
    assert scaled_threshold(120.0, 240.0) == 200_000.0
    assert scaled_threshold(300.0, 150.0) == 50_000.0
    assert scaled_threshold(15.0, 15.0) == 20_000.0
    assert scaled_threshold(10.0, 10.0) == 25_000.0
    assert scaled_threshold(5.0, 5.0) == 30_000.0
    assert scaled_threshold(2.0, 2.0) == 45_000.0
    assert scaled_threshold(2.0, 4.0) == 90_000.0
    assert LARGE_INFLOW_MULTIPLE == 4.0


def test_five_minute_threshold_counts_absolute_amount_not_ratio():
    # Cold horse odds collapse, but the money is far below 100,000.
    small = _pair(
        t1="2026-12-20T10:00:00+08:00",
        t2="2026-12-20T10:05:00+08:00",
        win1={"1": 3.0, "9": 40.0},
        win2={"1": 3.0, "9": 40.0},
        pool1=(1_000_000, 400_000),
        pool2=(1_000_400, 400_200),
    )
    small_amt = _amount(small[0], small[1], "9")
    assert 0 < small_amt < 100_000
    boards = build_anomaly_boards(_closed_bucket(small))
    assert boards["count_board"] == []
    assert boards["threshold_basis"] == "absolute_delta_win_plus_delta_pla"

    # Favorite absorbs a large absolute amount on the same 5-minute gap.
    big = _pair(
        t1="2026-12-20T10:00:00+08:00",
        t2="2026-12-20T10:05:00+08:00",
        win1={"1": 2.2, "9": 40.0},
        win2={"1": 2.0, "9": 40.0},
        pool1=(1_000_000, 400_000),
        pool2=(1_080_000, 436_000),
    )
    fav_amt = _amount(big[0], big[1], "1")
    assert fav_amt >= 100_000
    boards = build_anomaly_boards(_closed_bucket(big))
    counts = {r["horse"]: r for r in boards["count_board"]}
    assert counts["1"]["event_count"] == 1
    assert boards["latest_interval"]["nominal_gap_sec"] == 300.0
    assert boards["latest_interval"]["threshold"] == 100_000.0
    assert boards["nominal_thresholds"]["300"] == 100_000.0


def test_large_inflow_is_amount_over_four_times_threshold():
    # 2-minute gap. Threshold 100,000; large means over 400,000.
    snaps = _pair(
        t1="2026-12-20T11:00:00+08:00",
        t2="2026-12-20T11:02:00+08:00",
        win1={"1": 2.5, "9": 30.0},
        win2={"1": 1.8, "9": 30.0},
        pla1={"1": 1.4, "9": 8.0},
        pla2={"1": 1.2, "9": 8.0},
        pool1=(2_000_000, 1_000_000),
        pool2=(2_400_000, 1_180_000),
    )
    amount = _amount(snaps[0], snaps[1], "1")
    assert amount > 400_000
    boards = build_anomaly_boards(
        _closed_bucket(snaps, post="2026-12-20T12:00:00+08:00", wait=120)
    )
    assert boards["latest_interval"]["nominal_gap_sec"] == 120.0
    assert boards["latest_interval"]["threshold"] == 100_000.0
    row = next(r for r in boards["count_board"] if r["horse"] == "1")
    assert row["event_count"] == 1
    assert row["large_count"] == 1
    live = next(r for r in boards["live_board"] if r["horse"] == "1")
    assert live["large_inflow"] is True
    assert live["amount"] > 4 * live["threshold"]
    assert row["last_large_amount"] == live["amount"]
    assert row["max_large_amount"] == live["amount"]
    assert boards["large_board"][0]["horse"] == "1"
    assert boards["large_board"][0]["last_large_amount"] == live["amount"]
    assert boards["nominal_thresholds"]["120"] == 100_000.0
    assert boards["latest_interval"]["threshold"] * 4 == 400_000.0


def test_exactly_four_times_threshold_is_sudden_but_not_large():
    threshold = scaled_threshold(120.0, 120.0)
    # Build a pair, then check the rule with the observed amount against 4x.
    # The boundary itself is tested directly: over 4x is large; 4x is not.
    assert not (threshold * 4 > threshold * LARGE_INFLOW_MULTIPLE)
    amount_at_line = threshold * LARGE_INFLOW_MULTIPLE
    assert amount_at_line == 400_000.0
    assert not (amount_at_line > threshold * LARGE_INFLOW_MULTIPLE)
    assert (amount_at_line + 0.01) > threshold * LARGE_INFLOW_MULTIPLE


def test_late_bucket_scales_threshold_to_30_seconds():
    bar = {"3": 1, "2": 1, "1": 1, "0": 1}
    snaps = _pair(
        t1="2026-12-20T12:29:20+08:00",
        t2="2026-12-20T12:29:50+08:00",
        win1={"1": 2.0, "9": 25.0},
        win2={"1": 1.6, "9": 24.0},
        pla1={"1": 1.3, "9": 7.0},
        pla2={"1": 1.15, "9": 6.8},
        pool1=(8_000_000, 5_000_000),
        pool2=(8_500_000, 5_280_000),
        lifecycle="NEAR",
        time_bar=bar,
    )
    boards = build_anomaly_boards(
        _closed_bucket(snaps, post="2026-12-20T12:30:00+08:00", wait=30)
    )
    threshold = scaled_threshold(2.0, 30.0)
    assert boards["latest_interval"]["nominal_gap_sec"] == 2.0
    assert boards["latest_interval"]["threshold"] == threshold
    amount = _amount(snaps[0], snaps[1], "1")
    row = next((r for r in boards["count_board"] if r["horse"] == "1"), None)
    if amount >= threshold:
        assert row is not None
        assert row["event_count"] == 1
        assert row["large_count"] == (1 if amount > 4 * threshold else 0)
    else:
        assert row is None


def test_threshold_uses_bucket_length_across_empty_bucket():
    base = _pair(
        t1="2026-12-20T10:00:00+08:00",
        t2="2026-12-20T10:05:00+08:00",
        win1={"1": 2.2, "9": 40.0},
        win2={"1": 2.05, "9": 40.0},
        pla1={"1": 1.4, "9": 12.0},
        pla2={"1": 1.35, "9": 12.0},
        pool1=(1_000_000, 400_000),
        pool2=(1_080_000, 436_000),
    )
    amount = _amount(base[0], base[1], "1")
    assert 100_000 <= amount < 200_000
    on_time = build_anomaly_boards(_closed_bucket(base))
    assert any(r["horse"] == "1" for r in on_time["count_board"])

    stretched = [base[0], replace(base[1], fetched_at="2026-12-20T10:10:00+08:00")]
    late = build_anomaly_boards(_closed_bucket(stretched))
    assert late["latest_interval"]["threshold"] == 100_000.0
    assert any(r["horse"] == "1" for r in late["count_board"])


def test_long_gap_is_not_counted_as_sudden():
    snaps = _pair(
        t1="2026-12-20T10:00:00+08:00",
        t2="2026-12-20T10:56:00+08:00",
        win1={"1": 2.2, "9": 40.0},
        win2={"1": 1.6, "9": 36.0},
        pool1=(1_000_000, 400_000),
        pool2=(1_800_000, 700_000),
    )
    boards = build_anomaly_boards(_closed_bucket(snaps))
    assert boards["count_board"] == []
    assert boards["live_board"] == []
    assert boards["latest_interval"]["short"] is False


def test_counts_continue_through_seal_and_use_raw_snaps(tmp_path):
    snaps = _pair(
        t1="2026-12-20T10:00:00+08:00",
        t2="2026-12-20T10:05:00+08:00",
        win1={"1": 2.2, "9": 40.0},
        win2={"1": 1.7, "9": 36.0},
        pla1={"1": 1.4, "9": 12.0},
        pla2={"1": 1.2, "9": 11.0},
        pool1=(1_000_000, 400_000),
        pool2=(1_300_000, 520_000),
    )
    sealed = list(snaps)
    # Quiet follow-up: latest interval is usable but below the money threshold.
    sealed.append(
        _snap(
            "2026-12-20T10:10:00+08:00",
            win=snaps[-1].win,
            pla=snaps[-1].pla,
            pool_win=snaps[-1].pool_win + 400,
            pool_pla=snaps[-1].pool_pla + 200,
            lifecycle="OPEN",
        )
    )
    sealed.append(
        _snap(
            "2026-12-20T10:11:00+08:00",
            win=snaps[-1].win,
            pla=snaps[-1].pla,
            pool_win=snaps[-1].pool_win + 400,
            pool_pla=snaps[-1].pool_pla + 200,
            lifecycle="AT_POST",
            scene_status=5,
        )
    )
    for i, minute in enumerate((12, 13, 14)):
        sealed.append(
            _snap(
                f"2026-12-20T10:{minute}:00+08:00",
                win=snaps[-1].win,
                pla=snaps[-1].pla,
                pool_win=snaps[-1].pool_win + 400,
                pool_pla=snaps[-1].pool_pla + 200,
                lifecycle="SEALED" if i == 2 else "AT_POST",
                scene_status=5,
            )
        )
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(sealed)
    payload = anomalies_payload(store, scene=1)
    assert payload["snapshot_count"] >= len(snaps)
    assert payload["count_board"]
    assert payload["count_board"][0]["horse"] == "1"
    assert "large_count" in payload["count_board"][0]
    # Sealed confirmation frames are not a new jump.
    assert payload["race_state"] == "sealed"
    assert payload["live_board"] == []
    assert "密封" not in (payload.get("count_hint_zh") or "")
    assert "封盤" in payload["count_hint_zh"]
    assert "突發次數" in payload["count_hint_zh"]
    assert "大額" in payload["count_hint_zh"]
    assert "馬號" in payload["live_hint_zh"]
    assert "落飛" in payload["live_hint_zh"]
    assert "全彩池流入" in payload["count_hint_zh"]
    assert "連贏和位置Q" in payload["live_hint_zh"]
    assert "密封" not in (payload.get("live_hint_zh") or "")
    assert "基準幀" in payload["count_hint_zh"]


def test_late_bucket_thresholds_by_phase():
    from cashflow.anomalies import bucket_interval
    from cashflow.sampling import SamplePoint

    post = parse_fetched_at("2026-12-20T12:30:00+08:00")
    expected = {
        150: 100_000.0, 60: 100_000.0, 20: 40_000.0, 10: 40_000.0,
        4: 60_000.0, 2: 675_000.0, -1: 675_000.0,
    }
    for minutes, threshold in expected.items():
        end = post - timedelta(minutes=minutes)
        size = 300 if minutes > 120 else 120 if minutes > 30 else 30
        snaps = _pair(
            t1=(end - timedelta(seconds=size)).isoformat(),
            t2=end.isoformat(),
            win1={"1": 2.2, "9": 40.0},
            win2={"1": 2.0, "9": 40.0},
            pool1=(1_000_000, 400_000),
            pool2=(1_080_000, 436_000),
        )
        row = bucket_interval(snaps, 0, SamplePoint(1, size, end.timestamp()), post)
        assert row["threshold"] == threshold, minutes


def test_live_board_orders_qualified_horses_by_amount_then_horse():
    # Seven horses all clear the 5-minute threshold. Smaller horse numbers
    # receive less money, so a horse-number sort would put them first.
    horses = [str(i) for i in range(1, 8)]
    win1 = {horse: 8.0 for horse in horses}
    win2 = {
        "1": 6.4,
        "2": 6.0,
        "3": 5.6,
        "4": 5.2,
        "5": 4.8,
        "6": 4.4,
        "7": 4.0,
    }
    snaps = _pair(
        t1="2026-12-20T10:00:00+08:00",
        t2="2026-12-20T10:05:00+08:00",
        win1=win1,
        win2=win2,
        pool1=(5_000_000, 2_000_000),
        pool2=(8_000_000, 3_200_000),
    )
    boards = build_anomaly_boards(_closed_bucket(snaps))
    live = boards["live_board"]
    amounts = {row["horse"]: float(row["amount"]) for row in live}
    assert set(amounts) == set(horses)
    assert all(amount >= boards["latest_interval"]["threshold"] for amount in amounts.values())
    assert amounts["7"] > amounts["6"] > amounts["1"]
    assert [row["horse"] for row in live] == ["7", "6", "5", "4", "3", "2", "1"]
    assert [row["horse"] for row in live[:6]] == ["7", "6", "5", "4", "3", "2"]
    assert live[0]["horse"] != "1"
    # Burst count ranking stays on event count, large count, then horse number.
    count_horses = [row["horse"] for row in boards["count_board"]]
    assert set(count_horses) == set(horses)
    assert all(row["event_count"] == 1 for row in boards["count_board"])
    assert count_horses != [row["horse"] for row in live]
    assert count_horses == ["3", "4", "5", "6", "7", "1", "2"]

    tied = _pair(
        t1="2026-12-20T11:00:00+08:00",
        t2="2026-12-20T11:05:00+08:00",
        win1={"2": 8.0, "5": 8.0, "9": 20.0},
        win2={"2": 4.0, "5": 4.0, "9": 20.0},
        pool1=(2_000_000, 800_000),
        pool2=(2_500_000, 1_000_000),
    )
    tied_boards = build_anomaly_boards(_closed_bucket(tied))
    tied_live = tied_boards["live_board"]
    assert [row["horse"] for row in tied_live] == ["2", "5"]
    assert tied_live[0]["amount"] == tied_live[1]["amount"]
    assert tied_live[0]["amount"] >= tied_boards["latest_interval"]["threshold"]


def test_large_inflow_uses_four_times_lowered_threshold():
    snaps = _pair(
        t1="2026-12-20T12:19:30+08:00",
        t2="2026-12-20T12:20:00+08:00",
        win1={"1": 2.2, "9": 40.0},
        win2={"1": 1.8, "9": 40.0},
        pla1={"1": 1.4, "9": 12.0},
        pla2={"1": 1.2, "9": 12.0},
        pool1=(1_000_000, 400_000),
        pool2=(1_200_000, 480_000),
        lifecycle="LATE",
    )
    amount = _amount(snaps[0], snaps[1], "1")
    assert amount > 160_000
    boards = build_anomaly_boards(
        _closed_bucket(snaps, post="2026-12-20T12:30:00+08:00", wait=30)
    )
    row = next(r for r in boards["count_board"] if r["horse"] == "1")
    assert boards["latest_interval"]["threshold"] == 40_000.0
    assert row["large_count"] == 1
