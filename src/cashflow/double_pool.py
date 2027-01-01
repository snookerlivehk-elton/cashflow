"""孖寶 display estimates. Reference only: no official index reads these amounts.

The saved pool is ``pool.DBL``. Each horse amount uses the same implied-share
method as the win pool: ``1 / win odds``, normalized, times that pool.
孖寶上 splits this race's pool with this race's win odds.
孖寶下 splits the previous race's pool with this race's win odds.
The two legs are separate. They are never added together.

If 孖寶 is later added to an official index, its pool must be folded into the
win pool. It must not be scored as an independent pool. This module does not
change official scoring.
"""

from __future__ import annotations

from typing import Any

from .attribution import implied_investments, priced_interval_deltas
from .models import OddsSnapshot
from .seal import sealed_view

ESTIMATE_ZH = "估算"
HINT_ZH = (
    "正式資金指數的獨贏側已含孖寶。孖寶上、孖寶下仍是分邊展示。"
    "孖寶彩池是已保存的總額。每匹馬的孖寶上和孖寶下都參照該場獨贏賠率拆分："
    "用 1／賠率 正規化後，乘以對應的孖寶彩池。獨贏 999 是顯示上限，不進拆分。"
    "孖寶上用本場彩池，孖寶下用上一場彩池。兩邊各自加總等於各自的彩池，不要相加。"
    "每日最後一場沒有孖寶上。第 1 場沒有上一場快照時沒有孖寶下。"
)


def pool_dbl(snap: OddsSnapshot | None) -> float | None:
    """Saved 孖寶 pool total, or None when the snapshot has no usable value."""
    if snap is None:
        return None
    raw = (snap.pool or {}).get("DBL")
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value


def snapshot_at_or_before(snaps: list[OddsSnapshot], at: str | None) -> OddsSnapshot | None:
    """Latest snapshot at or before ``at``. Falls back to the last snapshot."""
    if not snaps:
        return None
    ordered = sorted(snaps, key=lambda s: s.fetched_at)
    if not at:
        return ordered[-1]
    chosen = None
    for snap in ordered:
        if snap.fetched_at <= at:
            chosen = snap
        else:
            break
    return chosen or ordered[-1]


def split_by_win(win: dict[str, float], pool: float | None) -> dict[str, float]:
    """Split a 孖寶 pool with the win-pool implied-share method."""
    if pool is None or pool <= 0 or not win:
        return {}
    return implied_investments(win, pool)


def _leg_cell(
    money: float | None,
    inflow: float | None,
) -> dict[str, Any] | None:
    if money is None:
        return None
    return {
        "money": money,
        "inflow": inflow,
        "estimate": True,
        "label_zh": ESTIMATE_ZH,
    }


def _leg_inflows(
    before_win: dict[str, float] | None,
    before_pool: float | None,
    after_win: dict[str, float],
    after_pool: float | None,
) -> dict[str, float] | None:
    if before_win is None or before_pool is None or after_pool is None:
        return None
    before = split_by_win(before_win, before_pool)
    after = split_by_win(after_win, after_pool)
    if not before or not after:
        return None
    return priced_interval_deltas(before, after, after_pool - before_pool)


def empty_double(*, last_race: bool = False, first_race: bool = False) -> dict[str, Any]:
    return {
        "estimate_zh": ESTIMATE_ZH,
        "hint_zh": HINT_ZH,
        "up_pool": None,
        "down_pool": None,
        "up_scene": None,
        "down_scene": None,
        "last_race": last_race,
        "first_race": first_race,
        "has_up": False,
        "has_down": False,
    }


def attach_double_display(
    payload: dict[str, Any],
    snaps: list[OddsSnapshot],
    *,
    previous_snaps: list[OddsSnapshot] | None = None,
    last_scene: int | None = None,
    before: OddsSnapshot | None = None,
    now: OddsSnapshot | None = None,
) -> dict[str, Any]:
    """Add 孖寶 pool totals and per-horse estimates to a money-list payload."""
    scene = payload.get("scene_num")
    if scene is None and snaps:
        scene = snaps[-1].scene_num
    scene_num = int(scene) if scene is not None else None
    last_race = bool(scene_num is not None and last_scene is not None and scene_num == int(last_scene))
    first_race = scene_num == 1
    info = empty_double(last_race=last_race, first_race=first_race)
    payload["double"] = info
    for row in payload.get("rows") or []:
        row["dbl_up"] = None
        row["dbl_down"] = None

    if not snaps:
        return payload

    view, _seal = sealed_view(snaps)
    current = now or (view[-1] if view else None)
    if current is None:
        return payload

    up_pool = None if last_race else pool_dbl(current)
    prev_view, _prev_seal = sealed_view(previous_snaps or [])
    prev_now = snapshot_at_or_before(prev_view, current.fetched_at)
    down_pool = pool_dbl(prev_now)

    info["up_pool"] = up_pool
    info["down_pool"] = down_pool
    info["up_scene"] = scene_num if up_pool is not None else None
    info["down_scene"] = (scene_num - 1) if down_pool is not None and scene_num else None
    info["has_up"] = up_pool is not None
    info["has_down"] = down_pool is not None

    up_money = split_by_win(current.win, up_pool)
    down_money = split_by_win(current.win, down_pool)

    prev_before = None
    if before is not None and prev_view:
        prev_before = snapshot_at_or_before(prev_view, before.fetched_at)
    up_before_pool = None if last_race or before is None else pool_dbl(before)
    down_before_pool = pool_dbl(prev_before)
    up_flows = (
        _leg_inflows(before.win, up_before_pool, current.win, up_pool)
        if before is not None
        else None
    )
    down_flows = (
        _leg_inflows(before.win, down_before_pool, current.win, down_pool)
        if before is not None
        else None
    )

    for row in payload.get("rows") or []:
        horse = str(row.get("horse"))
        up_inflow = None if up_flows is None else up_flows.get(horse)
        down_inflow = None if down_flows is None else down_flows.get(horse)
        row["dbl_up"] = _leg_cell(up_money.get(horse), up_inflow)
        row["dbl_down"] = _leg_cell(down_money.get(horse), down_inflow)
    return payload
