"""Lean in-memory ops event log for poller misses / errors.

Keeps a bounded ring of recent events so coordinators and agents can review
missed updates without dumping tech noise onto the consumer live board.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Iterable

from .parse import HKT
from .retention import DEFAULT_RETENTION_RACE_DAYS, list_date_ids
from .store import JsonlSnapshotStore

DEFAULT_OPS_CAPACITY = 200

# Lifecycle windows where dense polling is expected (seconds between snaps)
_DENSE_LIFE = {"LATE", "NEAR", "AT_POST"}
_DEFAULT_DENSE_GAP_SEC = 30.0  # flag if adjacent snaps farther apart than this


@dataclass
class OpsEvent:
    ts: str
    kind: str
    message: str
    scene_num: int | None = None
    date_id: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class OpsEventLog:
    """Thread-safe ring buffer of ops events."""

    def __init__(self, capacity: int = DEFAULT_OPS_CAPACITY) -> None:
        self.capacity = max(1, int(capacity))
        self._events: deque[OpsEvent] = deque(maxlen=self.capacity)
        self._lock = threading.Lock()
        self.started_at = datetime.now(tz=HKT).isoformat(timespec="seconds")
        self.last_poll_at: str | None = None
        self.polls_ok = 0
        self.polls_fail = 0

    def record(
        self,
        kind: str,
        message: str,
        *,
        scene_num: int | None = None,
        date_id: int | None = None,
        **detail: Any,
    ) -> OpsEvent:
        ev = OpsEvent(
            ts=datetime.now(tz=HKT).isoformat(timespec="milliseconds"),
            kind=kind,
            message=message,
            scene_num=scene_num,
            date_id=date_id,
            detail={k: v for k, v in detail.items() if v is not None},
        )
        with self._lock:
            self._events.append(ev)
            if kind.endswith("_fail") or kind in {"error", "poll_cycle_fail"}:
                self.polls_fail += 1
            elif kind in {"snapshot", "poll_ok", "off_meeting"}:
                self.polls_ok += 1
            if kind in {"poll_ok", "snapshot", "off_meeting", "poll_cycle_fail"}:
                self.last_poll_at = ev.ts
        return ev

    def mark_poll(self, *, ok: bool = True) -> None:
        with self._lock:
            self.last_poll_at = datetime.now(tz=HKT).isoformat(timespec="milliseconds")
            if ok:
                self.polls_ok += 1
            else:
                self.polls_fail += 1

    def list_events(
        self, *, limit: int = 100, kind: str | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._events)
        if kind:
            items = [e for e in items if e.kind == kind]
        items = items[-max(1, limit) :]
        return [e.to_dict() for e in reversed(items)]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            by_kind: dict[str, int] = {}
            for ev in self._events:
                by_kind[ev.kind] = by_kind.get(ev.kind, 0) + 1
            return {
                "started_at": self.started_at,
                "last_poll_at": self.last_poll_at,
                "polls_ok": self.polls_ok,
                "polls_fail": self.polls_fail,
                "event_count": len(self._events),
                "capacity": self.capacity,
                "by_kind": by_kind,
            }


def scan_snapshot_gaps(
    store: JsonlSnapshotStore,
    *,
    date_id: int | None = None,
    max_gap_sec: float = _DEFAULT_DENSE_GAP_SEC,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Find large gaps between dense-lifecycle snapshots (likely missed polls)."""
    by_scene: dict[tuple[int | None, int], list] = {}
    for snap in store.iter_all():
        if date_id is not None and snap.date_id != date_id:
            continue
        key = (snap.date_id, snap.scene_num)
        by_scene.setdefault(key, []).append(snap)

    gaps: list[dict[str, Any]] = []
    for (did, scene), snaps in by_scene.items():
        snaps = sorted(snaps, key=lambda s: s.fetched_at)
        for a, b in zip(snaps, snaps[1:]):
            if a.lifecycle not in _DENSE_LIFE and b.lifecycle not in _DENSE_LIFE:
                continue
            try:
                t0 = datetime.fromisoformat(a.fetched_at)
                t1 = datetime.fromisoformat(b.fetched_at)
            except ValueError:
                continue
            gap = (t1 - t0).total_seconds()
            if gap <= max_gap_sec:
                continue
            gaps.append(
                {
                    "kind": "snapshot_gap",
                    "date_id": did,
                    "scene_num": scene,
                    "from": a.fetched_at,
                    "to": b.fetched_at,
                    "gap_sec": round(gap, 1),
                    "lifecycle_from": a.lifecycle,
                    "lifecycle_to": b.lifecycle,
                    "message": (
                        f"場 {scene} 臨場間隔 {gap:.0f}s "
                        f"(>{max_gap_sec:.0f}s)"
                    ),
                }
            )
    gaps.sort(key=lambda g: g["to"], reverse=True)
    return gaps[:limit]


