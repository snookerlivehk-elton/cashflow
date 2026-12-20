from __future__ import annotations

from cashflow.anomalies import build_anomaly_boards
from cashflow.models import OddsSnapshot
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
    )


def _series() -> list[OddsSnapshot]:
    """Favorite 1 absorbs smoothly; cold horse 9 bursts on intervals 4, 6, 8."""
    # minutes-like spacing: 5 minutes
    times = [
        "2026-12-20T10:00:00+08:00",
        "2026-12-20T10:05:00+08:00",
        "2026-12-20T10:10:00+08:00",
        "2026-12-20T10:15:00+08:00",
        "2026-12-20T10:20:00+08:00",
        "2026-12-20T10:25:00+08:00",
        "2026-12-20T10:30:00+08:00",
        "2026-12-20T10:35:00+08:00",
        "2026-12-20T10:40:00+08:00",
    ]
    # Horse 1 stays short and takes a steady share. Horse 9 stays long,
    # then shortens in bursts while still a cold price.
    frames = [
        ({"1": 3.2, "2": 9.0, "9": 42.0}, 1_000_000, 400_000),
        ({"1": 3.1, "2": 9.0, "9": 42.0}, 1_040_000, 416_000),
        ({"1": 3.0, "2": 9.1, "9": 41.0}, 1_085_000, 433_000),
        ({"1": 3.0, "2": 9.1, "9": 28.0}, 1_160_000, 470_000),  # burst
        ({"1": 2.9, "2": 9.0, "9": 28.0}, 1_205_000, 488_000),
        ({"1": 2.9, "2": 9.0, "9": 20.0}, 1_290_000, 530_000),  # burst
        ({"1": 2.8, "2": 9.0, "9": 20.0}, 1_335_000, 548_000),
        ({"1": 2.8, "2": 8.9, "9": 16.0}, 1_430_000, 590_000),  # burst
        ({"1": 2.7, "2": 8.9, "9": 16.0}, 1_480_000, 610_000),
    ]
    out = []
    for t, (win, pw, pp) in zip(times, frames):
        pla = {h: max(1.1, round(o * 0.35, 2)) for h, o in win.items()}
        out.append(_snap(t, win=win, pla=pla, pool_win=pw, pool_pla=pp))
    return out


def _marked_series(*, tied_favorites: bool = False) -> list[OddsSnapshot]:
    """Eight-horse scene: cold horses burst more; favorites keep the money rank.

    Count leaders are 9 then 8. Cumulative top 4 includes 1, 2, and 3, which
    sit below those count leaders. Horse 1 is the shortest WIN price unless
    ``tied_favorites`` puts 1 and 2 on the same last odds.
    """
    times = [f"2026-12-20T10:{m:02d}:00+08:00" for m in range(0, 60, 5)]
    win = {
        "1": 2.4,
        "2": 2.4 if tied_favorites else 6.5,
        "3": 8.0,
        "4": 10.0,
        "5": 14.0,
        "6": 18.0,
        "8": 32.0,
        "9": 42.0,
    }
    bursts = {4: "9", 5: "8", 6: "9", 7: "8", 8: "9", 9: "1", 10: "2", 11: "3"}
    pw, pp = 1_000_000, 400_000
    frames = [(dict(win), pw, pp)]
    for i in range(1, len(times)):
        horse = bursts.get(i)
        if horse:
            win[horse] = round(win[horse] * 0.72, 2)
            pw += 90_000
            pp += 40_000
        else:
            if not tied_favorites:
                win["1"] = round(max(2.1, win["1"] - 0.02), 2)
            pw += 40_000
            pp += 16_000
        frames.append((dict(win), pw, pp))
    out = []
    for t, (w, pool_w, pool_p) in zip(times, frames):
        pla = {h: max(1.1, round(o * 0.35, 2)) for h, o in w.items()}
        out.append(_snap(t, win=w, pla=pla, pool_win=pool_w, pool_pla=pool_p))
    if tied_favorites:
        last = out[-1]
        tied = dict(last.win)
        tied["1"] = 2.2
        tied["2"] = 2.2
        pla = {h: max(1.1, round(o * 0.35, 2)) for h, o in tied.items()}
        out[-1] = _snap(
            last.fetched_at,
            win=tied,
            pla=pla,
            pool_win=last.pool_win,
            pool_pla=last.pool_pla,
        )
    return out


def test_count_board_ranks_bursts_not_cumulative_amount():
    boards = build_anomaly_boards(_series())
    assert boards["rank_basis"] == "sudden_inflow_event_count"
    assert boards["cumulative_amount_ranked"] is False
    assert boards["count_board"], boards
    top = boards["count_board"][0]
    assert top["horse"] == "9"
    assert top["event_count"] >= 2
    counts = {r["horse"]: r["event_count"] for r in boards["count_board"]}
    assert counts.get("9", 0) > counts.get("1", 0)
    assert top["odds_win"] == 16.0
    # Latest interval is a quiet follow-up, so the live board has dropped the burst.
    assert boards["live_board"] == []


