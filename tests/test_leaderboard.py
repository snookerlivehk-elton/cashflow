from cashflow.attribution import attribute_win_delta
from cashflow.leaderboard import (
    build_leaderboard_from_delta,
    build_rolling_leaderboard,
    format_leaderboard_text,
)
from cashflow.lifecycle import annotate_snapshot_lifecycle, next_stagnant_frames
from cashflow.models import OddsSnapshot
from cashflow.parse import snapshot_from_flat


def test_leaderboard_from_retest(load_fixture):
    retest = load_fixture("j18-live-retest-2-sample.json")
    s5 = retest["scene5"]
    t1 = snapshot_from_flat(
        fetched_at=retest["meta"]["test_window"]["t1"],
        scene_num=5,
        win=s5["t1"]["win"],
        pool=s5["t1"]["pool"],
        lifecycle="LATE",
        scene_status=1,
    )
    t2 = snapshot_from_flat(
        fetched_at=retest["meta"]["test_window"]["t2"],
        scene_num=5,
        win=s5["t2"]["win"],
        pool=s5["t2"]["pool"],
        lifecycle="LATE",
        scene_status=1,
    )
    delta = attribute_win_delta(t1, t2)
    board = build_leaderboard_from_delta(delta, min_abs_delta_i=100.0)
    assert board.leaderboard
    horses = [e.horse for e in board.leaderboard]
    assert "1" in horses  # shortened horse appears on inflow board
    # Ranked by combined amount (ΔWIN+ΔPLA); horses with no amount sit last
    ranked = [e for e in board.leaderboard if e.delta_investment_est is not None]
    missing = [e for e in board.leaderboard if e.delta_investment_est is None]
    assert ranked == sorted(ranked, key=lambda e: e.delta_investment_est, reverse=True)
    if missing:
        assert board.leaderboard[-len(missing) :] == missing
    # Shorten flag still on horse 1
    assert any(e.rate_per_sec is not None for e in board.leaderboard)
    assert any(e.horse == "1" and e.shortened for e in board.leaderboard)
    assert board.pool == "WIN+PLA"
    assert board.disclaimer
    text = format_leaderboard_text(board)
    assert "臨場大額流入" in text
    assert "estimated from WIN+PLA" in text
    assert "QIN+QPL when stored" in text


def test_odds_lag_confidence_low(load_fixture):
    syn = load_fixture("synthetic-attribution.json")["odds_lag"]
    delta = attribute_win_delta(
        OddsSnapshot.from_dict(syn["t1"]), OddsSnapshot.from_dict(syn["t2"])
    )
    board = build_leaderboard_from_delta(delta, min_abs_delta_i=1.0)
    assert "odds_lag" in board.flags
    assert all(e.confidence == "low" for e in board.leaderboard)


def test_sealed_frames_skipped_in_rolling(load_fixture):
    syn = load_fixture("synthetic-attribution.json")["sealed_stagnant"]
    snaps = []
    prev = None
    stagnant = 0
    for i, frame in enumerate(syn["frames"]):
        stagnant = next_stagnant_frames(
            None if prev is None else prev.pool_win, frame["pool"]["WIN"], stagnant
        )
        frame = {**frame, "stagnant_win_frames": stagnant, "fetched_at": f"2026-12-16T20:4{i}:30+08:00"}
        snap = OddsSnapshot.from_dict(frame)
        snap = annotate_snapshot_lifecycle(snap, ever_at_post=True, quiet_sec=60.0 * i)
        snaps.append(snap)
        prev = snap

    assert snaps[-1].lifecycle == "SEALED"
    # Rolling over sealed-only stagnant window → no attributable deltas
    board = build_rolling_leaderboard(snaps, window_seconds=120, min_abs_delta_i=1.0)
    assert board is None or board.leaderboard == []