def history_days_payload(
    store: JsonlSnapshotStore,
    *,
    curve_index: Iterable[tuple[int | None, int]] = (),
    checkpoint_index: Iterable[tuple[int | None, int]] = (),
    keep_race_days: int = DEFAULT_RETENTION_RACE_DAYS,
) -> dict[str, Any]:
    """List retained race days with per-scene curve/checkpoint/snapshot counts."""
    curve_set = {(d, s) for d, s in curve_index}
    cp_set = {(d, s) for d, s in checkpoint_index}

    # Aggregate snapshot counts per (date_id, scene)
    counts: dict[tuple[int, int], dict[str, Any]] = {}
    from .seal import effective_lifecycle, resolve_seal

    sealed_scenes: set[tuple[int, int]] = set()
    by_scene: dict[tuple[int, int], list[Any]] = {}
    for snap in store.iter_all():
        if snap.date_id is None:
            continue
        key = (int(snap.date_id), int(snap.scene_num))
        row = counts.setdefault(
            key,
            {
                "date_id": key[0],
                "scene_num": key[1],
                "snapshot_count": 0,
                "lifecycle": None,
                "fetched_at": None,
            },
        )
        row["snapshot_count"] += 1
        row["lifecycle"] = snap.lifecycle
        row["fetched_at"] = snap.fetched_at
        by_scene.setdefault(key, []).append(snap)
    for key, snaps in by_scene.items():
        snaps.sort(key=lambda s: s.fetched_at)
        snaps = store.with_ended_recordings(snaps)
        seal = resolve_seal(snaps)
        counts[key]["lifecycle"] = effective_lifecycle(snaps, seal)
        if seal.sealed:
            sealed_scenes.add(key)

    # Include curve/checkpoint-only days (raw may be pruned)
    for did, scene in curve_set | cp_set:
        if did is None:
            continue
        key = (int(did), int(scene))
        if key not in counts:
            counts[key] = {
                "date_id": key[0],
                "scene_num": key[1],
                "snapshot_count": 0,
                "lifecycle": "SEALED" if key in sealed_scenes else None,
                "fetched_at": None,
            }

    curve_keys = {(int(d), int(s)) for d, s in curve_set if d is not None}
    cp_keys = {(int(d), int(s)) for d, s in cp_set if d is not None}

    by_day: dict[int, list[dict[str, Any]]] = {}
    for (did, scene), row in counts.items():
        key = (did, scene)
        entry = {
            **row,
            "has_curve": key in curve_keys,
            "has_checkpoints": key in cp_keys,
            "sealed": key in sealed_scenes,
        }
        by_day.setdefault(did, []).append(entry)

    date_ids = sorted(by_day.keys(), reverse=True)
    # Also merge date_ids from store list (empty days unlikely)
    for did in list_date_ids(store):
        if did not in by_day:
            date_ids.append(did)
    date_ids = sorted(set(date_ids), reverse=True)[:keep_race_days]

    days = []
    for did in date_ids:
        scenes = sorted(by_day.get(did, []), key=lambda r: r["scene_num"])
        days.append(
            {
                "date_id": did,
                "scene_count": len(scenes),
                "scenes": scenes,
            }
        )

    return {
        "keep_race_days": keep_race_days,
        "date_ids": date_ids,
        "days": days,
    }


def ops_status_payload(
    *,
    event_log: OpsEventLog,
    store: JsonlSnapshotStore,
    meeting_active: bool,
    running_status: int | None,
    poller_running: bool,
    retention: dict[str, Any] | None = None,
    date_id: int | None = None,
    event_limit: int = 80,
    gap_limit: int = 40,
) -> dict[str, Any]:
    gaps = scan_snapshot_gaps(store, date_id=date_id, limit=gap_limit)
    events = event_log.list_events(limit=event_limit)
    return {
        "meeting_active": meeting_active,
        "running_status": running_status,
        "poller_running": poller_running,
        "off_day": meeting_active is False,
        "retention": retention or {},
        "summary": event_log.summary(),
        "events": events,
        "gaps": gaps,
        "generated_at": datetime.now(tz=HKT).isoformat(timespec="seconds"),
        "uptime_hint_sec": round(time.monotonic(), 1),
    }
