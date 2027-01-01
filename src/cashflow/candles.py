"""Per-horse money-flow candles. Display only; not an official index.

Each 30-second candle is that horse's interval inflow as a relative percent of
that pool's interval inflow. Pools stay separate: 獨贏, 位置, 孖寶上, 孖寶下.
A combined candle adds those horse amounts first, then divides by the combined
pool inflow. It does not average the per-pool percents. Combined money is
獨贏 + 位置 + this race 孖寶 split by win odds, plus 連贏 and 位置Q half shares
when combo odds exist. 孖寶下 and 孖T are not included. Without combo odds the
combined candle uses 獨贏, 位置 and this race 孖寶 only, and says 連贏 and 位置Q
are missing. Those pool totals are not added to the denominator.

Percent shows concentration only. Burst marks use the current absolute money
thresholds. Formal burst scoring is unchanged.

Missing frames mark a gap. Highs and lows are not invented.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

from .anomalies import (
    LARGE_INFLOW_MULTIPLE,
    LATE_BUCKET_THRESHOLDS,
    nominal_gap_sec,
    scaled_threshold,
)
from .attribution import implied_investments, interval_holding_deltas, priced_interval_deltas
from .double_pool import pool_dbl, snapshot_at_or_before, split_by_win
from .models import ComboMoney, OddsSnapshot
from .sampling import LATE_BUCKET_SEC, scene_post_time, snapshot_time
from .seal import sealed_view

CANDLE_VERSION = 8
BUCKET_SEC = LATE_BUCKET_SEC
MIN_T30_FRAMES = 120
SPARSE_MEDIAN_GAP_SEC = 15.0
AMOUNT_UNIT_ZH = "萬"
HINT_ZH = (
    "每根燭是該馬在這一格的資金流入，相對該彩池同一格流入的百分比。"
    "百分比只表示這一格的錢是否集中在這匹馬。"
    "彩池這一格流入低於現行突發門檻時留空；彩池達標但該馬絕對流入未達門檻，標普通流入；"
    "該馬絕對流入達到門檻才標突發，超過 4 倍標大額。"
    "正式突發仍按絕對金額，燭圖標記不進入突發流入指數。"
    "各彩池分開：獨贏、位置、孖寶上、孖寶下。孖寶參照該場獨贏賠率拆分，不是真實投注佔比。"
    "連贏和位置Q 要有組合賠率才畫每匹馬燭，否則只顯示彩池總額。"
    "綜合燭先把獨贏、位置、本場孖寶，以及有組合賠率時的連贏、位置Q 半份加總，再除以這些彩池的合計流入。"
    "綜合百分比不是各彩池百分比的平均。孖寶下不併入綜合，孖T 也不使用。"
    "沒有組合賠率時，綜合只含獨贏、位置和本場孖寶，並說明連贏、位置Q 缺少；這兩個彩池總額不計入分母。"
    "缺幀的格子標出，不補造高低。金額單位：萬。"
)
COMBO_MISSING_ZH = (
    "此場沒有連贏、位置Q 組合賠率，綜合只含獨贏、位置和本場孖寶，缺少連贏、位置Q。"
    "連贏、位置Q 彩池總額不計入綜合分母。"
)
DENSITY_572_ZH = "此賽日快照密度不足，不能當成接近現行輪詢的 30 秒陰陽燭。"
DENSITY_GAP_ZH = "此場 T-30 到封盤的快照密度不足，缺幀的格子已標出，不補造高低。"

POOL_WIN = "WIN"
POOL_PLA = "PLA"
POOL_DBL_UP = "DBL_UP"
POOL_DBL_DOWN = "DBL_DOWN"
POOL_QIN = "QIN"
POOL_QPL = "QPL"
POOL_COMBINED = "COMBINED"

POOL_LABELS_ZH = {
    POOL_WIN: "獨贏",
    POOL_PLA: "位置",
    POOL_DBL_UP: "孖寶上",
    POOL_DBL_DOWN: "孖寶下",
    POOL_QIN: "連贏",
    POOL_QPL: "位置Q",
    POOL_COMBINED: "綜合",
}

HORSE_POOLS = (POOL_WIN, POOL_PLA, POOL_DBL_UP, POOL_DBL_DOWN, POOL_QIN, POOL_QPL)


def _horse_key(horse: str) -> tuple[int, str]:
    return (int(horse), horse) if str(horse).isdigit() else (10**9, str(horse))


def _round_money(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 2)


def _round_pct(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 6)


def candle_threshold(snap: OddsSnapshot, *, post_dt, bucket_sec: float = BUCKET_SEC) -> float:
    """Same 30-second burst threshold as the current absolute money rule."""
    nominal = nominal_gap_sec(snap, float(bucket_sec), post_dt=post_dt)
    if float(bucket_sec) == float(BUCKET_SEC) and nominal in LATE_BUCKET_THRESHOLDS:
        return float(LATE_BUCKET_THRESHOLDS[nominal])
    return float(scaled_threshold(nominal, float(bucket_sec)))


def _pool_total(snap: OddsSnapshot, pool: str, previous: OddsSnapshot | None) -> float | None:
    if pool == POOL_WIN:
        return float(snap.pool_win)
    if pool == POOL_PLA:
        return float(snap.pool_pla)
    if pool == POOL_DBL_UP:
        return pool_dbl(snap)
    if pool == POOL_DBL_DOWN:
        return pool_dbl(previous)
    if pool in {POOL_QIN, POOL_QPL}:
        raw = (snap.pool or {}).get(pool)
        if raw is None or raw == "":
            if snap.combo is not None:
                return float(snap.combo.pools.get(pool) or 0.0) or None
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None
    return None


def _horse_money(
    snap: OddsSnapshot,
    pool: str,
    previous: OddsSnapshot | None,
) -> dict[str, float]:
    if pool == POOL_WIN:
        return implied_investments(snap.win, snap.pool_win) if snap.win else {}
    if pool == POOL_PLA:
        return implied_investments(snap.pla, snap.pool_pla) if snap.pla else {}
    if pool == POOL_DBL_UP:
        return split_by_win(snap.win, pool_dbl(snap))
    if pool == POOL_DBL_DOWN:
        return split_by_win(snap.win, pool_dbl(previous))
    if pool in {POOL_QIN, POOL_QPL}:
        if snap.combo is None:
            return {}
        return dict(snap.combo.money.get(pool) or {})
    return {}


def _combo_frame_ready(snap: OddsSnapshot, pool: str) -> bool:
    return snap.combo is not None and pool in (snap.combo.money or {})


def _prev_at(previous_snaps: list[OddsSnapshot], at: str | None) -> OddsSnapshot | None:
    return snapshot_at_or_before(previous_snaps, at)


def _index_at_or_before(snaps: list[OddsSnapshot], epoch: float) -> int | None:
    chosen = None
    for i, snap in enumerate(snaps):
        ts = snapshot_time(snap)
        if ts is None:
            continue
        if ts.timestamp() <= epoch:
            chosen = i
        else:
            break
    return chosen


def _window_bounds(
    snaps: list[OddsSnapshot],
    seal_index: int,
) -> tuple[datetime | None, datetime | None, float | None]:
    post_dt = scene_post_time(snaps)
    end_snap = snaps[seal_index]
    end_ts = snapshot_time(end_snap)
    if post_dt is None and end_ts is not None:
        post_dt = end_ts
    if post_dt is None:
        return None, end_ts, None
    start = post_dt - timedelta(minutes=30)
    return start, end_ts, post_dt.timestamp()


def _bucket_ends(start: datetime, end: datetime) -> list[float]:
    start_epoch = start.timestamp()
    end_epoch = end.timestamp()
    first = (math.floor(start_epoch / BUCKET_SEC) + 1) * BUCKET_SEC
    if first <= start_epoch:
        first += BUCKET_SEC
    ends: list[float] = []
    edge = float(first)
    while edge < end_epoch:
        ends.append(edge)
        edge += BUCKET_SEC
    ends.append(float(end_epoch))
    # Unique, increasing
    out: list[float] = []
    for value in ends:
        if not out or value > out[-1] + 1e-6:
            out.append(value)
    return out


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _density(snaps: list[OddsSnapshot], start: datetime, end: datetime) -> dict[str, Any]:
    start_epoch = start.timestamp()
    end_epoch = end.timestamp()
    window = []
    for snap in snaps:
        ts = snapshot_time(snap)
        if ts is None:
            continue
        epoch = ts.timestamp()
        if start_epoch - 1e-6 <= epoch <= end_epoch + 1e-6:
            window.append(epoch)
    gaps = [b - a for a, b in zip(window, window[1:]) if b >= a]
    median_gap = _median(gaps)
    frame_count = len(window)
    insufficient = frame_count < MIN_T30_FRAMES or (
        median_gap is not None and median_gap > SPARSE_MEDIAN_GAP_SEC
    )
    date_id = snaps[-1].date_id if snaps else None
    note = None
    if date_id == 572:
        insufficient = True
        note = DENSITY_572_ZH
    elif insufficient:
        note = DENSITY_GAP_ZH
    return {
        "frame_count": frame_count,
        "median_gap_sec": None if median_gap is None else round(median_gap, 3),
        "density_insufficient": insufficient,
        "density_note_zh": note,
    }


def _rel_pct(horse_inflow: float, pool_inflow: float) -> float | None:
    if abs(pool_inflow) < 1e-9:
        return None
    return horse_inflow / pool_inflow


def _mark(horse_inflow: float, pool_inflow: float, threshold: float) -> str | None:
    if pool_inflow < threshold:
        return None
    if horse_inflow < 0:
        return "ordinary"
    if horse_inflow > threshold * LARGE_INFLOW_MULTIPLE:
        return "large"
    if horse_inflow >= threshold:
        return "burst"
    return "ordinary"


_REVERSE_POOLS = {POOL_WIN, POOL_PLA, POOL_DBL_UP, POOL_DBL_DOWN}


def _interval_inflows(
    before: dict[str, float],
    after: dict[str, float],
    pool_inflow: float,
    *,
    pool: str | None = None,
) -> dict[str, float]:
    if pool in _REVERSE_POOLS:
        return priced_interval_deltas(before, after, pool_inflow)
    return interval_holding_deltas(before, after, pool_inflow)


def _share(money: dict[str, float], horse: str, pool_total: float | None) -> float | None:
    if pool_total is None or pool_total <= 0:
        return None
    value = money.get(horse)
    if value is None:
        return None
    return value / pool_total


def _empty_candle(t: str, *, gap: bool, blank: bool, threshold: float | None) -> dict[str, Any]:
    return {
        "t": t,
        "open": None,
        "high": None,
        "low": None,
        "close": None,
        "rel_pct": None,
        "horse_inflow": None,
        "pool_inflow": None,
        "threshold": None if threshold is None else _round_money(threshold),
        "mark": None,
        "blank": blank,
        "gap": gap,
        "share": None,
    }


def _iso(epoch: float, like: datetime) -> str:
    tz = like.tzinfo
    return datetime.fromtimestamp(epoch, tz=tz).isoformat()


def _interval_frames(
    snaps: list[OddsSnapshot],
    start_epoch: float,
    end_epoch: float,
) -> tuple[list[int], bool]:
    """Snapshot indexes covering a bucket, and whether the bucket has a gap."""
    i0 = _index_at_or_before(snaps, start_epoch)
    i1 = _index_at_or_before(snaps, end_epoch)
    if i1 is None:
        return [], True
    start_i = 0 if i0 is None else i0
    indexes = list(range(start_i, i1 + 1))
    if len(indexes) < 2:
        return indexes, True
    gap = False
    first_ts = snapshot_time(snaps[indexes[0]])
    last_ts = snapshot_time(snaps[indexes[-1]])
    if first_ts is None or last_ts is None:
        return indexes, True
    if first_ts.timestamp() < start_epoch - BUCKET_SEC:
        gap = True
    if end_epoch - last_ts.timestamp() > BUCKET_SEC:
        gap = True
    for a, b in zip(indexes, indexes[1:]):
        ta = snapshot_time(snaps[a])
        tb = snapshot_time(snaps[b])
        if ta is None or tb is None:
            gap = True
            continue
        if (tb - ta).total_seconds() > BUCKET_SEC:
            gap = True
    return indexes, gap


def _short_percents(
    snaps: list[OddsSnapshot],
    indexes: list[int],
    pool: str,
    horse: str,
    previous_snaps: list[OddsSnapshot],
    *,
    bucket_threshold: float,
) -> list[float]:
    """Short-interval percents. A slice below the burst threshold cannot set high or low."""
    out: list[float] = []
    for a, b in zip(indexes, indexes[1:]):
        t1, t2 = snaps[a], snaps[b]
        prev1 = _prev_at(previous_snaps, t1.fetched_at) if pool == POOL_DBL_DOWN else None
        prev2 = _prev_at(previous_snaps, t2.fetched_at) if pool == POOL_DBL_DOWN else None
        if pool in {POOL_QIN, POOL_QPL} and not (
            _combo_frame_ready(t1, pool) and _combo_frame_ready(t2, pool)
        ):
            continue
        p1 = _pool_total(t1, pool, prev1)
        p2 = _pool_total(t2, pool, prev2)
        if p1 is None or p2 is None:
            continue
        pool_inflow = p2 - p1
        # The owner rule: a short slice below the current burst threshold
        # does not set the candle high or low. Do not scale the threshold down.
        if pool_inflow < bucket_threshold:
            continue
        m1 = _horse_money(t1, pool, prev1)
        m2 = _horse_money(t2, pool, prev2)
        if pool in _REVERSE_POOLS:
            if horse not in m1 or horse not in m2:
                continue
        elif horse not in m1 and horse not in m2:
            continue
        horse_inflow = _interval_inflows(m1, m2, pool_inflow, pool=pool).get(horse, 0.0)
        pct = _rel_pct(horse_inflow, pool_inflow)
        if pct is not None:
            out.append(pct)
    return out


def _pool_has_horses(pool: str, snaps: list[OddsSnapshot]) -> bool:
    if pool in {POOL_WIN, POOL_PLA, POOL_DBL_UP, POOL_DBL_DOWN}:
        return True
    ready = [snap for snap in snaps if _combo_frame_ready(snap, pool)]
    return len(ready) >= 2


def _scene_has_combos(snaps: list[OddsSnapshot]) -> bool:
    return any(isinstance(snap.combo, ComboMoney) for snap in snaps)


def _include_this_race_double(view: list[OddsSnapshot], last_race: bool) -> bool:
    """This race's 孖寶 is in the combined candle when 孖寶上 itself can be drawn."""
    if last_race and pool_dbl(view[-1]) is None:
        return False
    if pool_dbl(view[-1]) is None and all(pool_dbl(snap) is None for snap in view):
        return False
    return True


