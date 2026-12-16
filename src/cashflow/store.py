"""JSONL snapshot store keyed by (date_id, scene_num, fetched_at)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Iterator

from .models import OddsSnapshot


class JsonlSnapshotStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, snapshot: OddsSnapshot) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(snapshot.to_dict(), ensure_ascii=False) + "\n")

    def extend(self, snapshots: Iterable[OddsSnapshot]) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            for snap in snapshots:
                fh.write(json.dumps(snap.to_dict(), ensure_ascii=False) + "\n")

    def iter_all(self) -> Iterator[OddsSnapshot]:
        if not self.path.exists():
            return
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                yield OddsSnapshot.from_dict(json.loads(line))

    def load_scene(
        self, scene_num: int, *, date_id: int | None = None
    ) -> list[OddsSnapshot]:
        out = [
            s
            for s in self.iter_all()
            if s.scene_num == scene_num
            and (date_id is None or s.date_id == date_id)
        ]
        out.sort(key=lambda s: s.fetched_at)
        return out

    def count(self) -> int:
        if not self.path.exists():
            return 0
        with self.path.open(encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())
