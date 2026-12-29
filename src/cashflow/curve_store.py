"""Bounded persistence for late-window curve series + optional raw prune.

Charts read from these compact per-scene JSON files. After a race seals,
raw JSONL snapshots for that scene may be discarded while curves remain
for post-race replay.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Iterable

from .curves import (
    DEFAULT_LATE_WINDOW_SEC,
    DEFAULT_MAX_POINTS,
    DEFAULT_TOP_HORSES,
    CurveSeries,
    build_late_curve,
)
from .models import OddsSnapshot
from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)


class CurveSeriesStore:
    """One JSON file per (date_id, scene_num) under a directory."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, scene_num: int, date_id: int | None) -> Path:
        did = "na" if date_id is None else str(date_id)
        return self.directory / f"{did}_scene{scene_num}.json"

    def save(self, series: CurveSeries) -> Path:
        path = self._path(series.scene_num, series.date_id)
        payload = json.dumps(series.to_dict(), ensure_ascii=False, indent=2) + "\n"
        tmp = path.with_name(path.name + ".tmp")
        with self._lock:
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(path)
        return path

    def _read_series(self, path: Path) -> CurveSeries | None:
        try:
            return CurveSeries.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            log.warning("failed to read curves %s: %s", path, exc)
            return None

    def load(
        self, scene_num: int, *, date_id: int | None = None
    ) -> CurveSeries | None:
        # Exact date_id first; else newest matching scene*.json
        with self._lock:
            if date_id is not None:
                path = self._path(scene_num, date_id)
                if path.exists():
                    return self._read_series(path)
                return None
            matches = sorted(self.directory.glob(f"*_scene{scene_num}.json"))
            if not matches:
                return None
            return self._read_series(matches[-1])

    def upsert_from_snapshots(
        self,
        snapshots: list[OddsSnapshot],
        *,
        late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
        max_points: int = DEFAULT_MAX_POINTS,
        top_n: int = DEFAULT_TOP_HORSES,
    ) -> CurveSeries | None:
        series = build_late_curve(
            snapshots,
            late_window_sec=late_window_sec,
            max_points=max_points,
            top_n=top_n,
        )
        if series is None:
            return None
        self.save(series)
        return series

    def list_scenes(self) -> list[tuple[int | None, int]]:
        out: list[tuple[int | None, int]] = []
        for path in sorted(self.directory.glob("*_scene*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                out.append((data.get("date_id"), int(data["scene_num"])))
            except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
        return out


def prune_raw_snapshots(
    store: JsonlSnapshotStore,
    *,
    drop_scenes: Iterable[int],
    date_id: int | None = None,
) -> int:
    """Rewrite JSONL omitting snapshots for given sealed scenes (same date_id).

    Returns number of lines removed. Curve series should already be saved.
    """
    drop = set(int(x) for x in drop_scenes)
    if not drop or not store.path.exists():
        return 0

    from .retention import archive_snapshots

    kept: list[OddsSnapshot] = []
    dropped: dict[int, list[OddsSnapshot]] = {}
    removed = 0
    for snap in store.iter_all():
        if snap.scene_num in drop and (date_id is None or snap.date_id == date_id):
            removed += 1
            if snap.date_id is not None:
                dropped.setdefault(int(snap.date_id), []).append(snap)
            continue
        kept.append(snap)

    if removed == 0:
        return 0
    for did, rows in dropped.items():
        archive_snapshots(store.path, did, rows)

    tmp = store.path.with_suffix(store.path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for snap in kept:
            fh.write(json.dumps(snap.to_dict(), ensure_ascii=False) + "\n")
    tmp.replace(store.path)
    log.info(
        "pruned %s raw snapshots for scenes=%s date_id=%s → %s remain",
        removed,
        sorted(drop),
        date_id,
        len(kept),
    )
    return removed


def ensure_curve_for_scene(
    snap_store: JsonlSnapshotStore,
    curve_store: CurveSeriesStore,
    scene_num: int,
    *,
    date_id: int | None = None,
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
    max_points: int = DEFAULT_MAX_POINTS,
    top_n: int = DEFAULT_TOP_HORSES,
    prune_raw_when_sealed: bool = False,
) -> CurveSeries | None:
    """Rebuild curve from snapshots, persist; optionally drop raw after seal."""
    snaps = snap_store.load_scene(scene_num, date_id=date_id)
    if len(snaps) < 2:
        # Fall back to previously persisted series (raw may already be pruned)
        return curve_store.load(scene_num, date_id=date_id)

    series = curve_store.upsert_from_snapshots(
        snaps,
        late_window_sec=late_window_sec,
        max_points=max_points,
        top_n=top_n,
    )
    if series and series.sealed and prune_raw_when_sealed:
        prune_raw_snapshots(
            snap_store,
            drop_scenes=[scene_num],
            date_id=series.date_id,
        )
    return series