def _combined_parts(*, include_dbl: bool, include_combo: bool) -> tuple[str, ...]:
    parts = [POOL_WIN, POOL_PLA]
    if include_dbl:
        parts.append(POOL_DBL_UP)
    if include_combo:
        parts.extend((POOL_QIN, POOL_QPL))
    return tuple(parts)


def _combined_frame(
    snap: OddsSnapshot,
    parts: tuple[str, ...],
) -> tuple[dict[str, float], float] | None:
    """Sum estimated horse money and pool totals. None if a required part is missing."""
    money: dict[str, float] = {}
    total = 0.0
    for pool in parts:
        if pool in {POOL_QIN, POOL_QPL} and not _combo_frame_ready(snap, pool):
            return None
        pool_total = _pool_total(snap, pool, None)
        if pool_total is None:
            return None
        total += pool_total
        for horse, value in _horse_money(snap, pool, None).items():
            money[horse] = money.get(horse, 0.0) + value
    return money, total


def _combined_interval(
    t1: OddsSnapshot,
    t2: OddsSnapshot,
    parts: tuple[str, ...],
) -> tuple[dict[str, float], float] | None:
    """Sum each pool's allocated inflow. Do not difference the combined holdings."""
    flows: dict[str, float] = {}
    pool_inflow = 0.0
    for pool in parts:
        if pool in {POOL_QIN, POOL_QPL} and not (
            _combo_frame_ready(t1, pool) and _combo_frame_ready(t2, pool)
        ):
            return None
        p1 = _pool_total(t1, pool, None)
        p2 = _pool_total(t2, pool, None)
        if p1 is None or p2 is None:
            return None
        delta = p2 - p1
        pool_inflow += delta
        allocated = _interval_inflows(
            _horse_money(t1, pool, None),
            _horse_money(t2, pool, None),
            delta,
            pool=pool,
        )
        for horse, amount in allocated.items():
            flows[horse] = flows.get(horse, 0.0) + amount
    return flows, pool_inflow