def test_live_board_shows_latest_jump_then_drops():
    snaps = _series()
    burst = build_anomaly_boards(snaps[:8])  # through the third burst at 10:35
    live_horses = {r["horse"] for r in burst["live_board"]}
    assert "9" in live_horses
    row = next(r for r in burst["live_board"] if r["horse"] == "9")
    assert row["t"] == "2026-12-20T10:35:00+08:00"
    counts = {r["horse"]: r["event_count"] for r in burst["count_board"]}
    assert counts.get("9", 0) >= 3
    assert row["delta_win"] > 0
    assert "delta_pla" in row
    assert row["win_odds_shortened"] is True

    quiet = build_anomaly_boards(snaps)  # 10:40 is not a jump
    assert all(r["horse"] != "9" for r in quiet["live_board"])


def test_long_gap_is_not_counted_as_sudden():
    snaps = _series()
    # Stretch every gap to ~56 minutes, matching the old sparse cadence.
    stretched = []
    for i, snap in enumerate(snaps):
        hour = 10 + (i * 56) // 60
        minute = (i * 56) % 60
        stretched.append(
            _snap(
                f"2026-12-20T{hour:02d}:{minute:02d}:00+08:00",
                win=snap.win,
                pla=snap.pla,
                pool_win=snap.pool_win,
                pool_pla=snap.pool_pla,
            )
        )
    boards = build_anomaly_boards(stretched)
    assert boards["count_board"] == []
    assert boards["live_board"] == []
    assert boards["latest_interval"]["short"] is False


def test_counts_continue_through_seal_and_use_raw_snaps(tmp_path):
    snaps = _series()
    sealed = list(snaps)
    sealed.append(
        _snap(
            "2026-12-20T10:45:00+08:00",
            win=snaps[-1].win,
            pla=snaps[-1].pla,
            pool_win=snaps[-1].pool_win,
            pool_pla=snaps[-1].pool_pla,
            lifecycle="AT_POST",
            scene_status=5,
        )
    )
    for i, minute in enumerate((46, 47, 48)):
        sealed.append(
            _snap(
                f"2026-12-20T10:{minute}:00+08:00",
                win=snaps[-1].win,
                pla=snaps[-1].pla,
                pool_win=snaps[-1].pool_win,
                pool_pla=snaps[-1].pool_pla,
                lifecycle="SEALED" if i == 2 else "AT_POST",
                scene_status=5,
            )
        )
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(sealed)
    payload = anomalies_payload(store, scene=1)
    assert payload["snapshot_count"] >= len(snaps)
    assert payload["count_board"]
    assert payload["count_board"][0]["horse"] == "9"
    # Sealed confirmation frames are not a new jump.
    assert payload["live_board"] == []
    assert "密封" not in (payload.get("count_hint_zh") or "")
    assert "封盤" in payload["count_hint_zh"]


def test_count_board_marks_favorite_odds_and_keeps_count_rank():
    boards = build_anomaly_boards(_marked_series())
    assert boards["rank_basis"] == "sudden_inflow_event_count"
    assert boards["cumulative_amount_ranked"] is False
    rows = boards["count_board"]
    assert [r["horse"] for r in rows[:2]] == ["9", "8"]
    assert rows[0]["event_count"] > rows[-1]["event_count"]
    assert boards["favorite_horses"] == ["1"]
    assert boards["favorite_win_odds"] == rows[-1]["odds_win"]
    fav = next(r for r in rows if r["horse"] == "1")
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
    assert boards["cum_top4"][:3] == ["1", "2", "3"]
    assert len(boards["cum_top4"]) == 4
    # Money ranks 1–3 are not the count leaders.
    money_horses = set(boards["cum_top4"])
    assert {"1", "2", "3"} <= money_horses
    count_leaders = {rows[0]["horse"], rows[1]["horse"]}
    assert {"1", "2", "3"}.isdisjoint(count_leaders)
    by_horse = {r["horse"]: r for r in rows}
    for horse in ("1", "2", "3"):
        assert by_horse[horse]["cum_top4"] is True
        assert by_horse[horse]["cum_rank"] <= 4
        assert by_horse[horse]["rank"] > 2
    for row in rows:
        assert row["cum_rank"] is not None
        assert row["cum_top4"] is (row["cum_rank"] <= 4)
    assert "累計資金排名" in boards["count_hint_zh"]
    assert "封盤" in boards["count_hint_zh"]
