"""J18 - 智識算: split a budget so every chosen combination pays about the same.

Calculation only. Nothing here places a bet, writes a file or feeds scoring.
"""

from __future__ import annotations

import heapq
import math
from datetime import timedelta
from itertools import combinations
from typing import Any, Iterable, Mapping

from .combo_store import ComboStore, default_combo_dir
from .models import OddsSnapshot, parse_fetched_at
from .ranking import present_horses

UNIT = 10
MAX_BUDGET = 10_000_000
CAP_ODDS = 999.0
POOLS = {"QIN": ("qin", "連贏"), "QPL": ("qpl", "位置Q")}
MODES = {"QIN": ("QIN",), "QPL": ("QPL",), "BOTH": ("QIN", "QPL")}
LOOKBACK_SEC = 600


def combo_key(a: str, b: str) -> str:
    x, y = sorted((str(a), str(b)), key=int)
    return f"{x}_{y}"


def combinations_for(banker: str | None, legs: Iterable[str]) -> list[str]:
    picked = sorted({str(h) for h in legs if str(h) != banker}, key=int)
    if banker:
        return [combo_key(banker, h) for h in picked]
    return [combo_key(a, b) for a, b in combinations(picked, 2)]


def split_stakes(odds: list[float], budget: int) -> list[int]:
    """Stakes in $10 units, inversely proportional to odds, within ``budget``.

    Each stake is rounded down with a $10 floor; the remainder then goes one
    unit at a time to the lowest payout.
    """
    units = budget // UNIT
    if not odds or units < len(odds):
        raise ValueError("budget too small")
    total = sum(1.0 / o for o in odds)
    counts = [max(1, math.floor(units / o / total + 1e-9)) for o in odds]
    while sum(counts) > units:
        i = max((i for i, c in enumerate(counts) if c > 1), key=lambda i: counts[i] * odds[i])
        counts[i] -= 1
    heap = [(c * o, i) for i, (c, o) in enumerate(zip(counts, odds))]
    heapq.heapify(heap)
    for _ in range(units - sum(counts)):
        _, i = heapq.heappop(heap)
        counts[i] += 1
        heapq.heappush(heap, (counts[i] * odds[i], i))
    return [c * UNIT for c in counts]