def _combined_short_percents(
    snaps: list[OddsSnapshot],
    indexes: list[int],
    horse: str,
    parts: tuple[str, ...],
    *,
    bucket_threshold: float,
) -> list[float]:
    out: list[float] = []
    for a, b in zip(indexes, indexes[1:]):
        interval = _combined_interval(snaps[a], snaps[b], parts)
        if interval is None:
            continue
        flows, pool_inflow = interval
        if pool_inflow < bucket_threshold:
            continue
        pct = _rel_pct(flows.get(horse, 0.0), pool_inflow)
        if pct is not None:
            out.append(pct)
    return out


def _build_combined_pool(
    view: list[OddsSnapshot],
    horses: list[str],
    bucket_ends: list[float],
    *,
    start_epoch: float,
    like: datetime,
    post_dt: datetime,
    include_dbl: bool,
    include_combo: bool,
) -> dict[str, Any]:
    """Combined candle: sum money first, then divide. Do not average pool percents."""
    parts = _combined_parts(include_dbl=include_dbl, include_combo=include_combo)
    totals: list[dict[str, Any]] = []
    horse_rows: dict[str, list[dict[str, Any]]] = {h: [] for h in horses}
    prev_close: dict[str, float | None] = {h: None for h in horses}
    prev_end = start_epoch
    for end_epoch in bucket_ends:
        t_label = _iso(end_epoch, like)
        indexes, gap = _interval_frames(view, prev_end, end_epoch)
        threshold = None
        if indexes:
            threshold = candle_threshold(view[indexes[-1]], post_dt=post_dt)
        i0 = indexes[0] if indexes else None
        i1 = indexes[-1] if indexes else None
        t1 = view[i0] if i0 is not None else None
        t2 = view[i1] if i1 is not None else None
        first = _combined_frame(t1, parts) if t1 is not None else None
        second = _combined_frame(t2, parts) if t2 is not None else None
        pool_inflow = None
        pool_total = None if second is None else second[1]
        if first is not None and second is not None and i0 != i1:
            pool_inflow = second[1] - first[1]
        if t1 is not None and t2 is not None and i0 != i1 and (first is None or second is None):
            gap = True
        blank = pool_inflow is None or threshold is None or pool_inflow < threshold
        totals.append(
            {
                "t": t_label,
                "pool": _round_money(pool_total),
                "inflow": _round_money(pool_inflow),
                "threshold": None if threshold is None else _round_money(threshold),
                "blank": bool(blank or gap),
                "gap": bool(gap),
            }
        )
        for horse in horses:
            if gap or t1 is None or t2 is None or i0 == i1 or first is None or second is None:
                horse_rows[horse].append(
                    _empty_candle(t_label, gap=True, blank=True, threshold=threshold)
                )
                continue
            interval = _combined_interval(t1, t2, parts)
            horse_inflow = 0.0 if interval is None else interval[0].get(horse, 0.0)
            share = _share(second[0], horse, second[1])
            if blank:
                row = _empty_candle(t_label, gap=False, blank=True, threshold=threshold)
                row["horse_inflow"] = _round_money(horse_inflow)
                row["pool_inflow"] = _round_money(pool_inflow)
                row["share"] = _round_pct(share)
                horse_rows[horse].append(row)
                continue
            shorts = _combined_short_percents(
                view,
                indexes,
                horse,
                parts,
                bucket_threshold=threshold or 0.0,
            )
            bucket_pct = _rel_pct(horse_inflow, pool_inflow or 0.0)
            samples = list(shorts)
            if bucket_pct is not None:
                samples.append(bucket_pct)
            if not samples:
                horse_rows[horse].append(
                    _empty_candle(t_label, gap=True, blank=True, threshold=threshold)
                )
                continue
            close_pct = bucket_pct if bucket_pct is not None else (shorts[-1] if shorts else samples[-1])
            open_pct = prev_close[horse] if prev_close[horse] is not None else close_pct
            wick = [value for value in (open_pct, close_pct, *shorts) if value is not None]
            prev_close[horse] = close_pct
            horse_rows[horse].append(
                {
                    "t": t_label,
                    "open": _round_pct(open_pct),
                    "high": _round_pct(max(wick)),
                    "low": _round_pct(min(wick)),
                    "close": _round_pct(close_pct),
                    "rel_pct": _round_pct(bucket_pct),
                    "horse_inflow": _round_money(horse_inflow),
                    "pool_inflow": _round_money(pool_inflow),
                    "threshold": _round_money(threshold),
                    "mark": _mark(horse_inflow, pool_inflow or 0.0, threshold or 0.0),
                    "blank": False,
                    "gap": False,
                    "share": _round_pct(share),
                }
            )
        prev_end = end_epoch
    return {
        "id": POOL_COMBINED,
        "label_zh": POOL_LABELS_ZH[POOL_COMBINED],
        "per_horse": True,
        "split_by_win": include_dbl,
        "includes_combo": include_combo,
        "includes_dbl_down": False,
        "missing_zh": "" if include_combo else COMBO_MISSING_ZH,
        "parts": list(parts),
        "pool_totals": totals,
        "horses": horse_rows,
    }


