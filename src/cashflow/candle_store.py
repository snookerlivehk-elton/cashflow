"""Per-scene candle JSON written after 封盤. Page requests only read the file."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from .candles import CANDLE_VERSION, build_candle_board
from .history_archive import archived_day_scenes, history_scene_snapshots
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


def _candles_from_archive(
    store: JsonlSnapshotStore,
    candles: CandleStore,
    *,
    scene: int,
    date_id: int,
) -> dict[str, Any]:
    """Rebuild one archived race from compressed snapshots. Do not invent frames."""
    snaps, source, error = history_scene_snapshots(store, scene, date_id)
    if error or source != "archive":
        stored = candles.load(scene, date_id=date_id)
        if stored is not None and not error:
            out = dict(stored)
            out["ready"] = True
            return out
        return {
            "ready": False,
            "scene_num": scene,
            "date_id": date_id,
            "message_zh": error or "這個賽日沒有已壓縮快照，不能顯示這項資料。",
        }
    seal = resolve_seal(snaps)
    if not seal.sealed:
        return {
            "ready": False,
            "scene_num": scene,
            "date_id": date_id,
            "message_zh": "這個已壓縮賽日尚未確認封盤，不能顯示陰陽燭。",
        }
    previous, _prev_source, _prev_error = history_scene_snapshots(store, scene - 1, date_id)
    day_scenes, _day_error = archived_day_scenes(store, date_id)
    last_scene = max(day_scenes) if day_scenes else scene
    payload = build_candle_board(
        snaps,
        previous_snaps=previous if scene > 1 else [],
        last_scene=last_scene,
    )
    if payload is None:
        return {
            "ready": False,
            "scene_num": scene,
            "date_id": date_id,
            "message_zh": "已壓縮快照不足以畫出陰陽燭。",
        }
    candles.save(payload)
    out = dict(payload)
    out["ready"] = True
    out["source"] = "archive"
    return out


def candles_payload(
    candles: CandleStore,
    *,
    scene: int,
    date_id: int | None,
    store: JsonlSnapshotStore | None = None,
) -> dict[str, Any]:
    """Read a stored candle file. Archived days may rebuild from gzip snapshots."""
    if store is not None and date_id is not None and not store.has_date(int(date_id)):
        return _candles_from_archive(store, candles, scene=scene, date_id=int(date_id))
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
