from cashflow.leaderboard import looks_sealed, race_state_for
from cashflow.models import OddsSnapshot
from cashflow.ranking import confidence_for_horse, odds_shortened, score_horse


def test_shortener_scores_above_drift():
    short = score_horse(
        delta_i=5000,
        share=0.2,
        odds_t1=10.0,
        odds_t2=9.0,
        lifecycle="NEAR",
        duration_sec=60,
        board_flags=["at_post"],
    )
    drift = score_horse(
        delta_i=8000,
        share=0.25,
        odds_t1=3.0,
        odds_t2=3.2,
        lifecycle="NEAR",
        duration_sec=60,
        board_flags=["at_post"],
    )
    assert short.shortened is True
    assert drift.shortened is False
    assert short.score > drift.score
    assert short.confidence in {"ok", "high"}
    assert drift.confidence == "drift"


def test_at_post_flag_not_blanket_caution():
    conf = confidence_for_horse(
        delta_i=3000,
        share=0.2,
        shortened=True,
        board_flags=["at_post"],
        lifecycle="AT_POST",
    )
    assert conf == "high"


def test_looks_sealed_requires_at_post_then_stagnant():
    openish = [
        OddsSnapshot(
            fetched_at=f"2026-12-16T20:00:0{i}+08:00",
            date_id=1,
            scene_num=8,
            win={"1": 5.0},
            pla={},
            pool={"WIN": 1_000_000},
            lifecycle="LATE",
            scene_status=1,
        )
        for i in range(4)
    ]
    assert looks_sealed(openish) is False

    snaps = []
    for i, win in enumerate([10_000_000, 12_000_000, 12_000_000, 12_000_000, 12_000_000]):
        snaps.append(
            OddsSnapshot(
                fetched_at=f"2026-12-16T20:40:0{i}+08:00",
                date_id=1,
                scene_num=8,
                win={"1": 5.0},
                pla={},
                pool={"WIN": win},
                lifecycle="AT_POST" if i == 0 else "AT_POST",
                scene_status=5,
            )
        )
    assert looks_sealed(snaps) is True
    state, msg = race_state_for("AT_POST", snaps)
    assert state == "sealed"
    assert msg and "封盤" in msg


def test_odds_shortened_helper():
    assert odds_shortened(10.0, 9.5) is True
    assert odds_shortened(10.0, 10.0) is False
    assert odds_shortened(10.0, 10.5) is False
