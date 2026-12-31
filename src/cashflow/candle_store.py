"""Per-scene candle JSON written after 封盤. Page requests only read the file."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from .candles import CANDLE_VERSION, build_candle_board, build_live_candle_board
from .models import OddsSnapshot
from .seal import resolve_seal
from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)


def default_candle_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "candles"


class CandleStore:
    """One JSON file per (date_id, scene_num) under a directory."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, scene_num: int, date_id: int | None) -> Path:
        did = "na" if date_id is None else str(date_id)
        return self.directory / f"{did}_scene{scene_num}.json"

    def save(self, payload: dict[str, Any]) -> Path:
        path = self._path(int(payload["scene_num"]), payload.get("date_id"))
        raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        tmp = path.with_name(path.name + ".tmp")
        with self._lock:
            tmp.write_text(raw, encoding="utf-8")
            tmp.replace(path)
        return path

    def load(
        self, scene_num: int, *, date_id: int | None = None
    ) -> dict[str, Any] | None:
        with self._lock:
            if date_id is not None:
                path = self._path(scene_num, date_id)
                if path.exists():
                    return self._read(path)
                return None
            matches = sorted(self.directory.glob(f"*_scene{scene_num}.json"))
            if not matches:
                return None
            return self._read(matches[-1])

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            log.warning("failed to read candles %s: %s", path, exc)
            return None
        return data if isinstance(data, dict) else None


def persist_scene_candles(
    store: JsonlSnapshotStore,
    candles: CandleStore,
    scene: int,
    *,
    date_id: int | None,
    last_scene: int | None = None,
) -> dict[str, Any] | None:
    """Write candles for one sealed race. Skip when the stored file is current."""
    if date_id is None or not store.scene_is_sealed(scene, date_id):
        return candles.load(scene, date_id=date_id)
    snaps = store.load_scene(scene, date_id=date_id)
    if not snaps:
        return candles.load(scene, date_id=date_id)
    seal = resolve_seal(snaps)
    if not seal.sealed:
        return candles.load(scene, date_id=date_id)
    if last_scene is None:
        scenes = store.scenes_for(int(date_id))
        last_scene = max(scenes) if scenes else scene
    existing = candles.load(scene, date_id=date_id)
    if (
        existing is not None
        and existing.get("candle_version") == CANDLE_VERSION
        and existing.get("seal_at") == seal.anchor_at
        and existing.get("last_scene") == last_scene
        and existing.get("sealed")
    ):
        return existing
    previous = store.load_scene(scene - 1, date_id=date_id) if scene > 1 else []
    payload = build_candle_board(
        snaps, previous_snaps=previous, last_scene=last_scene
    )
    if payload is None:
        return existing
    candles.save(payload)
    return payload


def persist_sealed_candles(
    store: JsonlSnapshotStore,
    candles: CandleStore,
) -> None:
    """Write candle files for every sealed race that still has snapshots."""
    for date_id in store.date_ids():
        scenes = store.scenes_for(date_id)
        last_scene = max(scenes) if scenes else None
        for scene in scenes:
            if not store.scene_is_sealed(scene, date_id):
                continue
            persist_scene_candles(
                store,
                candles,
                scene,
                date_id=date_id,
                last_scene=last_scene,
            )


def candles_payload(
    candles: CandleStore,
    *,
    scene: int,
    date_id: int | None,
) -> dict[str, Any]:
    """Read a stored candle file. Do not recompute from snapshots."""
    stored = candles.load(scene, date_id=date_id)
    if stored is None:
        return {
            "ready": False,
            "scene_num": scene,
            "date_id": date_id,
            "message_zh": "燭圖尚未生成。單場確認封盤後或賽日完結批次會寫入，打開頁面不會重算。",
        }
    out = dict(stored)
    out["ready"] = True
    return out


def _snap_stamp(snaps: list[OddsSnapshot]) -> tuple[int, str | None]:
    if not snaps:
        return (0, None)
    return (len(snaps), snaps[-1].fetched_at)


class LiveCandleCache:
    """Keep the live candle board between polls.

    An unchanged snapshot stamp returns the cached board. A longer stamp
    reuses closed 30-second buckets and rebuilds only the open tail.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[tuple[int | None, int], dict[str, Any]] = {}
        self.full_builds = 0
        self.tail_builds = 0
        self.cache_hits = 0

    def payload(
        self,
        store: JsonlSnapshotStore,
        *,
        scene: int,
        date_id: int | None,
    ) -> dict[str, Any]:
        snaps = store.load_scene(scene, date_id=date_id) if date_id is not None else []
        previous = (
            store.load_scene(scene - 1, date_id=date_id)
            if date_id is not None and scene > 1
            else []
        )
        scenes = store.scenes_for(int(date_id)) if date_id is not None else []
        last_scene = max(scenes) if scenes else scene
        sealed_now = bool(date_id is not None and store.scene_is_sealed(scene, date_id))
        stamp = (_snap_stamp(snaps), _snap_stamp(previous), last_scene, sealed_now)
        key = (date_id, int(scene))
        with self._lock:
            cached = self._items.get(key)
            if cached and cached.get("stamp") == stamp and cached.get("payload"):
                self.cache_hits += 1
                out = dict(cached["payload"])
                out["ready"] = True
                out["update"] = "cached"
                return out
            resume = None
            if (
                cached
                and cached.get("payload")
                and cached.get("stamp")
                and stamp[0][0] > cached["stamp"][0][0]
                and cached["stamp"][1] == stamp[1]
                and cached["stamp"][2] == stamp[2]
                and cached["stamp"][3] == stamp[3]
                and not sealed_now
            ):
                resume = cached["payload"]
        built = build_live_candle_board(
            snaps,
            previous_snaps=previous,
            last_scene=last_scene,
            resume=resume,
        )
        if built is None:
            return {
                "ready": False,
                "scene_num": scene,
                "date_id": date_id,
                "live": True,
                "message_zh": "T-30 後才顯示資金陰陽燭。",
            }
        with self._lock:
            if resume is not None and built.get("closed_epoch") is not None:
                self.tail_builds += 1
                update = "tail"
            else:
                self.full_builds += 1
                update = "full"
            built = dict(built)
            built["ready"] = True
            built["update"] = update
            self._items[key] = {"stamp": stamp, "payload": built}
            return dict(built)
