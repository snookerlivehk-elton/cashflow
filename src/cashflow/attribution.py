"""WIN/PLA implied-share attribution: pool + odds → per-horse ΔI."""

from __future__ import annotations

from .lifecycle import should_attribute
from .models import HorseDelta, OddsSnapshot, WinAttributionDelta
from .seal import attribution_lifecycle

DEFAULT_ODDS_LAG_MIN_DELTA_P = 50_000.0
DEFAULT_MIN_ABS_DELTA_I = 1.0


def implied_shares(odds: dict[str, float]) -> dict[str, float]:
    weights = {h: 1.0 / o for h, o in odds.items() if o and o > 0}
    total = sum(weights.values())
    if total <= 0:
        return {}
    return {h: w / total for h, w in weights.items()}


def implied_investments(
    odds: dict[str, float], pool_total: float
) -> dict[str, float]:
    shares = implied_shares(odds)
    return {h: s * pool_total for h, s in shares.items()}


def attribute_pool_delta(
    t1: OddsSnapshot,
    t2: OddsSnapshot,
    *,
    pool: str = "WIN",
    odds_lag_min_delta_p: float = DEFAULT_ODDS_LAG_MIN_DELTA_P,
    skip_unchanged: bool = True,
) -> WinAttributionDelta | None:
    """Compute per-horse ΔI between two adjacent snapshots for WIN or PLA.

    Returns None when both pool and all odds are unchanged (noise skip),
    unless skip_unchanged is False.
    """
    pool_key = pool.upper()
    if pool_key not in {"WIN", "PLA", "WIN_SIDE"}:
        raise ValueError(f"unsupported pool {pool!r}; expected WIN, PLA or WIN_SIDE")

    if t1.scene_num != t2.scene_num:
        raise ValueError("scene_num mismatch between snapshots")

    if pool_key == "PLA":
        odds_t1, odds_t2 = t1.pla, t2.pla
        p1, p2 = t1.pool_pla, t2.pool_pla
    elif pool_key == "WIN_SIDE":
        # Official inflow folds 孖寶 into the win side. Same win odds, combined pool.
        odds_t1, odds_t2 = t1.win, t2.win
        p1, p2 = t1.pool_win_side, t2.pool_win_side
    else:
        odds_t1, odds_t2 = t1.win, t2.win
        p1, p2 = t1.pool_win, t2.pool_win

    flags: list[str] = []
    # Callers cut the series at the 封盤 anchor; stored labels do not gate inflow.
    lifecycle = attribution_lifecycle(t2.lifecycle or t1.lifecycle)

    if not should_attribute(lifecycle):
        flags.append(lifecycle.lower())

    horses_t1 = set(odds_t1)
    horses_t2 = set(odds_t2)
    if horses_t1 != horses_t2:
        flags.append("field_changed")

    delta_p = p2 - p1

    odds_changed = any(
        odds_t1.get(h) != odds_t2.get(h) for h in horses_t1 | horses_t2
    )
    if skip_unchanged and abs(delta_p) < 1e-9 and not odds_changed:
        return None

    if abs(delta_p) >= odds_lag_min_delta_p and not odds_changed:
        flags.append("odds_lag")

    if lifecycle == "AT_POST" or (t2.scene_status is not None and t2.scene_status >= 5):
        if "at_post" not in flags:
            flags.append("at_post")

    common = sorted(horses_t1 & horses_t2, key=lambda x: int(x) if x.isdigit() else x)
    if "field_changed" in flags and not common:
        return WinAttributionDelta(
            scene_num=t2.scene_num,
            t1=t1.fetched_at,
            t2=t2.fetched_at,
            pool=pool_key,
            delta_pool=delta_p,
            lifecycle=lifecycle,
            horses=[],
            flags=flags,
            consistency_error=None,
        )

    inv1 = implied_investments({h: odds_t1[h] for h in common}, p1)
    inv2 = implied_investments({h: odds_t2[h] for h in common}, p2)

    horses: list[HorseDelta] = []
    for h in common:
        d_i = inv2[h] - inv1[h]
        share = (d_i / delta_p) if abs(delta_p) >= 1e-9 else None
        horses.append(
            HorseDelta(
                horse=h,
                delta_investment_est=d_i,
                share_of_delta_pool=share,
                odds_t1=odds_t1[h],
                odds_t2=odds_t2[h],
                investment_t1=inv1[h],
                investment_t2=inv2[h],
            )
        )

    sum_di = sum(h.delta_investment_est for h in horses)
    consistency = sum_di - delta_p

    return WinAttributionDelta(
        scene_num=t2.scene_num,
        t1=t1.fetched_at,
        t2=t2.fetched_at,
        pool=pool_key,
        delta_pool=delta_p,
        lifecycle=lifecycle,
        horses=horses,
        flags=flags,
        consistency_error=consistency,
    )


def attribute_win_delta(
    t1: OddsSnapshot,
    t2: OddsSnapshot,
    *,
    odds_lag_min_delta_p: float = DEFAULT_ODDS_LAG_MIN_DELTA_P,
    skip_unchanged: bool = True,
) -> WinAttributionDelta | None:
    """WIN pool attribution (compat wrapper)."""
    return attribute_pool_delta(
        t1,
        t2,
        pool="WIN",
        odds_lag_min_delta_p=odds_lag_min_delta_p,
        skip_unchanged=skip_unchanged,
    )


def attribute_win_side_delta(
    t1: OddsSnapshot,
    t2: OddsSnapshot,
    *,
    odds_lag_min_delta_p: float = DEFAULT_ODDS_LAG_MIN_DELTA_P,
    skip_unchanged: bool = True,
) -> WinAttributionDelta | None:
    """Win-side attribution: (獨贏池 + 孖寶池) split by win odds."""
    return attribute_pool_delta(
        t1,
        t2,
        pool="WIN_SIDE",
        odds_lag_min_delta_p=odds_lag_min_delta_p,
        skip_unchanged=skip_unchanged,
    )


def attribute_pla_delta(
    t1: OddsSnapshot,
    t2: OddsSnapshot,
    *,
    odds_lag_min_delta_p: float = DEFAULT_ODDS_LAG_MIN_DELTA_P,
    skip_unchanged: bool = True,
) -> WinAttributionDelta | None:
    """PLA pool attribution (same implied-share method as WIN)."""
    return attribute_pool_delta(
        t1,
        t2,
        pool="PLA",
        odds_lag_min_delta_p=odds_lag_min_delta_p,
        skip_unchanged=skip_unchanged,
    )


def accumulate_deltas(
    deltas: list[WinAttributionDelta],
    *,
    drop_flagged: bool = True,
) -> dict[str, float]:
    """Sum ΔI per horse across a window; optionally drop unreliable frames."""
    totals: dict[str, float] = {}
    for d in deltas:
        if drop_flagged and (
            "field_changed" in d.flags
            or "odds_lag" in d.flags
            or "sealed" in d.flags
        ):
            continue
        for h in d.horses:
            totals[h.horse] = totals.get(h.horse, 0.0) + h.delta_investment_est
    return totals
