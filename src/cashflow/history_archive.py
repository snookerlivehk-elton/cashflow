"""Read compressed race-day snapshots for history candles and checkpoint nodes.

The working snapshot window stays on the live store. History falls back to
``archive/snapshots/{date_id}.jsonl.gz`` only when that day is no longer in the
working store. Archives are read, never deleted. Missing archives are reported;
snapshots are not invented.
"""

from __future__ import annotations

from typing import Any

from .models import OddsSnapshot
from .retention import archive_path, list_archived_date_ids, load_archived_day
from .seal import effective_lifecycle, is_legacy_tail, mark_recording_ended, resolve_seal
from .store import JsonlSnapshotStore

NO_ARCHIVE_ZH = "這個賽日沒有已壓縮快照，不能顯示這項資料。"
ARCHIVE_READ_FAILED_ZH = "已壓縮快照讀取失敗，不能顯示這項資料。"
SCENE_ARCHIVE_MISSING_ZH = "這一場沒有已壓縮快照，不能顯示這項資料。"


def _prepare_archived_snaps(store: JsonlSnapshotStore, snaps: list[OddsSnapshot]) -> list[OddsSnapshot]:
    rows = list(snaps)
    rows.sort(key=lambda snap: snap.fetched_at)
    if rows and is_legacy_tail(rows[-1]) and not resolve_seal(rows).sealed:
        rows = mark_recording_ended(rows)
    return store.combos.attach(rows)


def archived_day_scenes(
    store: JsonlSnapshotStore, date_id: int
) -> tuple[dict[int, list[OddsSnapshot]] | None, str | None]:
    """Return prepared scenes, or ``(None, message)`` when the archive cannot be used."""
    path = archive_path(store.path, date_id)
    if not path.is_file():
        return None, NO_ARCHIVE_ZH
    try:
        raw = load_archived_day(store.path, date_id)
    except Exception:  # noqa: BLE001 - a broken archive must not invent frames
        return None, ARCHIVE_READ_FAILED_ZH
    if not raw:
        return None, NO_ARCHIVE_ZH
    return {scene: _prepare_archived_snaps(store, snaps) for scene, snaps in raw.items()}, None


def history_scene_snapshots(
    store: JsonlSnapshotStore, scene: int, date_id: int | None
) -> tuple[list[OddsSnapshot], str, str | None]:
    """Working snapshots when the day is still stored; otherwise the archive.

    Returns ``(snaps, source, error_zh)``. ``source`` is ``working``, ``archive``,
    or ``missing``. Live callers that omit ``date_id`` stay on the working store.
    """
    if date_id is None or store.has_date(int(date_id)):
        return store.load_scene(scene, date_id=date_id), "working", None
    scenes, error = archived_day_scenes(store, int(date_id))
    if error:
        return [], "missing", error
    assert scenes is not None
    snaps = scenes.get(int(scene), [])
    if not snaps:
        return [], "missing", SCENE_ARCHIVE_MISSING_ZH
    return snaps, "archive", None


def archived_history_days(
    store: JsonlSnapshotStore,
    *,
    exclude_date_ids: set[int] | None = None,
    checkpoint_index: set[tuple[int, int]] | None = None,
) -> list[dict[str, Any]]:
    """History buttons for archived days outside the working snapshot window."""
    skip = {int(x) for x in (exclude_date_ids or set())}
    checkpoints = checkpoint_index or set()
    days: list[dict[str, Any]] = []
    for date_id in sorted(list_archived_date_ids(store.path), reverse=True):
        if date_id in skip or store.has_date(date_id):
            continue
        scenes_map, error = archived_day_scenes(store, date_id)
        if error or not scenes_map:
            days.append(
                {
                    "date_id": date_id,
                    "scene_count": 0,
                    "scenes": [],
                    "archived": True,
                    "archive_error": error or NO_ARCHIVE_ZH,
                }
            )
            continue
        scenes = []
        for scene_num, snaps in sorted(scenes_map.items()):
            seal = resolve_seal(snaps)
            last = snaps[-1]
            scenes.append(
                {
                    "date_id": date_id,
                    "scene_num": int(scene_num),
                    "snapshot_count": len(snaps),
                    "lifecycle": effective_lifecycle(snaps, seal),
                    "fetched_at": last.fetched_at,
                    "has_curve": False,
                    "has_checkpoints": (date_id, int(scene_num)) in checkpoints,
                    "sealed": bool(seal.sealed),
                    "archived": True,
                }
            )
        days.append(
            {
                "date_id": date_id,
                "scene_count": len(scenes),
                "scenes": scenes,
                "archived": True,
            }
        )
    return days
