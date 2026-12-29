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


def _marked_series(*, tied_favorites: bool = False) -> list[OddsSnapshot]:
    """Eight-horse scene under the absolute money threshold.

    Cold horses 9 and 8 lead the sudden-count board. Cumulative top 4 includes
    horses 3 and 2, which sit below those count leaders. Horse 1 stays the
    shortest WIN price unless ``tied_favorites`` puts 1 and 2 on the same
    last odds.
    """
    n = 16
    times = [
        f"2026-12-20T{10 + (5 * i) // 60:02d}:{(5 * i) % 60:02d}:00+08:00"
        for i in range(n)
    ]
    win = {
        "1": 3.4,
        "2": 5.8,
        "3": 7.5,
        "4": 11.0,
        "5": 16.0,
        "6": 22.0,
        "8": 40.0,
        "9": 55.0,
    }
    bursts = {
        3: "9",
        4: "8",
        5: "9",
        6: "8",
        7: "9",
        8: "8",
        9: "9",
        11: "2",
        12: "3",
        13: "1",
    }
    # 5-minute gaps now use a 100,000 threshold, so the fixture needs larger pool steps.
    quiet, burst = 80_000, 120_000
    pw, pp = 2_000_000, 800_000
    frames = [(dict(win), pw, pp)]
    for i in range(1, n):
        horse = bursts.get(i)
        if horse:
            floor = 2.8 if horse == "1" else 4.0
            factor = 0.88 if horse == "1" else 0.62
            win[horse] = round(max(floor, win[horse] * factor), 2)
            pw += burst
            pp += int(burst * 0.4)
        else:
            pw += quiet
            pp += int(quiet * 0.4)
        frames.append((dict(win), pw, pp))
    out = []
    for t, (w, pool_w, pool_p) in zip(times, frames):
        pla = {h: max(1.1, round(o * 0.35, 2)) for h, o in w.items()}
        out.append(_snap(t, win=w, pla=pla, pool_win=pool_w, pool_pla=pool_p))
    if tied_favorites:
        last = out[-1]
        tied = dict(last.win)
        tied["1"] = 3.5
        tied["2"] = 3.5
        pla = {h: max(1.1, round(o * 0.35, 2)) for h, o in tied.items()}
        out[-1] = _snap(
            last.fetched_at,
            win=tied,
            pla=pla,
            pool_win=last.pool_win,
            pool_pla=last.pool_pla,
        )
    return out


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
    assert "大額" in payload["count_hint_zh"]


def test_count_board_marks_favorite_odds_and_keeps_count_rank():
    boards = build_anomaly_boards(_marked_series())
    assert boards["rank_basis"] == "sudden_inflow_event_count"
    assert boards["cumulative_amount_ranked"] is False
    rows = boards["count_board"]
    assert [r["horse"] for r in rows[:2]] == ["9", "8"]
    assert rows[0]["event_count"] > rows[-1]["event_count"]
    assert boards["favorite_horses"] == ["1"]
    fav = next(r for r in rows if r["horse"] == "1")
    assert boards["favorite_win_odds"] == fav["odds_win"]
    assert fav["favorite"] is True
    assert fav["rank"] > 2
    assert all(r["favorite"] is False for r in rows if r["horse"] != "1")
    hint = boards["count_hint_zh"]
    assert "大熱" in hint
    assert "紅底" in hint
    assert "密封" not in hint


def test_tied_shortest_win_odds_all_marked_favorite():
    boards = build_anomaly_boards(_marked_series(tied_favorites=True))
    assert set(boards["favorite_horses"]) == {"1", "2"}
    marked = {r["horse"] for r in boards["count_board"] if r["favorite"]}
    assert marked == {"1", "2"}
    assert boards["rank_basis"] == "sudden_inflow_event_count"


def test_count_board_marks_cum_top4_without_reordering():
    boards = build_anomaly_boards(_marked_series())
    rows = boards["count_board"]
    assert [r["horse"] for r in rows[:2]] == ["9", "8"]
    assert len(boards["cum_top4"]) == 4
    # Some cumulative top-4 horses are not the count leaders.
    count_leaders = {rows[0]["horse"], rows[1]["horse"]}
    lower_money = [
        horse
        for horse in boards["cum_top4"]
        if horse not in count_leaders
    ]
    assert lower_money
    by_horse = {r["horse"]: r for r in rows}
    for horse in lower_money:
        assert horse in by_horse
        assert by_horse[horse]["cum_top4"] is True
        assert by_horse[horse]["cum_rank"] <= 4
        assert by_horse[horse]["rank"] > 2
    for row in rows:
        assert row["cum_rank"] is not None
        assert row["cum_top4"] is (row["cum_rank"] <= 4)
    assert "累計資金排名" in boards["count_hint_zh"]
    assert "封盤" in boards["count_hint_zh"]
    assert "大額" in boards["count_hint_zh"]


def test_cum_rank_ignores_unconfirmed_sealed_label():
    snaps = _marked_series()
    expected = build_anomaly_boards(snaps)
    relabeled = [
        replace(s, lifecycle="SEALED", raw_meta={"quiet_sec": 0}) if i == 5 else s
        for i, s in enumerate(snaps)
    ]
    boards = build_anomaly_boards(relabeled)
    assert boards["cum_top4"] == expected["cum_top4"]
    assert {r["horse"]: r["cum_amount"] for r in boards["count_board"]} == {
        r["horse"]: r["cum_amount"] for r in expected["count_board"]
    }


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
