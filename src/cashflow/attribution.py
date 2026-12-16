"""WIN implied-share attribution: pool + odds → per-horse ΔI."""

from __future__ import annotations

from .lifecycle import should_attribute
from .models import HorseDelta, OddsSnapshot, WinAttributionDelta

DEFAULT_ODDS_LAG_MIN_DELTA_P = 50_000.0
DEFAULT_MIN_ABS_DELTA_I = 1.0


def implied_shares(win_odds: dict[str, float]) -> dict[str, float]:
    weights = {h: 1.0 / o for h, o in win_odds.items() if o and o > 0}
    total = sum(weights.values())
    if total <= 0:
        return {}
    return {h: w / total for h, w in weights.items()}


def implied_investments(
    win_odds: dict[str, float], pool_win: float
) -> dict[str, float]:
    shares = implied_shares(win_odds)
    return {h: s * pool_win for h, s in shares.items()}


def attribute_win_delta(
    t1: OddsSnapshot,
    t2: OddsSnapshot,
    *,
    odds_lag_min_delta_p: float = DEFAULT_ODDS_LAG_MIN_DELTA_P,
    skip_unchanged: bool = True,
) -> WinAttributionDelta | None:
    """Compute per-horse ΔI between two adjacent snapshots.

    Returns None when both pool.WIN and all win odds are unchanged (noise skip),
    unless skip_unchanged is False.
    """
    if t1.scene_num != t2.scene_num:
        raise ValueError("scene_num mismatch between snapshots")

    flags: list[str] = []
    lifecycle = t2.lifecycle or t1.lifecycle

    if lifecycle in ("SEALED", "CLOSED") or not should_attribute(lifecycle):
        flags.append("sealed" if lifecycle == "SEALED" else lifecycle.lower())

    horses_t1 = set(t1.win)
    horses_t2 = set(t2.win)
    if horses_t1 != horses_t2:
        flags.append("field_changed")

    p1 = t1.pool_win
    p2 = t2.pool_win
    delta_p = p2 - p1

    odds_changed = any(
        t1.win.get(h) != t2.win.get(h) for h in horses_t1 | horses_t2
    )
    if skip_unchanged and abs(delta_p) < 1e-9 and not odds_changed:
        return None

    if abs(delta_p) >= odds_lag_min_delta_p and not odds_changed:
        flags.append("odds_lag")

    if lifecycle == "AT_POST" or (t2.scene_status is not None and t2.scene_status >= 5):
        if "at_post" not in flags:
            flags.append("at_post")
    if lifecycle == "SEALED" and "sealed" not in flags:
        flags.append("sealed")

    # Use intersection when field changed; still mark unreliable
    common = sorted(horses_t1 & horses_t2, key=lambda x: int(x) if x.isdigit() else x)
    if "field_changed" in flags and not common:
        return WinAttributionDelta(
            scene_num=t2.scene_num,
            t1=t1.fetched_at,
            t2=t2.fetched_at,
            pool="WIN",
            delta_pool=delta_p,
            lifecycle=lifecycle,
            horses=[],
            flags=flags,
            consistency_error=None,
        )

    inv1 = implied_investments({h: t1.win[h] for h in common}, p1)
    inv2 = implied_investments({h: t2.win[h] for h in common}, p2)

    horses: list[HorseDelta] = []
    for h in common:
        d_i = inv2[h] - inv1[h]
        share = (d_i / delta_p) if abs(delta_p) >= 1e-9 else None
        horses.append(
            HorseDelta(
                horse=h,
                delta_investment_est=d_i,
                share_of_delta_pool=share,
                odds_t1=t1.win[h],
                odds_t2=t2.win[h],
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
        pool="WIN",
        delta_pool=delta_p,
        lifecycle=lifecycle,
        horses=horses,
        flags=flags,
        consistency_error=consistency,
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
