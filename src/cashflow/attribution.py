"""WIN/PLA implied-share attribution: pool + odds → per-horse ΔI."""

from __future__ import annotations

from .lifecycle import should_attribute
from .models import HorseDelta, OddsSnapshot, WinAttributionDelta
from .seal import attribution_lifecycle

DEFAULT_ODDS_LAG_MIN_DELTA_P = 50_000.0
DEFAULT_MIN_ABS_DELTA_I = 1.0
_DELTA_EPS = 1e-9


def allocate_interval_from_floor(
    raw_deltas: dict[str, float],
    pool_delta: float,
) -> dict[str, float]:
    """Turn negative interval deltas into a non-negative split of the pool change.

    ``raw_deltas`` are holding differences, not current holdings. Real bets
    cannot be negative, so a negative difference while the pool grows is noise
    from truncated odds or unsynced updates.

    When every horse is already non-negative, the raw deltas are kept.
    When any horse is negative and the pool grew, negative deltas become 0 and
    the positive ones are scaled in proportion to sum to ``pool_delta``.

    A shrinking pool cannot be written as non-negative horse amounts that still
    sum to the pool change, so those frames keep the raw deltas.
    """
    if not raw_deltas:
        return {}
    if all(value >= -_DELTA_EPS for value in raw_deltas.values()):
        return dict(raw_deltas)
    if pool_delta < -_DELTA_EPS:
        return dict(raw_deltas)

    weights = {horse: max(0.0, value) for horse, value in raw_deltas.items()}
    weight_sum = sum(weights.values())
    if weight_sum <= _DELTA_EPS or abs(pool_delta) <= _DELTA_EPS:
        return {horse: 0.0 for horse in raw_deltas}
    return {
        horse: pool_delta * (weight / weight_sum) for horse, weight in weights.items()
    }


def interval_holding_deltas(
    before: dict[str, float],
    after: dict[str, float],
    pool_delta: float,
) -> dict[str, float]:
    """Holding difference between two frames, then the same non-negative allocation.

    Holdings themselves are inputs only. The returned amounts are interval
    deltas. Missing horses count as zero on that frame.
    """
    horses = set(before) | set(after)
    raw = {
        horse: float(after.get(horse, 0.0)) - float(before.get(horse, 0.0))
        for horse in horses
    }
    return allocate_interval_from_floor(raw, pool_delta)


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
    """Compute per-horse ΔI between two snapshots for WIN or PLA.

    Returns None when both pool and all odds are unchanged (noise skip),
    unless skip_unchanged is False.
    """
    pool_key = pool.upper()
    if pool_key not in {"WIN", "PLA"}:
        raise ValueError(f"unsupported pool {pool!r}; expected WIN or PLA")

    if t1.scene_num != t2.scene_num:
        raise ValueError("scene_num mismatch between snapshots")

    if pool_key == "PLA":
        odds_t1, odds_t2 = t1.pla, t2.pla
        p1, p2 = t1.pool_pla, t2.pool_pla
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
    raw = {h: inv2[h] - inv1[h] for h in common}
    allocated = allocate_interval_from_floor(raw, delta_p)

    horses: list[HorseDelta] = []
    for h in common:
        d_i = allocated[h]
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


class SpanInflow:
    """Inflow of one pool over a span, as end holdings minus start holdings.

    Raw holding differences are chained frame by frame, which equals the direct
    difference between the two ends. The non-negative allocation runs once, on
    the whole span. Only the step where the field changes is left out. Steps
    whose odds lag the pool stay in, because later odds catch up.
    """

    def __init__(self) -> None:
        self.raw: dict[str, float] = {}
        self.pool = 0.0

    def add(self, raw: dict[str, float], pool_delta: float) -> None:
        self.pool += pool_delta
        for horse, value in raw.items():
            self.raw[horse] = self.raw.get(horse, 0.0) + value

    def add_delta(self, delta: WinAttributionDelta | None) -> None:
        if delta is None or "field_changed" in delta.flags:
            return
        self.add(
            {h.horse: h.investment_t2 - h.investment_t1 for h in delta.horses},
            delta.delta_pool,
        )

    def add_holdings(
        self, before: dict[str, float], after: dict[str, float], pool_delta: float
    ) -> None:
        self.add(
            {
                h: float(after.get(h, 0.0)) - float(before.get(h, 0.0))
                for h in set(before) | set(after)
            },
            pool_delta,
        )

    def inflow(self) -> dict[str, float]:
        return allocate_interval_from_floor(self.raw, self.pool)


def span_inflow(deltas: list[WinAttributionDelta]) -> dict[str, float]:
    """Per-horse inflow from the first to the last of consecutive frames."""
    span = SpanInflow()
    for d in deltas:
        if "sealed" not in d.flags:
            span.add_delta(d)
    return span.inflow()
