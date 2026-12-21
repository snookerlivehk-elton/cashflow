"""ΔWIN + ΔPLA late ranking (primary score = combined amount)."""

from __future__ import annotations

from cashflow.attribution import attribute_pla_delta, attribute_win_delta
from cashflow.leaderboard import build_leaderboard_from_delta, build_rolling_leaderboard
from cashflow.models import OddsSnapshot
from cashflow.ranking import PLA_SCORE_WEIGHT, combined_amount


def _snap(
    *,
    t: str,
    win: dict[str, float],
    pla: dict[str, float],
    pool_win: float,
    pool_pla: float,
    lifecycle: str = "LATE",
) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=t,
        date_id=571,
        scene_num=5,
        win=win,
        pla=pla,
        pool={"WIN": pool_win, "PLA": pool_pla},
        lifecycle=lifecycle,
        scene_status=1,
    )


def test_pla_score_weight_default_is_one():
    assert PLA_SCORE_WEIGHT == 1.0
    assert combined_amount(100.0, 40.0) == 140.0
    # Backup weight documented for later — not default
    assert combined_amount(100.0, 40.0, pla_weight=0.5) == 120.0


def test_attribute_pla_delta_positive_shortener():
    t1 = _snap(
        t="2026-12-16T20:00:00+08:00",
        win={"1": 5.0, "2": 3.0},
        pla={"1": 2.0, "2": 1.5},
        pool_win=1_000_000,
        pool_pla=500_000,
    )
    t2 = _snap(
        t="2026-12-16T20:01:00+08:00",
        win={"1": 4.8, "2": 3.0},
        pla={"1": 1.9, "2": 1.5},
        pool_win=1_050_000,
        pool_pla=530_000,
    )
    d_pla = attribute_pla_delta(t1, t2)
    assert d_pla is not None
    assert d_pla.pool == "PLA"
    assert abs(d_pla.delta_pool - 30_000) < 1.0
    by = {h.horse: h for h in d_pla.horses}
    assert by["1"].delta_investment_est > 0


def test_combined_rank_sorts_by_win_plus_pla():
    """Horse with smaller ΔWIN but large ΔPLA can outrank on combined score."""
    t1 = _snap(
        t="2026-12-16T20:00:00+08:00",
        win={"1": 10.0, "2": 3.0},
        pla={"1": 1.2, "2": 4.0},
        pool_win=2_000_000,
        pool_pla=800_000,
    )
    t2 = _snap(
        t="2026-12-16T20:01:00+08:00",
        win={"1": 9.5, "2": 2.9},
        pla={"1": 1.15, "2": 3.5},
        pool_win=2_020_000,
        pool_pla=900_000,
    )
    d_win = attribute_win_delta(t1, t2)
    d_pla = attribute_pla_delta(t1, t2)
    assert d_win and d_pla
    board = build_leaderboard_from_delta(
        d_win, pla_delta=d_pla, min_abs_delta_i=1.0, min_delta_p=1.0
    )
    assert board.pool == "WIN+PLA"
    assert board.leaderboard
    # Sorted by combined amount descending
    amounts = [
        e.delta_investment_est
        for e in board.leaderboard
        if e.delta_investment_est is not None
    ]
    assert amounts == sorted(amounts, reverse=True)
    for e in board.leaderboard:
        assert e.delta_win is not None and e.delta_pla is not None
        assert abs(e.delta_investment_est - (e.delta_win + e.delta_pla)) < 1e-6
        assert e.score == e.delta_investment_est


def test_rolling_includes_pla_amounts():
    snaps = [
        _snap(
            t="2026-12-16T20:00:00+08:00",
            win={"1": 5.0, "2": 4.0},
            pla={"1": 2.0, "2": 2.2},
            pool_win=1_000_000,
            pool_pla=400_000,
        ),
        _snap(
            t="2026-12-16T20:00:30+08:00",
            win={"1": 4.8, "2": 4.1},
            pla={"1": 1.9, "2": 2.3},
            pool_win=1_040_000,
            pool_pla=430_000,
        ),
        _snap(
            t="2026-12-16T20:01:00+08:00",
            win={"1": 4.6, "2": 4.2},
            pla={"1": 1.8, "2": 2.4},
            pool_win=1_080_000,
            pool_pla=460_000,
        ),
    ]
    board = build_rolling_leaderboard(
        snaps, window_seconds=120, min_abs_delta_i=1.0, min_delta_p=1.0
    )
    assert board is not None
    assert board.delta_pool_win is not None
    assert board.delta_pool_pla is not None
    assert board.delta_pool_pla > 0
    assert any((e.delta_pla or 0) != 0 for e in board.leaderboard)
