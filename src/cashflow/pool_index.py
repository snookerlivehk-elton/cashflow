"""Display-only 區間資金 and 累計名次 boards for each pool on its own.

Same method as the combined boards: the rolling window for
區間資金, and fixed time buckets scored 8 down to 1 for 累計名次. All four
pools are computed in one pass. Nothing here feeds 綜合指數 or is stored.
"""

from __future__ import annotations

from typing import Any

from .attribution import attribute_pla_delta, attribute_win_delta, interval_holding_deltas
from .index_cache import cached, interval_cached
from .leaderboard import DISCLAIMER, race_state_for
from .models import OddsSnapshot
from .rank_points import is_late_bucket, late_cutoff, points_for_rank
from .ranking import (
    field_horses_from_snapshots,
    horse_sort_key,
    present_horses,
    ranking_sort_key,
    window_seconds,
)
from .sampling import (
    BASELINE_PENDING_ZH,
    rolling_start_index,
    rolling_window_sec,
    sample_grid,
)
from .seal import effective_lifecycle, sealed_view

POOL_LABELS = {"WIN": "獨贏", "PLA": "位置", "QIN": "連贏", "QPL": "位置Q"}
COMBO_POOLS = ("QIN", "QPL")
NO_COMBO_ZH = "這場沒有組合賠率，無法單獨計算"
NO_CHANGE_ZH = "尚無有變動的間隔"

HINT_ZH = (
    "只計這一個彩池，算法與合併指數相同，只作展示，不計入綜合指數。"
    "獨贏只計獨贏池，不含孖寶。連贏和位置Q 每個組合的估算金額由兩匹馬平分，"
    "999 賠率不計，缺少組合賠率的間隔略過。"
    "區間資金取到該彩池最近一次變動為止的滾動時間窗；累計名次只計有正流入的時間格。"
)


def _combo_pair(t1: OddsSnapshot, t2: OddsSnapshot, pool: str):
    if t1.combo is None or t2.combo is None:
        return None
    before, after = t1.combo.money.get(pool), t2.combo.money.get(pool)
    if not before or not after:
        return None
    return before, after, t1.combo.pools[pool], t2.combo.pools[pool]


def pool_changed(t1: OddsSnapshot, t2: OddsSnapshot, pool: str) -> bool:
    if pool == "WIN":
        return abs(t2.pool_win - t1.pool_win) >= 1e-9 or t1.win != t2.win
    if pool == "PLA":
        return abs(t2.pool_pla - t1.pool_pla) >= 1e-9 or t1.pla != t2.pla
    pair = _combo_pair(t1, t2, pool)
    return pair is not None and (abs(pair[3] - pair[2]) >= 1e-9 or pair[0] != pair[1])


def pool_flows(t1: OddsSnapshot, t2: OddsSnapshot, pool: str) -> tuple[dict[str, float], float]:
    """Per-horse inflow and pool change of one pool between two frames."""
    if pool in COMBO_POOLS:
        pair = _combo_pair(t1, t2, pool)
        if pair is None:
            return {}, 0.0
        before, after, p1, p2 = pair
        return interval_holding_deltas(before, after, p2 - p1), p2 - p1
    attr = attribute_win_delta if pool == "WIN" else attribute_pla_delta
    try:
        delta = attr(t1, t2, skip_unchanged=False)
    except KeyError:  # odds present but none usable
        return {}, 0.0
    if delta is None:
        return {}, 0.0
    return {h.horse: h.delta_investment_est for h in delta.horses}, delta.delta_pool


def _ranked(flows: dict[str, float], field: list[str]) -> list[tuple[str, float | None]]:
    horses = list(field) + [h for h in flows if h not in field]
    return sorted(((h, flows.get(h)) for h in horses), key=lambda x: ranking_sort_key(*x))


def _field(snaps: list[OddsSnapshot], end: int) -> list[str]:
    return field_horses_from_snapshots(snaps[end:end + 1]) or field_horses_from_snapshots(snaps[: end + 1])


def _odds(snap: OddsSnapshot, pool: str) -> dict[str, float]:
    return snap.pla if pool == "PLA" else snap.win


def _has_pool(snap: OddsSnapshot, pool: str) -> bool:
    return pool not in COMBO_POOLS or (snap.combo is not None and bool(snap.combo.money.get(pool)))


def _interval(snaps: list[OddsSnapshot], end: int, pool: str, post_dt) -> dict[str, Any]:
    for i in range(end, 0, -1):
        t2 = snaps[i]
        if not pool_changed(snaps[i - 1], t2, pool):
            continue
        seconds = rolling_window_sec(t2, post_dt)
        t1 = snaps[rolling_start_index(snaps, i, seconds, lambda s: _has_pool(s, pool))]
        field = _field(snaps, end)
        return interval_cached(
            "pool_interval", t1, t2, lambda: _interval_board(t1, t2, pool, field, seconds),
            (pool, tuple(field), seconds),
        )
    return {"window": None, "delta_pool": 0.0, "empty_reason": NO_CHANGE_ZH, "leaderboard": []}