def _odds(raw: Mapping[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, value in (raw or {}).items():
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 1.0 and math.isfinite(number):
            out[str(key)] = number
    return out


def _best_multi(rows: list[dict[str, Any]], banker: str | None) -> dict[str, float] | None:
    """Lowest and highest total when the most 位置Q combinations win together."""
    pay = {r["combo"]: r["payout"] for r in rows}
    if banker:
        values = sorted(pay.values())
        if len(values) < 2:
            return None
        return {"hits": 2, "low": values[0] + values[1], "high": values[-1] + values[-2]}
    horses = sorted({h for k in pay for h in k.split("_")}, key=int)
    totals = []
    for trio in combinations(horses, 3):
        won = [pay[k] for k in (combo_key(a, b) for a, b in combinations(trio, 2)) if k in pay]
        if len(won) == 3:
            totals.append(sum(won))
    if not totals:
        return None
    return {"hits": 3, "low": min(totals), "high": max(totals)}


def calculate(
    row: Mapping[str, Any],
    *,
    mode: str,
    banker: str | None,
    legs: Iterable[str],
    budget: int,
    include: Iterable[str] = (),
) -> dict[str, Any]:
    """Stakes per pool. ``include`` holds ``POOL:a_b`` capped combos kept by hand."""
    if mode not in MODES:
        raise ValueError("invalid pool")
    if budget <= 0 or budget > MAX_BUDGET:
        return {"error": f"本金須在 ${UNIT} 至 ${MAX_BUDGET:,} 之間。"}
    combos = combinations_for(banker, legs)
    if not combos:
        return {"error": "請選一匹膽和至少一匹腳，或不設膽選至少兩匹馬。"}
    kept = set(include)
    pools = MODES[mode]
    units = budget // UNIT
    share = [units // len(pools) + (1 if i < units % len(pools) else 0) for i in range(len(pools))]

    plans = []
    for pool, n in zip(pools, share):
        field, label = POOLS[pool]
        odds = _odds(row.get(field))
        if not odds:
            return {"error": f"這場暫時沒有{label}賠率。"}
        use, dropped, missing = [], [], []
        for key in combos:
            value = odds.get(key)
            if value is None:
                missing.append(key)
            elif value >= CAP_ODDS and f"{pool}:{key}" not in kept:
                dropped.append(key)
            else:
                use.append(key)
        plans.append((pool, label, n * UNIT, odds, use, dropped, missing))

    short = [(label, len(use)) for _, label, money, _, use, _, _ in plans if money < len(use) * UNIT]
    if short:
        need = max(len(use) for *_, use, _, _ in plans) * UNIT * len(pools)
        return {"error": f"本金不足。每個組合最少 ${UNIT}，至少需要 ${need:,}。", "min_budget": need}

    out = []
    for pool, label, money, odds, use, dropped, missing in plans:
        part: dict[str, Any] = {
            "pool": pool, "label": label, "rows": [], "dropped": dropped, "missing": missing,
            "total": 0, "inverse_sum": 0.0, "multiple": None, "low": None, "high": None,
            "loss": False, "multi": None,
        }
        if use:
            values = [odds[k] for k in use]
            inverse = sum(1.0 / v for v in values)
            rows = [
                {"combo": k, "odds": v, "stake": s, "payout": round(s * v, 1), "capped": v >= CAP_ODDS}
                for k, v, s in zip(use, values, split_stakes(values, money))
            ]
            pays = [r["payout"] for r in rows]
            part.update(
                rows=rows, total=sum(r["stake"] for r in rows), inverse_sum=round(inverse, 4),
                multiple=round(1.0 / inverse, 3), low=min(pays), high=max(pays), loss=inverse >= 1.0,
                multi=_best_multi(rows, banker) if pool == "QPL" else None,
            )
        out.append(part)
    total = sum(p["total"] for p in out)
    return {"error": None, "mode": mode, "banker": banker, "budget": budget, "total": total,
            "left": budget - total, "pools": out}


def _has_odds(row: Mapping[str, Any]) -> bool:
    return bool(row.get("qin") or row.get("qpl"))


def _rows_until(combos: ComboStore, date_id: int, scene: int, at: str | None) -> list[dict[str, Any]]:
    since = at
    if since is None:
        last = combos.load_recent(date_id, scene, "9999")
        if not last:
            return []
        since = str(last[-1].get("fetched_at"))
    try:
        since = (parse_fetched_at(since) - timedelta(seconds=LOOKBACK_SEC)).isoformat()
    except (TypeError, ValueError):
        return []
    rows = [r for r in combos.load_recent(date_id, scene, since) if _has_odds(r)]
    return [r for r in rows if at is None or str(r.get("fetched_at")) <= at]


def _changed_at(rows: list[dict[str, Any]]) -> str:
    last = rows[-1]
    at = last["fetched_at"]
    for row in reversed(rows[:-1]):
        if row.get("qin") != last.get("qin") or row.get("qpl") != last.get("qpl"):
            break
        at = row["fetched_at"]
    return str(at)


def resolve_race(
    combos: ComboStore, *, live_date: int | None, live: bool, date_id: int | None, scene: int | None
) -> tuple[int, int, list[int], bool] | None:
    """Race to calculate on, the races offered, and whether it is a trial race.

    During a meeting only that meeting's odds are served, for exactly the race
    asked. Otherwise the same race of the latest stored day is offered for
    practice, or that day's last race when none is asked.
    """
    days: dict[int, list[int]] = {}
    for d, s in combos.list_scenes():
        days.setdefault(d, []).append(s)
    if live:
        races = days.get(live_date, [])
        if date_id is not None and date_id != live_date:
            return None
        if scene is None and races:
            scene = races[0]
        return (live_date, scene, races, False) if scene in races else None
    if not days:
        return None
    day = max(days)
    races = days[day]
    if date_id is None and scene is None:
        scene = races[-1]
    if date_id is not None and date_id != day:
        return None
    return (day, scene, races, True) if scene in races else None


def race_odds(
    store, *, live_date: int | None, live: bool, date_id: int | None = None,
    scene: int | None = None, at: str | None = None, follow: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Payload for the calculator and the raw row it was read from.

    ``follow`` ties practice to the day the page's race selector shows.
    """
    combos = ComboStore(default_combo_dir(store.path))
    stored = combos.list_scenes()
    if follow and not live and live_date is not None:
        live = True
        practice = True
    else:
        practice = False
    current = live_date if live else (stored[-1][0] if stored else None)
    empty = {
        "available": False, "live": live and not practice, "current_date_id": current,
        "date_id": current if date_id is None else date_id, "scene_num": scene,
        "scenes": [s for d, s in stored if d == current],
        "stale": date_id is not None and date_id != current,
    }
    found = resolve_race(combos, live_date=live_date, live=live, date_id=date_id, scene=scene)
    if found is None:
        return empty, None
    day, race, races, trial = found
    rows = _rows_until(combos, day, race, at)
    if not rows:
        return empty, None
    row = rows[-1]
    stamp = str(row["fetched_at"])
    qin, qpl = _odds(row.get("qin")), _odds(row.get("qpl"))
    quoted = {h for k in (*qin, *qpl) for h in k.split("_")}
    snaps: list[OddsSnapshot] = store.load_scene(race, date_id=day)
    upto = [s for s in snaps if s.fetched_at <= stamp] or snaps
    snap = next((s for s in reversed(upto) if s.win), None)
    present = present_horses(snap)
    horses = sorted(quoted & present if present else quoted, key=int)
    known = {h for s in snaps for h in (s.win or {})} | quoted
    payload = {
        "available": True,
        "live": live and not practice,
        "current_date_id": current,
        "date_id": day,
        "race_date": store.race_date_for(day) or stamp[:10],
        "scene_num": race,
        "scenes": races,
        "trial": trial or practice,
        "sealed": bool(store.scene_is_sealed(race, day)),
        "fetched_at": stamp,
        "changed_at": _changed_at(rows),
        "horses": [{"horse": h, "win": snap.win.get(h) if snap else None} for h in horses],
        "withdrawn": sorted(known - set(horses), key=int),
        "qin": qin,
        "qpl": qpl,
    }
    return payload, row
