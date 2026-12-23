"""Retain ~N race days of snapshots + derived curve/checkpoint JSON.

Product default: keep the newest ``DEFAULT_RETENTION_RACE_DAYS`` distinct
``date_id`` values (race meetings). Older raw JSONL rows and matching
``{date_id}_scene*.json`` files under curves/checkpoints are pruned.

Within the retention window, raw odds/pool snapshots stay so T-30→封盤
curves can be rebuilt — not checkpoints-only.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)

DEFAULT_RETENTION_RACE_DAYS = 15

_SCENE_FILE_RE = re.compile(r"^(?P<date_id>\d+|na)_scene(?P<scene>\d+)\.json$")


@dataclass
class RetentionReport:
    keep_race_days: int
    kept_date_ids: list[int] = field(default_factory=list)
    dropped_date_ids: list[int] = field(default_factory=list)
    snapshots_removed: int = 0
    curve_files_removed: int = 0
    checkpoint_files_removed: int = 0

    def to_dict(self) -> dict:
        return {
            "keep_race_days": self.keep_race_days,
            "kept_date_ids": list(self.kept_date_ids),
            "dropped_date_ids": list(self.dropped_date_ids),
            "snapshots_removed": self.snapshots_removed,
            "curve_files_removed": self.curve_files_removed,
            "checkpoint_files_removed": self.checkpoint_files_removed,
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


def apply_retention(
    store: JsonlSnapshotStore,
    *,
    curve_dir: str | Path | None = None,
    checkpoint_dir: str | Path | None = None,
    results_dir: str | Path | None = None,
    returns_dir: str | Path | None = None,
    keep_race_days: int = DEFAULT_RETENTION_RACE_DAYS,
) -> RetentionReport:
    """Keep newest ``keep_race_days`` race meetings; prune older data."""
    all_ids = list_date_ids(store)
    # Also consider date_ids that only exist as curve/checkpoint files
    for directory in (curve_dir, checkpoint_dir):
        if not directory:
            continue
        root = Path(directory)
        if not root.is_dir():
            continue
        for path in root.glob("*_scene*.json"):
            m = _SCENE_FILE_RE.match(path.name)
            if m and m.group("date_id") != "na":
                all_ids.append(int(m.group("date_id")))
    for directory in (results_dir, returns_dir):
        if not directory:
            continue
        root = Path(directory)
        if not root.is_dir():
            continue
        for path in root.glob("*.json"):
            try:
                all_ids.append(int(path.stem))
            except ValueError:
                continue
    all_ids = sorted(set(all_ids))

    kept = date_ids_to_keep(all_ids, keep_race_days=keep_race_days)
    drop = [d for d in all_ids if d not in set(kept)]
    report = RetentionReport(
        keep_race_days=keep_race_days,
        kept_date_ids=kept,
        dropped_date_ids=drop,
    )
    if not drop:
        return report

    report.snapshots_removed = prune_snapshots_by_date_ids(store, drop_date_ids=drop)
    if curve_dir:
        report.curve_files_removed = prune_dated_json_dir(
            curve_dir, drop_date_ids=drop
        )
    if checkpoint_dir:
        report.checkpoint_files_removed = prune_dated_json_dir(
            checkpoint_dir, drop_date_ids=drop
        )
    if results_dir:
        from .result_store import ResultStore

        ResultStore(results_dir).prune(drop)
    if returns_dir:
        from .return_store import ReturnStore

        ReturnStore(returns_dir).prune(drop)
    return report
