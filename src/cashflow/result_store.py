"""Persist parsed HKJC meeting results next to the snapshot store."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger(__name__)


def default_results_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "results"


class ResultStore:
    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def path_for(self, date_id: int) -> Path:
        return self.directory / f"{int(date_id)}.json"

    def load(self, date_id: int) -> dict[str, Any] | None:
        path = self.path_for(date_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("failed to read results %s: %s", path, exc)
            return None
        return data if isinstance(data, dict) else None

    def save(self, date_id: int, payload: dict[str, Any]) -> Path:
        path = self.path_for(date_id)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
        return path

    def list_date_ids(self) -> list[int]:
        ids: list[int] = []
        if not self.directory.is_dir():
            return ids
        for path in self.directory.glob("*.json"):
            try:
                ids.append(int(path.stem))
            except ValueError:
                continue
        return sorted(ids)

    def prune(self, drop_date_ids: Iterable[int]) -> int:
        drop = {int(x) for x in drop_date_ids}
        removed = 0
        for date_id in drop:
            path = self.path_for(date_id)
            if not path.is_file():
                continue
            try:
                path.unlink()
                removed += 1
            except OSError as exc:
                log.warning("failed to remove %s: %s", path, exc)
        return removed