def _interval_board(t1, t2, pool, field, seconds) -> dict[str, Any]:
    flows, delta_pool = pool_flows(t1, t2, pool)
    duration = window_seconds(t1.fetched_at, t2.fetched_at, fallback=5.0)
    o1, o2 = _odds(t1, pool), _odds(t2, pool)
    return {
        "window": {"t1": t1.fetched_at, "t2": t2.fetched_at, "kind": f"rolling_{seconds}s"},
        "delta_pool": round(delta_pool, 2),
        "empty_reason": None,
        "leaderboard": [
            {
                "rank": rank,
                "horse": horse,
                "delta_investment_est": None if amount is None else round(amount, 2),
                "share_of_delta_pool": (
                    round(amount / delta_pool, 4)
                    if amount is not None and abs(delta_pool) >= 1e-9 else None
                ),
                "rate_per_sec": None if amount is None else round(amount / max(duration, 1.0), 2),
                "odds_t1": o1.get(horse),
                "odds_t2": o2.get(horse),
            }
            for rank, (horse, amount) in enumerate(_ranked(flows, field), start=1)
        ],
    }


def _bucket_top(snaps, t1, t2, end) -> dict[str, list[str]]:
    """Top 8 horses of each pool that had inflow in one time bucket."""
    out: dict[str, list[str]] = {}
    field = None
    for pool in POOL_LABELS:
        if not pool_changed(t1, t2, pool):
            continue
        flows, _ = pool_flows(t1, t2, pool)
        if not any(v > 1e-9 for v in flows.values()):
            continue
        if field is None:
            field = _field(snaps, end)
        out[pool] = [horse for horse, _amount in _ranked(flows, field)[:8]]
    return out


def build_pool_index(snapshots: list[OddsSnapshot], *, with_points: bool = True) -> dict[str, Any]:
    """區間資金 and 累計名次 of 獨贏, 位置, 連贏 and 位置Q in one pass."""
    snaps, seal = sealed_view(snapshots)
    life = effective_lifecycle(snaps, seal)
    state, message = race_state_for(life, snaps) if snaps else ("open", None)
    grid = sample_grid(snaps, seal=seal)
    end = grid.end
    frozen = seal.anchor_index is not None
    last = snaps[end] if end >= 0 else None
    cutoff = late_cutoff(grid.post_dt)

    totals: dict[str, dict[str, int]] = {p: {} for p in POOL_LABELS}
    late: dict[str, dict[str, int]] = {p: {} for p in POOL_LABELS}
    used = {p: 0 for p in POOL_LABELS}
    for start, point in grid.intervals() if with_points else ():
        t1, t2 = snaps[start], snaps[point.index]
        in_late = is_late_bucket(t2, cutoff)
        top = interval_cached(
            "pool_bucket", t1, t2, lambda: _bucket_top(snaps, t1, t2, point.index),
            (point.index, id(snaps[0])),
        )
        for pool, horses in top.items():
            used[pool] += 1
            for rank, horse in enumerate(horses, start=1):
                points = points_for_rank(rank)
                totals[pool][horse] = totals[pool].get(horse, 0) + points
                if in_late:
                    late[pool][horse] = late[pool].get(horse, 0) + points

    field = _field(snaps, end) if end >= 0 else []
    present = present_horses(last)
    pools: dict[str, Any] = {}
    for pool, label in POOL_LABELS.items():
        available = pool not in COMBO_POOLS or any(
            s.combo is not None and s.combo.money.get(pool) for s in snaps[: end + 1]
        )
        if not available:
            empty = {"empty_reason": NO_COMBO_ZH, "leaderboard": []}
            pools[pool] = {
                "label": label,
                "available": False,
                "interval": {"window": None, "delta_pool": 0.0, **empty},
                "rank_points": {"usable_intervals": 0, "frozen": frozen, **empty},
            }
            continue
        rows: list[dict[str, Any]] = []
        if grid.start is not None and with_points:
            for horse in field:
                totals[pool].setdefault(horse, 0)
            ranked = sorted(
                (x for x in totals[pool].items() if present is None or x[0] in present),
                key=lambda x: (-x[1], horse_sort_key(x[0])),
            )
            rows = [
                {
                    "rank": rank,
                    "horse": horse,
                    "points": points,
                    "late_points": late[pool].get(horse, 0),
                    "odds_win": last.win.get(horse),
                }
                for rank, (horse, points) in enumerate(ranked, start=1)
            ]
        pools[pool] = {
            "label": label,
            "available": True,
            "interval": _interval(snaps, end, pool, grid.post_dt),
            "rank_points": {
                "usable_intervals": used[pool],
                "frozen": frozen,
                "empty_reason": BASELINE_PENDING_ZH if snaps and grid.start is None else None,
                "leaderboard": rows,
            },
        }
    return {
        "scene_num": snaps[-1].scene_num if snaps else None,
        "date_id": snaps[-1].date_id if snaps else None,
        "as_of": last.fetched_at if last else None,
        "lifecycle": life,
        "race_state": state,
        "message": message,
        "frozen": frozen,
        "display_only": True,
        "pools": pools,
        "hint_zh": HINT_ZH,
        "disclaimer": DISCLAIMER,
    }


def cached_pool_index(snapshots: list[OddsSnapshot]) -> dict[str, Any]:
    return cached("pool_index", snapshots, lambda: build_pool_index(snapshots))
