"""連贏 and 位置Q combination odds recorded with each snapshot.

One JSONL file per race under ``data/combos/{date_id}_scene{n}.jsonl``. Each
row shares ``fetched_at`` with its snapshot and carries the QIN and QPL pool
totals. Older race days are gzipped. ``combo_inflow`` turns stored rows into
per-horse money for the money-flow indexes. Missing rows are not invented.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Iterable, Mapping

from .models import OddsSnapshot

log = logging.getLogger(__name__)

_FILE_RE = re.compile(r"^(?P<date_id>\d+)_scene(?P<scene>\d+)\.jsonl(?P<gz>\.gz)?$")


def default_combo_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "combos"


def _combo_key(raw: Any) -> str | None:
    parts = str(raw).split("_")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    a, b = sorted(parts, key=int)
    return f"{a}_{b}"


def _parse_list(raw: Any) -> tuple[dict[str, float], dict[str, int], dict[str, str]]:
    odds: dict[str, float] = {}
    types: dict[str, int] = {}
    other: dict[str, str] = {}
    if not isinstance(raw, Mapping):
        return odds, types, other
    for name, item in raw.items():
        key = _combo_key(name)
        if key is None:
            continue
        value = item.get("value") if isinstance(item, Mapping) else item
        try:
            number = float(value)
        except (TypeError, ValueError):
            if value not in (None, ""):
                other[key] = str(value)
            continue
        if number <= 0:
            continue
        odds[key] = number
        kind = item.get("type") if isinstance(item, Mapping) else None
        if isinstance(kind, int) and kind:
            types[key] = kind
    return odds, types, other


def combo_record(rank_payload: Mapping[str, Any] | None, snap: OddsSnapshot) -> dict[str, Any] | None:
    """Combination row for one snapshot, or None when the rank data has none."""
    if not isinstance(rank_payload, Mapping) or snap.date_id is None:
        return None
    data = rank_payload.get("data") if isinstance(rank_payload.get("data"), Mapping) else rank_payload
    rank_date = data.get("date_id")
    if rank_date is not None and str(rank_date) != str(snap.date_id):
        return None
    qin, qin_type, qin_other = _parse_list(data.get("qin_list"))
    qpl, qpl_type, qpl_other = _parse_list(data.get("qpl_list"))
    if not qin and not qpl:
        return None
    pool = snap.pool or {}
    row: dict[str, Any] = {
        "fetched_at": snap.fetched_at,
        "date_id": int(snap.date_id),
        "scene_num": int(snap.scene_num),
        "pool": {"QIN": pool.get("QIN"), "QPL": pool.get("QPL")},
        "qin": qin,
        "qpl": qpl,
    }
    for name, value in (("qin_type", qin_type), ("qpl_type", qpl_type),
                        ("qin_other", qin_other), ("qpl_other", qpl_other)):
        if value:
            row[name] = value
    return row


class ComboStore:
    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self._lock = threading.Lock()

    def path_for(self, date_id: int, scene_num: int) -> Path:
        return self.directory / f"{int(date_id)}_scene{int(scene_num)}.jsonl"

    def append(self, row: Mapping[str, Any]) -> Path:
        path = self.path_for(row["date_id"], row["scene_num"])
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        return path

    def load_scene(self, date_id: int, scene_num: int) -> list[dict[str, Any]]:
        """Rows of one race in time order, from the plain or gzipped file."""
        path = self.path_for(date_id, scene_num)
        gz = path.with_name(path.name + ".gz")
        rows: dict[str, dict[str, Any]] = {}
        for source, opener in ((gz, gzip.open), (path, open)):
            if not source.is_file():
                continue
            with opener(source, "rt", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        log.warning("skipping broken combo row in %s", source)
                        continue
                    rows[str(row.get("fetched_at"))] = row
        return [rows[k] for k in sorted(rows)]

    def load_recent(self, date_id: int, scene_num: int, since: str) -> list[dict[str, Any]]:
        """Rows from the one at or before ``since`` onwards, read from the file end."""
        path = self.path_for(date_id, scene_num)
        if not path.is_file():
            return self.load_scene(date_id, scene_num)
        rows: dict[str, dict[str, Any]] = {}
        with path.open("rb") as fh:
            pos = fh.seek(0, 2)
            rest = b""
            while pos > 0:
                step = min(pos, 256_000)
                pos -= step
                fh.seek(pos)
                lines = (fh.read(step) + rest).split(b"\n")
                rest = lines.pop(0) if pos > 0 else b""
                for line in reversed(lines):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    at = str(row.get("fetched_at"))
                    rows.setdefault(at, row)
                    if at <= since:
                        return [rows[k] for k in sorted(rows)]
        if path.with_name(path.name + ".gz").is_file():
            return self.load_scene(date_id, scene_num)
        return [rows[k] for k in sorted(rows)]

    def list_scenes(self) -> list[tuple[int, int]]:
        found: set[tuple[int, int]] = set()
        if self.directory.is_dir():
            for path in self.directory.iterdir():
                m = _FILE_RE.match(path.name)
                if m:
                    found.add((int(m["date_id"]), int(m["scene"])))
        return sorted(found)

    def compress_days(self, date_ids: Iterable[int]) -> int:
        """Gzip the files of finished race days. Returns files compressed."""
        wanted = {int(d) for d in date_ids}
        done = 0
        with self._lock:
            for did, scene in self.list_scenes():
                path = self.path_for(did, scene)
                if did not in wanted or not path.is_file():
                    continue
                gz = path.with_name(path.name + ".gz")
                tmp = gz.with_name(gz.name + ".tmp")
                try:
                    with gzip.open(tmp, "wb") as out:
                        if gz.is_file():
                            with gzip.open(gz, "rb") as old:
                                shutil.copyfileobj(old, out)
                        with path.open("rb") as src:
                            shutil.copyfileobj(src, out)
                    tmp.replace(gz)
                    path.unlink()
                    done += 1
                except (OSError, EOFError) as exc:
                    tmp.unlink(missing_ok=True)
                    log.warning("failed to compress %s: %s", path, exc)
        return done
