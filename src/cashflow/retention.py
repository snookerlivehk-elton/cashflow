"""Retain ~N race days of raw snapshots and curve JSON.

Product default: keep the newest ``DEFAULT_RETENTION_RACE_DAYS`` distinct
``date_id`` values (race meetings). Older raw JSONL rows are compressed into
``archive/snapshots/{date_id}.jsonl.gz`` before they are removed, and the
matching curve files are pruned. Checkpoints, official results and 模擬投注
records are kept long term.

Within the retention window, raw odds/pool snapshots stay so T-30→封盤
curves can be rebuilt — not checkpoints-only.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .models import OddsSnapshot
from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)

DEFAULT_RETENTION_RACE_DAYS = 15

_SCENE_FILE_RE = re.compile(r"^(?P<date_id>\d+|na)_scene(?P<scene>\d+)\.json$")
_ARCHIVE_FILE_RE = re.compile(r"^(?P<date_id>\d+)\.jsonl\.gz$")


@dataclass
class RetentionReport:
    keep_race_days: int
    kept_date_ids: list[int] = field(default_factory=list)
    dropped_date_ids: list[int] = field(default_factory=list)
    snapshots_removed: int = 0
    curve_files_removed: int = 0
    archived_date_ids: list[int] = field(default_factory=list)
    archive_errors: dict[int, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "keep_race_days": self.keep_race_days,
            "kept_date_ids": list(self.kept_date_ids),
            "dropped_date_ids": list(self.dropped_date_ids),
            "snapshots_removed": self.snapshots_removed,
            "curve_files_removed": self.curve_files_removed,
            "archived_date_ids": list(self.archived_date_ids),
            "archive_errors": {str(k): v for k, v in self.archive_errors.items()},
        }


def list_date_ids(store: JsonlSnapshotStore) -> list[int]:
    """Distinct numeric date_ids in the snapshot store, ascending."""
    seen: set[int] = set()
    for snap in store.iter_all():
        if snap.date_id is not None:
            seen.add(int(snap.date_id))
    return sorted(seen)


def date_ids_to_keep(
    all_ids: Iterable[int], *, keep_race_days: int = DEFAULT_RETENTION_RACE_DAYS
) -> list[int]:
    """Newest ``keep_race_days`` date_ids (by numeric order)."""
    ids = sorted({int(x) for x in all_ids})
    if keep_race_days <= 0:
        return []
    return ids[-keep_race_days:]


def prune_snapshots_by_date_ids(
    store: JsonlSnapshotStore,
    *,
    drop_date_ids: Iterable[int],
) -> int:
    """Rewrite JSONL omitting snapshots whose date_id is in drop set."""
    drop = {int(x) for x in drop_date_ids}
    if not drop or not store.path.exists():
        return 0

    kept = []
    removed = 0
    for snap in store.iter_all():
        if snap.date_id is not None and int(snap.date_id) in drop:
            removed += 1
            continue
        kept.append(snap)

    if removed == 0:
        return 0

    tmp = store.path.with_suffix(store.path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for snap in kept:
            fh.write(json.dumps(snap.to_dict(), ensure_ascii=False) + "\n")
    tmp.replace(store.path)
    log.info(
        "retention pruned %s snapshots for date_ids=%s → %s remain",
        removed,
        sorted(drop),
        len(kept),
    )
    return removed


def prune_dated_json_dir(
    directory: str | Path,
    *,
    drop_date_ids: Iterable[int],
) -> int:
    """Delete ``{date_id}_scene*.json`` files for dropped race days."""
    drop = {int(x) for x in drop_date_ids}
    root = Path(directory)
    if not drop or not root.is_dir():
        return 0

    removed = 0
    for path in list(root.glob("*_scene*.json")):
        m = _SCENE_FILE_RE.match(path.name)
        if not m:
            continue
        did = m.group("date_id")
        if did == "na":
            continue
        if int(did) in drop:
            try:
                path.unlink()
                removed += 1
            except OSError as exc:
                log.warning("failed to remove %s: %s", path, exc)
    if removed:
        log.info(
            "retention removed %s files under %s for date_ids=%s",
            removed,
            root,
            sorted(drop),
        )
    return removed


def default_archive_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "archive" / "snapshots"


def archive_path(store_path: str | Path, date_id: int) -> Path:
    return default_archive_dir(store_path) / f"{int(date_id)}.jsonl.gz"


def list_archived_date_ids(store_path: str | Path) -> list[int]:
    """Race days that still have a compressed snapshot archive. Does not delete."""
    root = default_archive_dir(store_path)
    if not root.is_dir():
        return []
    found: list[int] = []
    for path in root.iterdir():
        match = _ARCHIVE_FILE_RE.match(path.name)
        if match and path.is_file():
            found.append(int(match.group("date_id")))
    return sorted(found)


def load_archived_day(store_path: str | Path, date_id: int) -> dict[int, list[OddsSnapshot]]:
    """Compressed snapshots of one race day, keyed by scene."""
    path = archive_path(store_path, date_id)
    scenes: dict[int, list[OddsSnapshot]] = {}
    if not path.is_file():
        return scenes
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                snap = OddsSnapshot.from_dict(json.loads(line))
                scenes.setdefault(int(snap.scene_num), []).append(snap)
    for snaps in scenes.values():
        snaps.sort(key=lambda s: s.fetched_at)
    return scenes


def archive_snapshots(store_path: str | Path, date_id: int, snaps: Iterable[OddsSnapshot]) -> Path:
    """Merge snapshots into the day's compressed archive and verify the file."""
    path = archive_path(store_path, date_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    merged: dict[tuple[int, str], OddsSnapshot] = {}
    for rows in load_archived_day(store_path, date_id).values():
        for snap in rows:
            merged[(int(snap.scene_num), snap.fetched_at)] = snap
    for snap in snaps:
        merged[(int(snap.scene_num), snap.fetched_at)] = snap
    ordered = sorted(merged.values(), key=lambda s: (s.fetched_at, int(s.scene_num)))
    tmp = path.with_name(path.name + ".tmp")
    try:
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            for snap in ordered:
                fh.write(json.dumps(snap.to_dict(), ensure_ascii=False) + "\n")
        with gzip.open(tmp, "rt", encoding="utf-8") as fh:
            written = sum(1 for _ in fh)
        if written != len(ordered):
            raise OSError(f"archive {path} holds {written} of {len(ordered)} snapshots")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


def apply_retention(
    store: JsonlSnapshotStore,
    *,
    curve_dir: str | Path | None = None,
    keep_race_days: int = DEFAULT_RETENTION_RACE_DAYS,
) -> RetentionReport:
    """Keep newest ``keep_race_days`` race meetings of raw snapshots and curves."""
    all_ids = list_date_ids(store)
    if curve_dir and Path(curve_dir).is_dir():
        for path in Path(curve_dir).glob("*_scene*.json"):
            m = _SCENE_FILE_RE.match(path.name)
            if m and m.group("date_id") != "na":
                all_ids.append(int(m.group("date_id")))
    all_ids = sorted(set(all_ids))

    kept = date_ids_to_keep(all_ids, keep_race_days=keep_race_days)
    drop = [d for d in all_ids if d not in set(kept)]
    report = RetentionReport(keep_race_days=keep_race_days, kept_date_ids=kept)
    if not drop:
        return report

    by_day: dict[int, list[OddsSnapshot]] = {d: [] for d in drop}
    for snap in store.iter_all():
        if snap.date_id is not None and int(snap.date_id) in by_day:
            by_day[int(snap.date_id)].append(snap)
    for did in drop:
        if not by_day[did]:
            continue
        try:
            archive_snapshots(store.path, did, by_day[did])
        except Exception as exc:  # noqa: BLE001 - keep raw rows on any archive failure
            log.warning("archive failed for date_id=%s: %s", did, exc)
            report.archive_errors[did] = str(exc)
            continue
        report.archived_date_ids.append(did)

    drop = [d for d in drop if d not in report.archive_errors]
    report.dropped_date_ids = drop
    if not drop:
        return report
    report.snapshots_removed = prune_snapshots_by_date_ids(store, drop_date_ids=drop)
    from .combo_store import ComboStore, default_combo_dir

    ComboStore(default_combo_dir(store.path)).compress_days(drop)
    if curve_dir:
        report.curve_files_removed = prune_dated_json_dir(
            curve_dir, drop_date_ids=drop
        )
    return report
