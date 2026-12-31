"""JSONL snapshot store keyed by (date_id, scene_num, fetched_at)."""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Iterator

from .combo_inflow import ComboMoneyIndex
from .models import OddsSnapshot
from .race_date import near_post_race_date, recorded_race_date
from .seal import is_legacy_tail, is_post_signal, mark_recording_ended, resolve_seal


def meeting_date_id(
    store: "JsonlSnapshotStore", poller_date_id: int | None = None
) -> int | None:
    """Live meeting date: poller date_id when known, else newest stored date."""
    if poller_date_id is not None:
        return int(poller_date_id)
    return store.latest_date_id()


class JsonlSnapshotStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._by_scene: dict[int, list[OddsSnapshot]] = defaultdict(list)
        self._date_ids: set[int] = set()
        self._recorded_dates: dict[int, str] = {}
        self._near_post_dates: dict[int, tuple[str, str]] = {}
        self._offset = 0
        self._ino: int | None = None
        self._mtime_ns: int | None = None
        self._first_post: dict[tuple[int, int], str] = {}
        self._finished: dict[int, tuple[int, set[int]]] = {}
        self._summaries: dict[tuple[int, int], dict] = {}
        self._summary_dirty: set[tuple[int, int]] = set()
        self.combos = ComboMoneyIndex(self.path)

    def append(self, snapshot: OddsSnapshot) -> None:
        with self._lock:
            self._refresh_index()
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(snapshot.to_dict(), ensure_ascii=False) + "\n")
            self._ingest(snapshot)
            self._remember_stat()

    def extend(self, snapshots: Iterable[OddsSnapshot]) -> None:
        rows = list(snapshots)
        with self._lock:
            self._refresh_index()
            with self.path.open("a", encoding="utf-8") as fh:
                for snap in rows:
                    fh.write(json.dumps(snap.to_dict(), ensure_ascii=False) + "\n")
            for snap in rows:
                self._ingest(snap)
            self._remember_stat()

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
        with self._lock:
            self._refresh_index()
            snaps = list(self._by_scene.get(int(scene_num), ()))
        if date_id is not None:
            snaps = [s for s in snaps if s.date_id == date_id]
        snaps.sort(key=lambda s: s.fetched_at)
        return self.combos.attach(self.with_ended_recordings(snaps))

    def with_ended_recordings(self, snaps: list[OddsSnapshot]) -> list[OddsSnapshot]:
        """Confirm old recordings that stopped before 90 quiet seconds were stored."""
        if not snaps or not is_legacy_tail(snaps[-1]):
            return snaps
        last = snaps[-1]
        if last.date_id is None:
            return snaps
        did = int(last.date_id)
        day = [s for s in snaps if s.date_id is not None and int(s.date_id) == did]
        if resolve_seal(day).sealed or not self._recording_ended(did, last):
            return snaps
        return mark_recording_ended(snaps)

    def _recording_ended(self, did: int, last: OddsSnapshot) -> bool:
        scene = int(last.scene_num)
        with self._lock:
            self._refresh_index()
            if any(d > did for d in self._date_ids):
                return True
            if any(
                d == did and n > scene and at > last.fetched_at
                for (d, n), at in self._first_post.items()
            ):
                return True
        return scene in self._finished_scenes(did)

    def _finished_scenes(self, did: int) -> set[int]:
        path = self.path.parent / "results" / f"{did}.json"
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return set()
        cached = self._finished.get(did)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        try:
            races = json.loads(path.read_text(encoding="utf-8")).get("races") or {}
            done = {
                int(k) for k, race in races.items()
                if str(k).isdigit() and isinstance(race, dict) and race.get("finish")
            }
        except (OSError, ValueError, AttributeError):
            done = set()
        self._finished[did] = (stamp, done)
        return done

    def latest_date_id(self) -> int | None:
        """Newest numeric date_id currently in the store."""
        with self._lock:
            self._refresh_index()
            if not self._date_ids:
                return None
            return max(self._date_ids)

    def race_date_for(self, date_id: int) -> str | None:
        """Race date recorded on, or implied near post by, a meeting's snapshots."""
        did = int(date_id)
        with self._lock:
            self._refresh_index()
            recorded = self._recorded_dates.get(did)
            if recorded is not None:
                return recorded
            near = self._near_post_dates.get(did)
            return near[1] if near is not None else None

    def date_ids(self) -> list[int]:
        with self._lock:
            self._refresh_index()
            return sorted(self._date_ids)

    def scenes_for(self, date_id: int) -> list[int]:
        did = int(date_id)
        with self._lock:
            self._refresh_index()
            return sorted(
                scene for scene, rows in self._by_scene.items()
                if any(s.date_id is not None and int(s.date_id) == did for s in rows)
            )

    def scene_summaries(self) -> list[dict]:
        """Per-race snapshot count, lifecycle and 封盤 flag. Does not copy snapshot lists."""
        with self._lock:
            self._refresh_index()
            self._refresh_summaries()
            return [dict(row) for row in self._summaries.values()]

    def scene_is_sealed(self, scene_num: int, date_id: int | None) -> bool:
        if date_id is None:
            return False
        key = (int(date_id), int(scene_num))
        with self._lock:
            self._refresh_index()
            self._refresh_summaries()
            row = self._summaries.get(key)
            return bool(row and row.get("sealed"))

    def _refresh_summaries(self) -> None:
        dirty = self._summary_dirty
        if not dirty and self._summaries:
            return
        keys = dirty or {
            (int(snap.date_id), int(scene))
            for scene, rows in self._by_scene.items()
            for snap in rows
            if snap.date_id is not None
        }
        from .seal import effective_lifecycle, resolve_seal

        for did, scene in keys:
            snaps = [
                snap for snap in self._by_scene.get(scene, ())
                if snap.date_id is not None and int(snap.date_id) == did
            ]
            if not snaps:
                self._summaries.pop((did, scene), None)
                continue
            snaps.sort(key=lambda snap: snap.fetched_at)
            snaps = self.with_ended_recordings(snaps)
            seal = resolve_seal(snaps)
            last = snaps[-1]
            self._summaries[(did, scene)] = {
                "date_id": did,
                "scene_num": scene,
                "snapshot_count": len(snaps),
                "lifecycle": effective_lifecycle(snaps, seal),
                "fetched_at": last.fetched_at,
                "sealed": bool(seal.sealed),
            }
        self._summary_dirty = set()

    def has_date(self, date_id: int) -> bool:
        with self._lock:
            self._refresh_index()
            return int(date_id) in self._date_ids

    def count(self) -> int:
        with self._lock:
            self._refresh_index()
            return sum(len(rows) for rows in self._by_scene.values())

    def _ingest(self, snap: OddsSnapshot) -> None:
        self._by_scene[int(snap.scene_num)].append(snap)
        if snap.date_id is not None:
            did = int(snap.date_id)
            self._date_ids.add(did)
            key = (did, int(snap.scene_num))
            self._summary_dirty.add(key)
            if key not in self._first_post and is_post_signal(snap):
                self._first_post[key] = snap.fetched_at
            recorded = recorded_race_date(snap)
            if recorded is not None:
                self._recorded_dates[did] = recorded
            elif did not in self._recorded_dates:
                prev = self._near_post_dates.get(did)
                stamp = str(snap.fetched_at)
                if prev is None or stamp < prev[0]:
                    near = near_post_race_date(snap)
                    if near is not None:
                        self._near_post_dates[did] = (stamp, near)

    def _remember_stat(self) -> None:
        if not self.path.exists():
            self._offset = 0
            self._ino = None
            self._mtime_ns = None
            return
        st = self.path.stat()
        self._offset = st.st_size
        self._ino = st.st_ino
        self._mtime_ns = st.st_mtime_ns

    def _reset_index(self) -> None:
        self._by_scene = defaultdict(list)
        self._date_ids = set()
        self._recorded_dates = {}
        self._near_post_dates = {}
        self._first_post = {}
        self._summaries = {}
        self._summary_dirty = set()
        self._offset = 0

    def _refresh_index(self) -> None:
        """Read only new JSONL bytes; rebuild if the file was rewritten."""
        if not self.path.exists():
            self._reset_index()
            self._ino = None
            self._mtime_ns = None
            return

        st = self.path.stat()
        rewritten = (
            self._ino is not None
            and (
                st.st_ino != self._ino
                or st.st_size < self._offset
                or (st.st_size == self._offset and st.st_mtime_ns != self._mtime_ns)
            )
        )
        if rewritten or self._ino is None:
            self._reset_index()

        if st.st_size == self._offset and not rewritten and self._ino is not None:
            return

        with self.path.open(encoding="utf-8") as fh:
            fh.seek(self._offset)
            chunk = fh.read()
            self._offset = fh.tell()

        if not chunk:
            self._ino = st.st_ino
            self._mtime_ns = st.st_mtime_ns
            return

        for line in chunk.splitlines():
            line = line.strip()
            if not line:
                continue
            self._ingest(OddsSnapshot.from_dict(json.loads(line)))

        st = self.path.stat()
        self._ino = st.st_ino
        self._mtime_ns = st.st_mtime_ns
        self._offset = st.st_size
