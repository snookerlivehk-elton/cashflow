"""Late-money ranking scores on top of WIN/PLA attributed amounts.

Primary product score (sort key): ΔWIN + ΔPLA (HKD amounts in the late window).

Optional backup if PLA noise is high (not the default):
    PLA_SCORE_WEIGHT = 0.5  →  score = ΔWIN + 0.5×ΔPLA
Keep curves as separate WIN / PLA series either way.

Secondary display heuristics (confidence / shorten flags) still look at WIN odds.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from .models import OddsSnapshot, parse_fetched_at

# Primary late-rank score uses full PLA weight (ΔWIN + ΔPLA).
# Backup if PLA noise is high later (do NOT ship as default / UI / env):
#   PLA_SCORE_WEIGHT = 0.5  →  score = ΔWIN + 0.5×ΔPLA
PLA_SCORE_WEIGHT = 1.0

# Lifecycle multipliers for late-money emphasis
LATE_WEIGHT = {
    "OPEN": 0.7,
    "LATE": 1.2,
    "NEAR": 1.35,
    "AT_POST": 1.15,  # still late money; do not zero out
    "SKIP": 0.8,
    "SEALED": 0.0,
    "CLOSED": 0.0,
}

SHORTEN_EPS = 0.002  # relative odds drop to count as shortened
SHORTEN_BOOST = 1.3
DRIFT_WEIGHT = 0.55  # lengthened / flat odds with positive ΔI


@dataclass
class RankSignals:
    delta_i: float
    share: float | None
    odds_t1: float | None
    odds_t2: float | None
    rate_per_sec: float
    odds_change_pct: float | None
    shortened: bool
    score: float
    confidence: str


def odds_shortened(odds_t1: float | None, odds_t2: float | None) -> bool:
    if odds_t1 is None or odds_t2 is None or odds_t1 <= 0:
        return False
    return odds_t2 < odds_t1 * (1.0 - SHORTEN_EPS)


def odds_change_pct(odds_t1: float | None, odds_t2: float | None) -> float | None:
    if odds_t1 is None or odds_t2 is None or odds_t1 <= 0:
        return None
    return (odds_t2 - odds_t1) / odds_t1


def window_seconds(t1: str, t2: str, fallback: float = 60.0) -> float:
    try:
        dt = (parse_fetched_at(t2) - parse_fetched_at(t1)).total_seconds()
        return max(dt, 1.0)
    except ValueError:
        return max(fallback, 1.0)


def late_weight(lifecycle: str | None) -> float:
    if not lifecycle:
        return 1.0
    return LATE_WEIGHT.get(lifecycle, 1.0)


def combined_amount(
    delta_win: float,
    delta_pla: float,
    *,
    pla_weight: float = PLA_SCORE_WEIGHT,
) -> float:
    """Primary late-rank score: ΔWIN + pla_weight×ΔPLA (default weight 1.0)."""
    return float(delta_win) + float(pla_weight) * float(delta_pla)


def horse_sort_key(horse: str) -> tuple[int, str]:
    text = str(horse)
    return (int(text), text) if text.isdigit() else (10**9, text)


def odds_value_usable(value: float | None) -> bool:
    if value is None:
        return False
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def horses_with_usable_odds(*maps: Mapping[str, float] | None) -> list[str]:
    """Horses that have WIN or PLA odds > 0 in any of the given maps."""
    found: set[str] = set()
    for odds in maps:
        if not odds:
            continue
        for horse, value in odds.items():
            if odds_value_usable(value):
                found.add(str(horse))
    return sorted(found, key=horse_sort_key)


def field_horses_from_snapshot(snap: OddsSnapshot | None) -> list[str]:
    if snap is None:
        return []
    return horses_with_usable_odds(snap.win, snap.pla)


def field_horses_from_snapshots(snapshots: Iterable[OddsSnapshot]) -> list[str]:
    """Current field: usable odds on the latest snapshot, else any earlier frame."""
    snaps = list(snapshots)
    if not snaps:
        return []
    latest = field_horses_from_snapshot(snaps[-1])
    if latest:
        return latest
    found: set[str] = set()
    for snap in snaps:
        found.update(field_horses_from_snapshot(snap))
    return sorted(found, key=horse_sort_key)


def present_horses(snap: OddsSnapshot | None) -> set[str] | None:
    """Horses still quoted on this frame, or None when the frame has no WIN odds."""
    horses = horses_with_usable_odds(snap.win) if snap is not None else []
    return set(horses) if horses else None


def ranking_sort_key(
    horse: str, amount: float | None
) -> tuple[int, float, tuple[int, str]]:
    """Amount descending; horses with no amount sit after every ranked horse."""
    if amount is None:
        return (1, 0.0, horse_sort_key(horse))
    return (0, -float(amount), horse_sort_key(horse))


def clip_ranked(rows: list, top_n: int | None) -> list:
    """Keep the full field unless a positive top_n cap is requested."""
    if top_n is None or top_n <= 0:
        return rows
    return rows[: int(top_n)]


def score_horse(
    *,
    delta_i: float,
    share: float | None,
    odds_t1: float | None,
    odds_t2: float | None,
    lifecycle: str | None,
    duration_sec: float,
    board_flags: list[str],
) -> RankSignals:
    shortened = odds_shortened(odds_t1, odds_t2)
    chg = odds_change_pct(odds_t1, odds_t2)
    rate = delta_i / max(duration_sec, 1.0)

    w = late_weight(lifecycle)
    if shortened:
        direction = SHORTEN_BOOST
    elif odds_t1 and odds_t2 and odds_t2 > odds_t1 * (1.0 + SHORTEN_EPS):
        direction = DRIFT_WEIGHT
    else:
        direction = 0.85  # flat

    share_term = 1.0
    if share is not None and share > 0:
        # Mild boost when taking an outsized slice of new pool
        share_term = 1.0 + min(max(share, 0.0), 0.5)

    score = max(delta_i, 0.0) * w * direction * share_term
    conf = confidence_for_horse(
        delta_i=delta_i,
        share=share,
        shortened=shortened,
        board_flags=board_flags,
        lifecycle=lifecycle,
    )
    return RankSignals(
        delta_i=delta_i,
        share=share,
        odds_t1=odds_t1,
        odds_t2=odds_t2,
        rate_per_sec=rate,
        odds_change_pct=chg,
        shortened=shortened,
        score=score,
        confidence=conf,
    )


def confidence_for_horse(
    *,
    delta_i: float,
    share: float | None,
    shortened: bool,
    board_flags: list[str],
    lifecycle: str | None,
) -> str:
    """Per-horse confidence — AT_POST alone must not force caution on everyone."""
    if "field_changed" in board_flags or "odds_lag" in board_flags:
        return "low"
    if lifecycle in {"SEALED", "CLOSED"} or "sealed" in board_flags:
        return "stale"
    share_v = share or 0.0
    if shortened and delta_i > 0 and share_v >= 0.12:
        return "high"
    if shortened and delta_i > 0:
        return "ok"
    if delta_i > 0 and not shortened:
        # Positive ΔI without shortening → often pool drift / favorite soak
        return "drift"
    if lifecycle == "AT_POST" and delta_i > 0:
        return "caution"
    return "ok"