def build_candle_board(
    snapshots: list[OddsSnapshot],
    *,
    previous_snaps: list[OddsSnapshot] | None = None,
    last_scene: int | None = None,
) -> dict[str, Any] | None:
    """Build one sealed race's candle file payload, or None if not sealed."""
    if not snapshots:
        return None
    snaps, seal = sealed_view(snapshots)
    if not seal.sealed or seal.anchor_index is None:
        return None
    anchor_i = seal.anchor_index
    view = snaps[: anchor_i + 1]
    previous = []
    if previous_snaps:
        previous, _prev_seal = sealed_view(previous_snaps)
    start, end_ts, post_epoch = _window_bounds(view, anchor_i)
    if start is None or end_ts is None:
        return None
    post_dt = scene_post_time(view) or end_ts
    density = _density(view, start, end_ts)
    horses = sorted(
        {h for snap in view for h in (snap.win or {})},
        key=_horse_key,
    )
    scene_num = int(view[-1].scene_num)
    date_id = view[-1].date_id
    last_race = last_scene is not None and scene_num == int(last_scene)
    first_race = scene_num == 1
    has_combos = _scene_has_combos(view)
    bucket_ends = _bucket_ends(start, end_ts)
    like = end_ts

    pools: dict[str, Any] = {}
    for pool in HORSE_POOLS:
        per_horse = _pool_has_horses(pool, view)
        if pool == POOL_DBL_UP and last_race and pool_dbl(view[-1]) is None:
            per_horse = False
        if pool == POOL_DBL_DOWN and first_race and not previous:
            per_horse = False
        if pool == POOL_DBL_UP and pool_dbl(view[-1]) is None and all(
            pool_dbl(snap) is None for snap in view
        ):
            per_horse = False
        totals: list[dict[str, Any]] = []
        horse_rows: dict[str, list[dict[str, Any]]] = {h: [] for h in horses} if per_horse else {}
        prev_close: dict[str, float | None] = {h: None for h in horses}
        prev_end = start.timestamp()
        for end_epoch in bucket_ends:
            t_label = _iso(end_epoch, like)
            indexes, gap = _interval_frames(view, prev_end, end_epoch)
            threshold = None
            if indexes:
                threshold = candle_threshold(view[indexes[-1]], post_dt=post_dt)
            i0 = indexes[0] if indexes else None
            i1 = indexes[-1] if indexes else None
            pool_inflow = None
            t1 = view[i0] if i0 is not None else None
            t2 = view[i1] if i1 is not None else None
            prev1 = _prev_at(previous, t1.fetched_at) if t1 is not None and pool == POOL_DBL_DOWN else None
            prev2 = _prev_at(previous, t2.fetched_at) if t2 is not None and pool == POOL_DBL_DOWN else None
            p1 = _pool_total(t1, pool, prev1) if t1 is not None else None
            p2 = _pool_total(t2, pool, prev2) if t2 is not None else None
            if p1 is not None and p2 is not None and i0 != i1:
                pool_inflow = p2 - p1
            blank = (
                pool_inflow is None
                or threshold is None
                or pool_inflow < threshold
            )
            if pool in {POOL_QIN, POOL_QPL} and per_horse and t1 is not None and t2 is not None:
                if not (_combo_frame_ready(t1, pool) and _combo_frame_ready(t2, pool)):
                    gap = True
            totals.append(
                {
                    "t": t_label,
                    "pool": _round_money(p2),
                    "inflow": _round_money(pool_inflow),
                    "threshold": None if threshold is None else _round_money(threshold),
                    "blank": bool(blank or gap),
                    "gap": bool(gap),
                }
            )
            if not per_horse:
                prev_end = end_epoch
                continue
            for horse in horses:
                if gap or t1 is None or t2 is None or i0 == i1:
                    horse_rows[horse].append(
                        _empty_candle(t_label, gap=True, blank=True, threshold=threshold)
                    )
                    continue
                m1 = _horse_money(t1, pool, prev1)
                m2 = _horse_money(t2, pool, prev2)
                if pool in _REVERSE_POOLS and (horse not in m1 or horse not in m2):
                    horse_rows[horse].append(
                        _empty_candle(t_label, gap=False, blank=True, threshold=threshold)
                    )
                    continue
                horse_inflow = _interval_inflows(
                    m1, m2, pool_inflow or 0.0, pool=pool
                ).get(horse, 0.0)
                share = _share(m2, horse, p2)
                if blank:
                    row = _empty_candle(t_label, gap=False, blank=True, threshold=threshold)
                    row["horse_inflow"] = _round_money(horse_inflow)
                    row["pool_inflow"] = _round_money(pool_inflow)
                    row["share"] = _round_pct(share)
                    horse_rows[horse].append(row)
                    continue
                shorts = _short_percents(
                    view, indexes, pool, horse, previous, bucket_threshold=threshold or 0.0
                )
                bucket_pct = _rel_pct(horse_inflow, pool_inflow or 0.0)
                samples = list(shorts)
                if bucket_pct is not None:
                    samples.append(bucket_pct)
                if not samples:
                    row = _empty_candle(t_label, gap=True, blank=True, threshold=threshold)
                    horse_rows[horse].append(row)
                    continue
                # Open: previous cell's 30-second close, so the body shows the change.
                # A short slice below the burst threshold still cannot set high or low.
                # Close: this bucket's own relative percent. Unchanged.
                close_pct = bucket_pct if bucket_pct is not None else (shorts[-1] if shorts else samples[-1])
                open_pct = prev_close[horse] if prev_close[horse] is not None else close_pct
                wick = [open_pct, close_pct, *shorts]
                wick = [value for value in wick if value is not None]
                high_pct = max(wick)
                low_pct = min(wick)
                prev_close[horse] = close_pct
                mark = _mark(horse_inflow, pool_inflow or 0.0, threshold or 0.0)
                horse_rows[horse].append(
                    {
                        "t": t_label,
                        "open": _round_pct(open_pct),
                        "high": _round_pct(high_pct),
                        "low": _round_pct(low_pct),
                        "close": _round_pct(close_pct),
                        "rel_pct": _round_pct(bucket_pct),
                        "horse_inflow": _round_money(horse_inflow),
                        "pool_inflow": _round_money(pool_inflow),
                        "threshold": _round_money(threshold),
                        "mark": mark,
                        "blank": False,
                        "gap": False,
                        "share": _round_pct(share),
                    }
                )
            prev_end = end_epoch
        pools[pool] = {
            "id": pool,
            "label_zh": POOL_LABELS_ZH[pool],
            "per_horse": per_horse,
            "split_by_win": pool in {POOL_DBL_UP, POOL_DBL_DOWN},
            "pool_totals": totals,
            "horses": horse_rows,
        }

    pools[POOL_COMBINED] = _build_combined_pool(
        view,
        horses,
        bucket_ends,
        start_epoch=start.timestamp(),
        like=like,
        post_dt=post_dt,
        include_dbl=_include_this_race_double(view, last_race),
        include_combo=has_combos,
    )

    return {
        "candle_version": CANDLE_VERSION,
        "date_id": date_id,
        "scene_num": scene_num,
        "sealed": True,
        "seal_at": seal.anchor_at,
        "post_time": None if post_dt is None else post_dt.isoformat(),
        "window_start": start.isoformat(),
        "bucket_sec": BUCKET_SEC,
        "horses": horses,
        "has_combos": has_combos,
        "last_race": last_race,
        "first_race": first_race,
        "last_scene": last_scene,
        "amount_unit_zh": AMOUNT_UNIT_ZH,
        "hint_zh": HINT_ZH,
        "large_inflow_multiple": LARGE_INFLOW_MULTIPLE,
        **density,
        "pools": pools,
    }
