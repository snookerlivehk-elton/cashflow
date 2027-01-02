"""Locked T-10 top six of the 資金趨向指數, one file per race under ``data/trend_picks``.

Only the background poller writes, and only once per race. Races without a
file (recorded before this existed) are computed from their snapshots.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .flow_trend import PICK_MIN, cached_picks, race_picks
from .sampling import scene_post_time, snapshot_time

log = logging.getLogger(__name__)


def picks_path(store_path: str | Path, date_id: int, scene: int) -> Path:
    return Path(store_path).resolve().parent / "trend_picks" / f"{int(date_id)}_scene{int(scene)}.json"


def load_picks(store_path: str | Path, date_id: int | None, scene: int) -> dict[str, Any] | None:
    if date_id is None:
        return None
    try:
        return json.loads(picks_path(store_path, date_id, scene).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def picks_for(store_path: str | Path, snaps: list, date_id: int | None, scene: int) -> dict[str, Any] | None:
    return load_picks(store_path, date_id, scene) or cached_picks(snaps)


class PicksLocker:
    """Writes each race's top six once its first frame past T-10 is stored."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self._done: set[tuple[int, int]] = set()
        self._next = 0.0

    def check(self, date_id: int | None, scenes: list[int], now: datetime, *, every: float = 10.0) -> int:
        if date_id is None or time.monotonic() < self._next:
            return 0
        self._next = time.monotonic() + every
        written = 0
        for scene in scenes:
            key = (int(date_id), int(scene))
            if key in self._done:
                continue
            path = picks_path(self.store.path, *key)
            if path.exists():
                self._done.add(key)
                continue
            snaps = self.store.load_scene(scene, date_id=date_id)
            if not snaps:
                continue
            post, last = scene_post_time(snaps), snapshot_time(snaps[-1])
            if post is None or last is None or last < post - timedelta(minutes=PICK_MIN):
                continue
            self._done.add(key)
            # Races long finished when this started stay computed, unwritten.
            if now - post > timedelta(hours=1):
                continue
            got = race_picks(snaps)
            if not got or got["status"] != "ready":
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({**got, "date_id": key[0], "scene_num": key[1], "locked": True},
                                      ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
            written += 1
        return written
