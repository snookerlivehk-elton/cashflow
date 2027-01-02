"""Rolling window of 區間資金 and direct end-to-end cumulative inflow."""

from datetime import datetime, timedelta

from cashflow.attribution import attribute_win_delta
from cashflow.checkpoints import build_checkpoint_board, build_cumulative_series, span_parts
from cashflow.curves import build_late_curve
from cashflow.leaderboard import build_live_leaderboard
from cashflow.models import ComboMoney, OddsSnapshot
from cashflow.sampling import rolling_window_sec

POST = datetime.fromisoformat("2026-12-16T20:40:00+08:00")


def _snap(sec_before, pool, win=None, combo=None):
    return OddsSnapshot(
        fetched_at=(POST - timedelta(seconds=sec_before)).isoformat(),
        date_id=571, scene_num=5,
        win=win or {"1": 3.0, "2": 5.0, "3": 8.0},
        pla={"1": 1.4, "2": 1.8, "3": 2.5},
        pool={"WIN": pool, "PLA": pool / 2},
        lifecycle="LATE", scene_status=1,
        raw_meta={"post_time": POST.isoformat()},
        combo=combo,
    )


def _direct(a, b):
    return {h.horse: h.delta_investment_est for h in attribute_win_delta(a, b).horses}


def _close(a, b):
    return a.keys() == b.keys() and all(abs(a[k] - b[k]) < 1e-4 for k in a)


def test_window_length_by_phase():
    lengths = [rolling_window_sec(_snap(m * 60, 1e6), POST) for m in (180, 120, 60, 30, 10, 5, 1, -1)]
    assert lengths == [1200, 600, 600, 60, 60, 30, 30, 30]


def test_window_rolls_on_every_update():
    snaps = [_snap(900 - 10 * i, 1e6 + 5000 * i, {"1": 3.0 - 0.01 * i, "2": 5.0, "3": 8.0}) for i in range(30)]
    for end in (20, 21, 29):
        board = build_live_leaderboard(snaps[: end + 1])
        assert board.window == {
            "t1": snaps[end - 6].fetched_at, "t2": snaps[end].fetched_at, "kind": "rolling_60s",
        }
        assert _close({e.horse: e.delta_win for e in board.leaderboard}, _direct(snaps[end - 6], snaps[end]))


def test_window_stops_at_field_change():
    snaps = [_snap(100, 1e6, {"1": 3.0, "2": 5.0, "3": 8.0, "4": 9.0}), _snap(90, 1.1e6), _snap(80, 1.2e6)]
    assert build_live_leaderboard(snaps).window["t1"] == snaps[1].fetched_at


def _noisy():
    return [
        _snap(600, 1_000_000),
        _snap(590, 1_060_000),  # odds lag
        _snap(580, 1_070_000, {"1": 3.3, "2": 4.4, "3": 8.0}),
        _snap(570, 1_300_000, {"1": 2.8, "2": 5.2, "3": 8.5}),
    ]


def test_cumulative_and_span_use_direct_difference():
    snaps = _noisy()
    series = build_cumulative_series(snaps)
    assert _close(series[-1].cum_win, _direct(snaps[0], snaps[-1]))
    assert abs(sum(series[-1].cum_win.values()) - 300_000) < 1e-4
    assert _close(span_parts(series[1], series[3])[0], _direct(snaps[1], snaps[3]))
    curve = build_late_curve(snaps)
    assert _close(curve.points[-1].cum, _direct(snaps[0], snaps[-1]))
    frame = build_checkpoint_board(snaps).frames[-1]
    assert _close({r.horse: r.cum_win for r in frame.cumulative_leaderboard}, _direct(snaps[0], snaps[-1]))


def test_combo_span_bridges_missing_frames():
    def combo(total):
        return ComboMoney({"QIN": {"1": total / 2, "2": total / 2}}, {"QIN": total})

    snaps = [_snap(100, 1e6, combo=combo(1e6)), _snap(90, 1.1e6), _snap(80, 1.2e6, combo=combo(1.2e6))]
    assert abs(build_live_leaderboard(snaps).delta_pool_combo - 200_000) < 1e-6
    assert abs(build_cumulative_series(snaps)[-1].cum_combo["1"] - 100_000) < 1e-6


def test_final_five_minutes_use_thirty_seconds():
    snaps = [_snap(200 - 5 * i, 1e6 + 5000 * i) for i in range(20)]
    board = build_live_leaderboard(snaps)
    assert board.window == {"t1": snaps[13].fetched_at, "t2": snaps[19].fetched_at, "kind": "rolling_30s"}
