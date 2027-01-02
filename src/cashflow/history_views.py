"""Precomputed history-page responses for sealed races.

Each file under ``data/fund_frames`` holds the gzipped JSON of the endpoints
the history page reads for one race. Its name carries a fingerprint of the
code, the race's snapshots and every stored file those responses depend on.
The builder only reads; responses that would need a write elsewhere are left
out and keep using the normal path.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
import threading
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

log = logging.getLogger(__name__)

VIEWS_VERSION = 1
MEMORY_RACES = 8
_FILE_RE = re.compile(r"^views_(?P<date_id>\d+)_scene(?P<scene>\d+)\.(?P<key>[0-9a-f]+)\.json\.gz$")


def file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def dir_stamp(directory: Path) -> tuple[Any, ...]:
    try:
        names = sorted(p for p in Path(directory).iterdir() if p.suffix == ".json")
    except OSError:
        return ()
    return tuple((p.name, file_stamp(p)) for p in names)


def pack(payload: Any) -> bytes:
    return gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"), 5)


def encode_views(views: dict[str, Any]) -> bytes:
    parts = {name: pack(value) for name, value in views.items()}
    head = json.dumps([[name, len(part)] for name, part in parts.items()]).encode()
    return head + b"\n" + b"".join(parts.values())


def decode_views(blob: bytes) -> dict[str, bytes]:
    head, body = blob.split(b"\n", 1)
    out, pos = {}, 0
    for name, size in json.loads(head):
        out[name] = body[pos:pos + size]
        pos += size
    if pos != len(body):
        raise ValueError("truncated views")
    return out


class _RaceStore:
    """Read-only stand-in for the snapshot store inside the worker."""

    def __init__(self, path: str, races: dict[int, list], scenes: list[int]) -> None:
        self.path = Path(path)
        self._races = races
        self._scenes = scenes

    def load_scene(self, scene_num: int, *, date_id: int | None = None) -> list:
        return list(self._races.get(int(scene_num), []))

    def scenes_for(self, date_id: int) -> list[int]:
        return list(self._scenes)


class _ReadOnlyCheckpoints:
    def __init__(self, board: Any) -> None:
        self.board = board

    def load(self, scene_num: int, *, date_id: int | None = None) -> Any:
        return self.board

    def upsert_from_snapshots(self, snapshots: list, **kwargs: Any) -> Any:
        return self.board


def build_views(job: dict[str, Any]) -> dict[str, Any]:
    """Responses of the history endpoints, from the same builders the server uses."""
    from . import web
    from .curves import build_late_curve

    cfg, scene, date_id, snaps = job["cfg"], job["scene"], job["date_id"], job["snaps"]
    store = _RaceStore(cfg["store_path"], {scene: snaps, scene - 1: job["previous"]}, job["scenes"])
    key = {"scene": scene, "date_id": date_id}
    views: dict[str, Any] = {
        "money-list": web.money_list_payload(store, last_scene=job["last_scene"], **key),
        "fund-board": web.fund_board_payload(store, **key),
        "rank-points": web.rank_points_payload(store, **key),
        "index-boards": web.index_boards_payload(store, **key),
        "anomalies": web.anomalies_payload(store, **key),
        "pool-index": web.pool_index_payload(store, **key),
    }
    board = job["board"]
    if board is not None:
        views["checkpoints"] = {"scene_num": scene, "date_id": date_id, "board": board.to_dict()}
        if job["board_final"]:
            app = SimpleNamespace(
                store=store, checkpoints=_ReadOnlyCheckpoints(board), poller=None,
                min_delta_i=cfg["min_delta_i"], min_delta_p=cfg["min_delta_p"],
                late_window_sec=cfg["late_window_sec"],
            )
            views["consensus"] = web.consensus_payload(app, **key)
            if not cfg["prune_raw"]:
                series = build_late_curve(
                    snaps, late_window_sec=cfg["late_window_sec"],
                    max_points=cfg["curve_max_points"], top_n=cfg["curve_top_n"],
                )
                if series is not None:
                    views["curves"] = {"scene_num": scene, "date_id": date_id, "series": series.to_dict()}
    return views


class HistoryViews:
    def __init__(self, frames: Any, app: Any, last_scene: Callable[[int], int | None]) -> None:
        self.frames = frames
        self.app = app
        self.last_scene = last_scene
        self.cfg = {
            "store_path": str(Path(app.store.path).resolve()),
            "min_delta_i": app.min_delta_i, "min_delta_p": app.min_delta_p,
            "late_window_sec": app.late_window_sec, "curve_max_points": app.curve_max_points,
            "curve_top_n": app.curve_top_n, "prune_raw": app.prune_raw_when_sealed,
        }
        self._lock = threading.Lock()
        self._memory: OrderedDict[str, dict[str, bytes]] = OrderedDict()
        self._checked: dict[tuple[int, int], Any] = {}
        self._paths: dict[tuple[int, int], tuple[Any, Path]] = {}

    def _deps(self, race: tuple[int, int]) -> tuple[Any, ...]:
        from .form_store import default_form_dir
        from .horse_cards import default_runner_dir
        from .result_store import default_results_dir

        did, scene = race
        path = self.cfg["store_path"]
        return (
            file_stamp(self.app.checkpoints._path(scene, did)),
            file_stamp(default_results_dir(path) / f"{did}.json"),
            file_stamp(default_form_dir(path) / f"{did}.json"),
            file_stamp(default_runner_dir(path) / f"{did}_scene{scene}.json"),
            self.last_scene(did),
        )

    def _inputs(self, race: tuple[int, int]) -> tuple[Path, list, list, tuple[Any, ...]] | None:
        did, scene = race
        store = self.app.store
        if not store.scene_is_sealed(scene, did):
            return None
        snaps = store.load_scene(scene, date_id=did)
        previous = store.load_scene(scene - 1, date_id=did) if scene > 1 else []
        deps = self._deps(race)
        raw = repr((
            VIEWS_VERSION, self.frames.key_for(race, snaps),
            self.frames.key_for((did, scene - 1), previous) if previous else "",
            deps, sorted((k, v) for k, v in self.cfg.items() if k != "store_path"),
        ))
        key = hashlib.sha256(raw.encode()).hexdigest()[:24]
        return self.frames.directory / f"views_{did}_scene{scene}.{key}.json.gz", snaps, previous, deps

    def _lookup(self, race: tuple[int, int]) -> Path | None:
        did, scene = race
        store = self.app.store
        if not store.scene_is_sealed(scene, did):
            return None
        combos = store.combos.store
        quick = (
            file_stamp(store.path), self._deps(race),
            file_stamp(combos.path_for(did, scene)), file_stamp(combos.path_for(did, scene - 1)),
        )
        with self._lock:
            hit = self._paths.get(race)
        if hit is not None and hit[0] == quick:
            return hit[1]
        found = self._inputs(race)
        if found is None:
            return None
        with self._lock:
            self._paths[race] = (quick, found[0])
        return found[0]

    def get(self, name: str, scene: int, date_id: int | None) -> bytes | None:
        """Gzipped response, or None to compute it the normal way."""
        if date_id is None:
            return None
        race = (int(date_id), int(scene))
        path = self._lookup(race)
        if path is None:
            return None
        with self._lock:
            views = self._memory.get(path.name)
            if views is not None:
                self._memory.move_to_end(path.name)
        if views is None:
            try:
                views = decode_views(path.read_bytes())
            except FileNotFoundError:
                self.frames.want_views(race)
                return None
            except (OSError, ValueError, TypeError):
                log.warning("unreadable history views %s", path.name)
                path.unlink(missing_ok=True)
                self.frames.want_views(race)
                return None
            with self._lock:
                self._memory[path.name] = views
                while len(self._memory) > MEMORY_RACES:
                    self._memory.popitem(last=False)
        return views.get(name)

    def stale(self, race: tuple[int, int], stamp: Any) -> bool:
        return self._checked.get(race) != (stamp, self._deps(race))

    def build(self, race: tuple[int, int], stamp: Any = None) -> bool:
        from .checkpoint_stats import board_has_stat_boards, drop_absent_horses
        from .scoring_version import SCORING_VERSION
        from .seal import resolve_seal

        did, scene = race
        found = self._inputs(race)
        if found is None:
            return False
        path, snaps, previous, deps = found
        if not path.is_file():
            board = self.app.checkpoints.load(scene, date_id=did)
            if board is not None and not board.sealed:
                board = None
            # Only when the normal path would hand back this stored board untouched.
            final = bool(
                board is not None and board.stat_boards_locked and board_has_stat_boards(board)
                and (board.scoring_version != SCORING_VERSION
                     or (resolve_seal(snaps).anchor_at == board.post_time and not drop_absent_horses(board)))
            )
            blob = self.frames.run_job({
                "views": True, "cfg": self.cfg, "date_id": did, "scene": scene, "snaps": snaps,
                "previous": previous, "scenes": self.app.store.scenes_for(did),
                "last_scene": deps[-1], "board": board, "board_final": final,
            })
            if self._deps(race) != deps:
                return False
            self.frames.directory.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(blob)
            tmp.replace(path)
            for other, old in self._files():
                if other == race and old != path:
                    old.unlink(missing_ok=True)
        self._checked[race] = (stamp, deps)
        return True

    def _files(self) -> list[tuple[tuple[int, int], Path]]:
        if not self.frames.directory.is_dir():
            return []
        out = []
        for path in self.frames.directory.iterdir():
            m = _FILE_RE.match(path.name)
            if m:
                out.append(((int(m["date_id"]), int(m["scene"])), path))
        return out

    def prune(self) -> None:
        days = set(self.app.store.date_ids())
        for race, path in self._files():
            if race[0] not in days:
                path.unlink(missing_ok=True)


class ResponseCache:
    """Small in-memory cache of encoded responses, valid while a stamp holds."""

    def __init__(self, size: int = 24) -> None:
        self.size = size
        self._lock = threading.Lock()
        self._items: OrderedDict[Any, tuple[Any, bytes]] = OrderedDict()

    def get(self, key: Any, stamp: Any, build: Callable[[], Any]) -> bytes:
        with self._lock:
            hit = self._items.get(key)
            if hit is not None and hit[0] == stamp:
                self._items.move_to_end(key)
                return hit[1]
        body = pack(build())
        with self._lock:
            self._items[key] = (stamp, body)
            self._items.move_to_end(key)
            while len(self._items) > self.size:
                self._items.popitem(last=False)
        return body
