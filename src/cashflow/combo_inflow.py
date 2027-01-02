"""Per-horse 連贏 and 位置Q money attached to snapshots for scoring.

Each combination's estimated money is split evenly between its two horses,
so the field total equals the pool total. Every pool counts at full weight.
Combo amounts are attached only when that snapshot has a stored combination
row. Missing combo odds are left empty; scoring then stays on ΔWIN＋ΔPLA.
"""

from __future__ import annotations

import gzip
import json
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Mapping

from .attribution import SpanInflow, interval_holding_deltas
from .combo_store import ComboStore, default_combo_dir
from .models import ComboMoney, OddsSnapshot

COMBO_POOLS = (("qin", "QIN"), ("qpl", "QPL"))
MAX_ODDS = 999.0


def combo_horse_money(odds: Mapping[str, Any] | None, pool_total: float) -> dict[str, float]:
    weights: dict[str, float] = {}
    for combo, raw in (odds or {}).items():
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if 1.0 < value < MAX_ODDS and "_" in str(combo):
            weights[str(combo)] = 1.0 / value
    total = sum(weights.values())
    if total <= 0 or pool_total <= 0:
        return {}
    out: dict[str, float] = {}
    for combo, weight in weights.items():
        half = weight / total * pool_total / 2.0
        for horse in combo.split("_"):
            out[horse] = out.get(horse, 0.0) + half
    return out


def combo_money(row: Mapping[str, Any]) -> ComboMoney | None:
    pools = row.get("pool") or {}
    money: dict[str, dict[str, float]] = {}
    totals: dict[str, float] = {}
    for key, pool in COMBO_POOLS:
        try:
            total = float(pools.get(pool) or 0.0)
        except (TypeError, ValueError):
            continue
        horses = combo_horse_money(row.get(key), total)
        if horses:
            money[pool] = horses
            totals[pool] = total
    if not money:
        return None
    return ComboMoney(money=money, pools=totals)


def combo_ready(t1: OddsSnapshot, t2: OddsSnapshot) -> bool:
    """True only when both frames carry real stored combo money."""
    return t1.combo is not None and t2.combo is not None


def combo_delta(t1: OddsSnapshot, t2: OddsSnapshot) -> tuple[dict[str, float], float]:
    """Per-horse 連贏+位置Q inflow and the matching pool change.

    If either snapshot is missing combo odds, return no combo inflow so the
    caller can keep ΔWIN＋ΔPLA.
    """
    if not combo_ready(t1, t2):
        return {}, 0.0
    a, b = t1.combo, t2.combo
    out: dict[str, float] = {}
    delta_pool = 0.0
    for pool, before in a.money.items():
        after = b.money.get(pool)
        if not after:
            continue
        pool_delta = b.pools[pool] - a.pools[pool]
        delta_pool += pool_delta
        allocated = interval_holding_deltas(before, after, pool_delta)
        for horse, amount in allocated.items():
            out[horse] = out.get(horse, 0.0) + amount
    return out, delta_pool


class ComboSpan:
    """連贏 and 位置Q inflow between the first and last stored combo frames.

    Frames without combo odds in between are bridged.
    """

    def __init__(self) -> None:
        self.spans: dict[str, SpanInflow] = {}
        self._last: dict[str, tuple[dict[str, float], float]] = {}
        self.used = False

    def add(self, snap: OddsSnapshot, *, restart: bool = False) -> None:
        if restart:
            self._last.clear()
        if snap.combo is None:
            return
        for pool, money in snap.combo.money.items():
            total = snap.combo.pools[pool]
            last = self._last.get(pool)
            if last is not None and money:
                self.used = True
                self.spans.setdefault(pool, SpanInflow()).add_holdings(
                    last[0], money, total - last[1]
                )
            if money:
                self._last[pool] = (money, total)

    @property
    def pool(self) -> float:
        return sum(span.pool for span in self.spans.values())

    def inflow(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for span in self.spans.values():
            for horse, amount in span.inflow().items():
                out[horse] = out.get(horse, 0.0) + amount
        return out


def combo_changed(t1: OddsSnapshot, t2: OddsSnapshot) -> bool:
    if not combo_ready(t1, t2):
        return False
    return t1.combo != t2.combo


def attach_combos(snaps: list[OddsSnapshot], rows: Mapping[str, ComboMoney]) -> list[OddsSnapshot]:
    """Attach combo money only to frames that have a stored combination row."""
    if not rows or not snaps:
        return snaps
    out: list[OddsSnapshot] = []
    for snap in snaps:
        found = rows.get(snap.fetched_at)
        out.append(snap if found is None else replace(snap, combo=found))
    return out


class ComboMoneyIndex:
    """Cached per-race combo money read from ``data/combos``."""

    def __init__(self, store_path: str | Path) -> None:
        self.store = ComboStore(default_combo_dir(store_path))
        self._lock = threading.Lock()
        self._cache: dict[tuple[int, int], dict[str, Any]] = {}

    def _add(self, rows: dict[str, ComboMoney], lines: Iterable[str | bytes]) -> None:
        for line in lines:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            money = combo_money(row)
            if money is not None:
                rows[str(row.get("fetched_at"))] = money

    def rows(self, date_id: int, scene_num: int) -> dict[str, ComboMoney]:
        path = self.store.path_for(date_id, scene_num)
        gz = path.with_name(path.name + ".gz")
        try:
            gz_stamp = gz.stat().st_mtime_ns
        except OSError:
            gz_stamp = None
        try:
            st = path.stat()
            ino, size = st.st_ino, st.st_size
        except OSError:
            ino, size = None, 0
        if gz_stamp is None and ino is None:
            return {}
        key = (int(date_id), int(scene_num))
        with self._lock:
            entry = self._cache.get(key)
            if (entry is None or entry["gz"] != gz_stamp or entry["ino"] != ino
                    or size < entry["offset"]):
                entry = {"gz": gz_stamp, "ino": ino, "offset": 0, "rows": {}}
                if gz_stamp is not None:
                    try:
                        with gzip.open(gz, "rt", encoding="utf-8") as fh:
                            self._add(entry["rows"], fh)
                    except (OSError, EOFError):
                        pass
                if len(self._cache) >= 16:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[key] = entry
            if ino is not None and size > entry["offset"]:
                try:
                    with path.open("rb") as fh:
                        fh.seek(entry["offset"])
                        chunk = fh.read()
                except OSError:
                    chunk = b""
                end = chunk.rfind(b"\n") + 1
                if end:
                    rows = dict(entry["rows"])
                    self._add(rows, chunk[:end].splitlines())
                    entry["rows"] = rows
                    entry["offset"] += end
            return entry["rows"]

    def attach(self, snaps: list[OddsSnapshot]) -> list[OddsSnapshot]:
        if not snaps or not self.store.directory.is_dir():
            return snaps
        scene = snaps[-1].scene_num
        dates = {int(s.date_id) for s in snaps if s.date_id is not None}
        if len(dates) == 1:
            return attach_combos(snaps, self.rows(next(iter(dates)), scene))
        out: list[OddsSnapshot] = []
        by_date: dict[Any, list[OddsSnapshot]] = {}
        for snap in snaps:
            by_date.setdefault(snap.date_id, []).append(snap)
        for did, group in by_date.items():
            out.extend(group if did is None else attach_combos(group, self.rows(int(did), scene)))
        out.sort(key=lambda s: s.fetched_at)
        return out
