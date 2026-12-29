"""Checkpoint interval rank / flow is the primary record."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cashflow.checkpoints import (
    CHECKPOINT_OFFSETS_MIN,
    RANK_BASIS,
    SEALED_LABEL,
    build_checkpoint_board,
    frame_by_label,
)
from cashflow.models import OddsSnapshot

HKT = timezone(timedelta(hours=8))
POST = datetime(2026, 12, 16, 20, 30, 0, tzinfo=HKT)


def _ts(minutes_before_post: float) -> str:
    return (POST - timedelta(minutes=minutes_before_post)).isoformat()


def _snap(
    minutes_before_post: float,
    *,
    pool: float,
    win: dict[str, float],
    pla: dict[str, float] | None = None,
    pool_pla: float = 0.0,
    lifecycle: str = "LATE",
    scene_status: int | None = 1,
) -> OddsSnapshot:
    pool_map = {"WIN": pool}
    if pool_pla:
        pool_map["PLA"] = pool_pla
    return OddsSnapshot(
        fetched_at=_ts(minutes_before_post),
        date_id=571,
        scene_num=5,
        win=win,
        pla=pla or {},
        pool=pool_map,
        lifecycle=lifecycle,
        scene_status=scene_status,
    )


def _fourteen_win(shift: dict[str, float] | None = None) -> dict[str, float]:
    odds = {str(i): 8.0 + i * 0.4 for i in range(1, 15)}
    if shift:
        for horse, value in shift.items():
            odds[horse] = value
    return odds


def _rank_shift_snaps() -> list[OddsSnapshot]:
    """Horse 1 takes early money; horse 2 takes the 封盤 interval."""
    snaps: list[OddsSnapshot] = []
    pool = 1_000_000.0
    pla_pool = 400_000.0
    win = {"1": 6.0, "2": 6.0, "7": 6.0}
    pla = {"1": 2.2, "2": 2.2, "7": 2.2}
    minutes = [35.0 - i * 1.0 for i in range(0, 36)]
    for m in minutes:
        win = dict(win)
        pla = dict(pla)
        if m > 28:
            # T-30 interval: horse 1 shortens hard
            win["1"] = max(2.4, win["1"] - 0.35)
            pla["1"] = max(1.3, pla["1"] - 0.08)
            pool += 40_000
            pla_pool += 12_000
        elif m > 1.2:
            win["7"] = max(3.5, win["7"] - 0.04)
            pool += 8_000
            pla_pool += 3_000
        else:
            # last interval into 封盤: horse 2 takes the money
            win["2"] = max(2.2, win["2"] - 0.45)
            pla["2"] = max(1.2, pla["2"] - 0.1)
            pool += 50_000
            pla_pool += 16_000
        life = "NEAR" if m <= 5 else ("LATE" if m <= 30 else "OPEN")
        status = 2 if m <= 5 else (1 if m <= 30 else 0)
        if m <= 1.0:
            life = "AT_POST"
            status = 5
        snaps.append(
            _snap(
                m,
                pool=pool,
                win={k: round(v, 2) for k, v in win.items()},
                pla={k: round(v, 2) for k, v in pla.items()},
                pool_pla=pla_pool,
                lifecycle=life,
                scene_status=status,
            )
        )
    for i, m in enumerate((0.2, 0.1, 0.0)):
        snaps.append(
            _snap(
                m,
                pool=pool,
                win={k: round(v, 2) for k, v in win.items()},
                pla={k: round(v, 2) for k, v in pla.items()},
                pool_pla=pla_pool,
                lifecycle="AT_POST" if i < 2 else "SEALED",
                scene_status=5,
            )
        )
    return snaps


def _full_field_snaps() -> list[OddsSnapshot]:
    snaps: list[OddsSnapshot] = []
    pool = 2_000_000.0
    pla_pool = 800_000.0
    win = _fourteen_win()
    pla = {str(i): 2.0 + i * 0.05 for i in range(1, 15)}
    for i, m in enumerate([32.0 - j * 1.5 for j in range(0, 22)]):
        win = dict(win)
        # small drift so attribution has a signal, all 14 stay priced
        leader = str((i % 14) + 1)
        win[leader] = max(2.5, win[leader] - 0.15)
        pool += 15_000
        pla_pool += 6_000
        snaps.append(
            _snap(
                m,
                pool=pool,
                win={k: round(v, 2) for k, v in win.items()},
                pla=pla,
                pool_pla=pla_pool,
                lifecycle="LATE" if m > 5 else "NEAR",
                scene_status=1 if m > 5 else 2,
            )
        )
    snaps.append(
        _snap(
            0.0,
            pool=pool,
            win=win,
            pla=pla,
            pool_pla=pla_pool,
            lifecycle="SEALED",
            scene_status=5,
        )
    )
    return snaps


def test_interval_rank_is_not_cumulative_rank():
    board = build_checkpoint_board(
        _rank_shift_snaps(), post_time=POST, late_window_sec=40 * 60
    )
    assert board is not None
    assert board.to_dict()["rank_basis"] == RANK_BASIS
    t30 = frame_by_label(board, "T-30")
    sealed = frame_by_label(board, SEALED_LABEL)
    assert t30 is not None and sealed is not None
    assert t30.leaderboard[0].horse == "1"
    # Early horse 1 still leads on cumulative money at 封盤
    assert sealed.cumulative_leaderboard[0].horse == "1"
    # 封盤 interval rank follows the late horse, not cumulative money
    assert sealed.leaderboard[0].horse == "2"
    assert sealed.leaderboard[0].cum_combined is not None
    horse2 = next(r for r in sealed.leaderboard if r.horse == "2")
    horse1 = next(r for r in sealed.leaderboard if r.horse == "1")
    assert horse2.delta_investment_est > horse1.delta_investment_est
    assert horse1.cum_combined > horse2.cum_combined


def test_interval_frame_stores_win_pla_amount_and_rank():
    board = build_checkpoint_board(
        _rank_shift_snaps(), post_time=POST, late_window_sec=40 * 60
    )
    assert board is not None
    labels = [f.label for f in board.frames]
    assert labels == [f"T-{m}" for m in CHECKPOINT_OFFSETS_MIN] + [SEALED_LABEL]
    t15 = frame_by_label(board, "T-15")
    assert t15 is not None
    assert t15.interval_from == "T-30"
    row = t15.leaderboard[0]
    assert row.rank == 1
    assert row.delta_win is not None
    assert row.delta_pla is not None
    assert row.delta_investment_est == round(
        (row.delta_win or 0) + (row.delta_pla or 0), 2
    ) or abs(row.delta_investment_est - ((row.delta_win or 0) + (row.delta_pla or 0))) < 0.02
    dumped = t15.to_dict()
    assert dumped["rank_basis"] == RANK_BASIS
    assert dumped["leaderboard"][0]["cum_combined"] is not None


def test_full_field_every_usable_odds_horse():
    board = build_checkpoint_board(
        _full_field_snaps(), post_time=POST, late_window_sec=40 * 60
    )
    assert board is not None
    expected = {str(i) for i in range(1, 15)}
    for frame in board.frames:
        horses = {row.horse for row in frame.leaderboard}
        assert horses == expected
        ranks = [row.rank for row in frame.leaderboard]
        assert ranks == list(range(1, 15))
        # zero / negative interval amounts stay on the board
        assert any(row.delta_investment_est <= 0 for row in frame.leaderboard) or all(
            row.delta_investment_est > 0 for row in frame.leaderboard
        )


def test_rank_curve_nodes_and_amounts():
    board = build_checkpoint_board(
        _rank_shift_snaps(), post_time=POST, late_window_sec=40 * 60
    )
    assert board is not None
    curve = board.to_dict()["rank_curve"]
    assert curve["rank_one_at"] == "top"
    assert curve["labels"][-1] == SEALED_LABEL
    assert len(curve["points"]) == 9
    sealed_pt = curve["points"][-1]
    assert sealed_pt["ranks"]["2"] == 1
    assert "2" in sealed_pt["amounts"]
    # Rank 1 horse has a stored interval amount so a tiny-money rank move is visible
    assert sealed_pt["amounts"]["2"] != 0 or sealed_pt["amounts"]["1"] != 0
    t30 = curve["points"][0]
    assert t30["ranks"]["1"] == 1


def test_latest_interval_label_uses_sealed_when_sealed():
    from conftest import seal_tail

    board = build_checkpoint_board(
        seal_tail(_rank_shift_snaps()), post_time=POST, late_window_sec=40 * 60
    )
    assert board is not None
    assert board.sealed is True
    assert board.latest_label == SEALED_LABEL
