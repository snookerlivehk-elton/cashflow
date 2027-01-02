"""Precomputed funds-table frames for sealed races.

Every frame of a sealed race's timeline is built once, with the same
``build_fund_board`` and ``attach_fund_display`` calls ``/api/fund-board``
uses, and kept as one gzipped JSON file under ``data/fund_frames``. The file
name carries a fingerprint of the code and of the race's snapshots, so any
change to either makes the old file unreachable.

Building runs in a separate low-priority process, one race at a time. Horse
names and finishing places are added when serving. Files here are derived
data only; nothing outside this directory is written.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import pickle
import re
import subprocess
import sys
import threading
import time
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from .flow_trend import race_picks, trend_frames
from .trend_picks import load_picks
from .fund_board import _finish_places, attach_fund_display, build_fund_board, fund_timeline
from .horse_cards import attach_horse_cards
from .index_frames import build_index_frames
from .index_cache import INDEX_CACHE, _same_series, reuse_intervals
from .models import OddsSnapshot
from .scoring_version import SCORING_VERSION
from .seal import resolve_seal

log = logging.getLogger(__name__)

FORMAT_VERSION = 7
MAX_TOTAL_BYTES = 200 * 1024 * 1024
MEMORY_RACES = 12
SCAN_SEC = 60.0
START_DELAY_SEC = 30.0
BUILD_TIMEOUT_SEC = 900.0
RETRY_SEC = 1800.0
# Share of one core the worker may use while a meeting is live.
LIVE_DUTY = 0.3

_FILE_RE = re.compile(r"^(?P<date_id>\d+)_scene(?P<scene>\d+)\.(?P<key>[0-9a-f-]+)\.json\.gz$")
# Modules that cannot change what a frame shows.
_UNRELATED = {"web.py", "changelog.py", "cli.py", "api.py", "ops.py", "client.py",
              "stake_calc.py", "stake_calc_ui.py"}

CELL_KEYS = ("combined_ref", "combined", "win", "pla", "qin", "qpl")
POOL_KEYS = ("WIN", "PLA", "QIN", "QPL")


def default_frames_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "fund_frames"


def horse_names(horses: list[str], store_path: str | Path, *, scene: int, date_id: int | None) -> dict[str, Any]:
    cards = attach_horse_cards(
        {"rows": [{"horse": h} for h in horses]}, store_path=store_path, scene=scene, date_id=date_id,
    )
    return {row["horse"]: row.get("name") for row in cards["rows"]}


def code_fingerprint() -> str:
    digest = hashlib.sha256(f"{FORMAT_VERSION}:{SCORING_VERSION}".encode())
    for path in sorted(Path(__file__).resolve().parent.glob("*.py")):
        if path.name in _UNRELATED:
            continue
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def data_fingerprint(snaps: list[OddsSnapshot]) -> str:
    digest = hashlib.sha256()
    for s in snaps:
        row = (
            s.fetched_at, s.date_id, s.scene_num, s.win, s.pla, s.pool,
            s.scene_status, s.focus_type, s.time_bar, s.lifecycle,
            s.stagnant_win_frames, s.raw_meta,
            None if s.combo is None else (s.combo.money, s.combo.pools),
        )
        digest.update(json.dumps(row, default=str, separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()[:24]


def _cell(cell: dict[str, Any] | None) -> list[Any] | None:
    return None if cell is None else [cell["score"], cell["score_text"], cell["mark"]]


def pack_frame(payload: dict[str, Any]) -> list[Any]:
    """Only what the funds table draws. Scores keep full precision for sorting."""
    pools = payload.get("pools") or {}
    rows = [
        [
            row["horse"], row["odds_win"], row["odds_pla"], row["odds_win_ref"],
            row["odds_win_ref_move"], row["win_move"], row["pla_move"],
            *(_cell(row[key]) for key in CELL_KEYS),
        ]
        for row in payload.get("rows") or []
    ]
    boards = [
        [[p["horse"], p.get("event_count")] for p in board["picks"]]
        for board in payload["index_summary"]["boards"]
    ]
    return [
        payload.get("as_of"), payload.get("replay_at"), payload.get("ref_at"),
        payload.get("ref_rule_zh"), payload.get("threshold"), bool(payload.get("window")),
        bool(payload.get("has_combos")), payload.get("empty_reason"),
        [pools.get(k) for k in POOL_KEYS], rows, boards,
    ]


def build_frames(
    snaps: list[OddsSnapshot], *, scene: int, date_id: int, duty: float = 1.0,
    picks: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """All frames of one sealed race, or None when there is nothing to replay."""
    if not snaps or not resolve_seal(snaps).sealed:
        return None
    timeline = fund_timeline(snaps)
    times = timeline["frames"]
    if len(times) < 2:
        return None
    frames: list[Any] = []
    horses: dict[str, None] = {}
    payload: dict[str, Any] = {}
    for i, at in enumerate(times):
        began = time.monotonic()
        # The last frame is what the page shows without ``at``.
        target = None if i == len(times) - 1 else at
        payload = build_fund_board(snaps, at=target, with_timeline=False)
        attach_fund_display(
            payload, snaps, store_path="", scene=scene, date_id=date_id, at=target, places={}
        )
        frames.append(pack_frame(payload))
        for row in payload.get("rows") or []:
            horses[str(row["horse"])] = None
        if duty < 1.0:
            time.sleep((time.monotonic() - began) * (1.0 / duty - 1.0))
    return {
        "ready": True,
        "format": FORMAT_VERSION,
        "date_id": date_id,
        "scene_num": scene,
        "timeline": timeline,
        "boards": [[b["key"], b["title"]] for b in payload["index_summary"]["boards"]],
        "horses": list(horses),
        "frames": frames,
        "trend": _trend(snaps, times),
        "trend_picks": picks or _picks(snaps),
    }


def _picks(snaps: list[OddsSnapshot]) -> dict[str, Any] | None:
    try:
        return race_picks(snaps)
    except Exception:  # noqa: BLE001
        return None


def _trend(snaps: list[OddsSnapshot], times: list[str]) -> list[Any] | None:
    try:
        return trend_frames(snaps, times)
    except Exception:  # noqa: BLE001 - the funds table must not depend on this
        return None


def _dumps(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def encode_frames(doc: dict[str, Any], index: dict[str, Any] | None = None) -> bytes:
    """One header line, then the gzipped funds frames and index frames.

    Both live in one file so they share invalidation, pruning and the size cap.
    """
    body = gzip.compress(_dumps(doc), 6)
    if index is None:
        return _dumps(doc["horses"]) + b"\n" + body
    head = _dumps({"horses": doc["horses"], "split": len(body)})
    return head + b"\n" + body + gzip.compress(_dumps(index), 6)


def _worker_main() -> None:
    try:
        os.nice(19)
    except (AttributeError, OSError):
        pass
    job = pickle.loads(sys.stdin.buffer.read())
    if job.get("views"):
        from .history_views import build_views, encode_views

        sys.stdout.buffer.write(encode_views(build_views(job)))
        sys.stdout.buffer.flush()
        return
    INDEX_CACHE.max_entries = 8
    reuse_intervals(True)
    doc = build_frames(job["snaps"], scene=job["scene"], date_id=job["date_id"], duty=job["duty"],
                       picks=job.get("picks"))
    if doc is not None:
        index = None
        try:
            index = build_index_frames(
                job["snaps"], doc["timeline"], scene=job["scene"], date_id=job["date_id"], duty=job["duty"]
            )
        except Exception:  # noqa: BLE001 - the funds table must not depend on this
            index = {"ready": False, "pending": False}
        sys.stdout.buffer.write(encode_frames(doc, index))
        sys.stdout.buffer.flush()


class FundFrames:
    def __init__(
        self,
        store: Any,
        *,
        directory: str | Path | None = None,
        live_meeting: Callable[[], tuple[bool, int | None]] = lambda: (False, None),
        max_bytes: int = MAX_TOTAL_BYTES,
        scan_sec: float = SCAN_SEC,
        start_delay: float = START_DELAY_SEC,
    ) -> None:
        self.store = store
        self.directory = Path(directory) if directory else default_frames_dir(store.path)
        self.live_meeting = live_meeting
        self.max_bytes = max_bytes
        self.scan_sec = scan_sec
        self.start_delay = start_delay
        self.code = code_fingerprint()
        self._lock = threading.Lock()
        self._keys: dict[tuple[int, int], tuple[tuple[OddsSnapshot, ...], str]] = {}
        self._memory: OrderedDict[tuple[str, bytes], bytes] = OrderedDict()
        self._wanted: OrderedDict[tuple[int, int], None] = OrderedDict()
        self._done: dict[tuple[int, int], tuple[Any, ...]] = {}
        self._failed: dict[Any, float] = {}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._child: subprocess.Popen | None = None
        self.views: Any = None
        self._wanted_views: OrderedDict[tuple[int, int], None] = OrderedDict()

    # --- lookup -------------------------------------------------------

    def key_for(self, race: tuple[int, int], snaps: list[OddsSnapshot]) -> str:
        with self._lock:
            hit = self._keys.get(race)
        if hit is not None and _same_series(hit[0], snaps):
            return hit[1]
        key = f"{self.code}-{data_fingerprint(snaps)}"
        with self._lock:
            self._keys[race] = (tuple(snaps), key)
        return key

    def path_for(self, race: tuple[int, int], key: str) -> Path:
        return self.directory / f"{race[0]}_scene{race[1]}.{key}.json.gz"

    def get(self, scene: int, date_id: int | None, *, index: bool = False) -> bytes | None:
        """Gzipped frames of a sealed race, or None to use the live path."""
        if date_id is None:
            return None
        race = (int(date_id), int(scene))
        snaps = self.store.load_scene(race[1], date_id=race[0])
        if not snaps or not resolve_seal(snaps).sealed:
            return None
        key = self.key_for(race, snaps)
        path = self.path_for(race, key)
        try:
            blob = path.read_bytes()
            head, body = blob.split(b"\n", 1)
            horses = json.loads(head)
            extra_body = b""
            if isinstance(horses, dict):
                split = int(horses["split"])
                horses, body, extra_body = horses["horses"], body[:split], body[split:]
        except FileNotFoundError:
            self.request(race)
            return None
        except (OSError, ValueError):
            log.warning("unreadable fund frames %s", path.name)
            self._discard(path, race)
            return None
        if index:
            if not extra_body:
                return gzip.compress(_dumps({"ready": False, "pending": False}))
            names = self._names(horses, race)
            slot = ("index:" + key, _dumps({"names": names}))
            with self._lock:
                if slot in self._memory:
                    self._memory.move_to_end(slot)
                    return self._memory[slot]
            try:
                raw = gzip.decompress(extra_body)
            except (OSError, EOFError, zlib.error):
                log.warning("broken index frames %s", path.name)
                self._discard(path, race)
                return None
            return self._remember(slot, gzip.compress(slot[1][:-1] + b"," + raw[1:], 5))
        extra = _dumps({
            "key": key,
            "names": self._names(horses, race),
            "places": _finish_places(str(self.store.path), race[0], race[1]),
        })
        slot = (key, extra)
        with self._lock:
            if slot in self._memory:
                self._memory.move_to_end(slot)
                return self._memory[slot]
        try:
            raw = gzip.decompress(body)
        except (OSError, EOFError, zlib.error):
            log.warning("broken fund frames %s", path.name)
            self._discard(path, race)
            return None
        return self._remember(slot, gzip.compress(extra[:-1] + b"," + raw[1:], 5))

    def _names(self, horses: list[str], race: tuple[int, int]) -> dict[str, Any]:
        return horse_names(horses, self.store.path, scene=race[1], date_id=race[0])

    def _remember(self, slot: tuple[str, bytes], out: bytes) -> bytes:
        with self._lock:
            self._memory[slot] = out
            while len(self._memory) > MEMORY_RACES:
                self._memory.popitem(last=False)
        return out

    def _discard(self, path: Path, race: tuple[int, int]) -> None:
        path.unlink(missing_ok=True)
        self._done.pop(race, None)
        self.request(race)

    def request(self, race: tuple[int, int]) -> None:
        with self._lock:
            self._wanted[race] = None
            self._wanted.move_to_end(race, last=False)
            while len(self._wanted) > 20:
                self._wanted.popitem()
        self._wake.set()

    # --- building -----------------------------------------------------

    def _files(self) -> list[tuple[tuple[int, int], Path]]:
        if not self.directory.is_dir():
            return []
        out = []
        for path in self.directory.iterdir():
            m = _FILE_RE.match(path.name)
            if m:
                out.append(((int(m["date_id"]), int(m["scene"])), path))
        return out

    def prune(self, keep: Path | None = None) -> None:
        """Drop files of pruned race days, then the oldest beyond the size cap."""
        days = set(self.store.date_ids())
        kept = []
        for race, path in self._files():
            if race[0] not in days:
                path.unlink(missing_ok=True)
            else:
                kept.append((race, path))
        sizes = {path: path.stat().st_size for _, path in kept}
        total = sum(sizes.values())
        for _, path in sorted(kept):
            if total <= self.max_bytes:
                break
            if path != keep:
                path.unlink(missing_ok=True)
                total -= sizes[path]

    def want_views(self, race: tuple[int, int]) -> None:
        with self._lock:
            if race in self._wanted_views:
                return
            self._wanted_views[race] = None
            while len(self._wanted_views) > 20:
                self._wanted_views.popitem(last=False)
        self._wake.set()

    def _run_worker(self, snaps: list[OddsSnapshot], race: tuple[int, int], duty: float) -> bytes:
        return self.run_job({"snaps": snaps, "date_id": race[0], "scene": race[1], "duty": duty,
                             "picks": load_picks(self.store.path, *race)})

    def run_job(self, payload: dict[str, Any]) -> bytes:
        job = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)
        src = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [src, env.get("PYTHONPATH")]))
        child = subprocess.Popen(
            [sys.executable, "-c", "from cashflow.fund_frames import _worker_main; _worker_main()"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
        self._child = child
        try:
            out, err = child.communicate(job, timeout=BUILD_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise
        finally:
            self._child = None
        if child.returncode != 0:
            raise RuntimeError(err.decode("utf-8", "replace")[-2000:] or f"exit {child.returncode}")
        return out

    def build(self, race: tuple[int, int], *, duty: float = 1.0) -> bool:
        snaps = self.store.load_scene(race[1], date_id=race[0])
        if not snaps or not resolve_seal(snaps).sealed:
            return False
        path = self.path_for(race, self.key_for(race, snaps))
        if path.is_file():
            return True
        began = time.monotonic()
        blob = self._run_worker(snaps, race, duty)
        if not blob:
            return False
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(blob)
        tmp.replace(path)
        for other, old in self._files():
            if other == race and old != path:
                old.unlink(missing_ok=True)
        self.prune(keep=path)
        log.info("fund frames %s scene %s built in %.1fs", race[0], race[1], time.monotonic() - began)
        return True

    def _stamp(self, row: dict[str, Any]) -> tuple[Any, ...]:
        combo = self.store.combos.store.path_for(row["date_id"], row["scene_num"])
        try:
            size = combo.stat().st_size
        except OSError:
            size = 0
        return (row["snapshot_count"], row["fetched_at"], size)

    def next_job(self) -> tuple[tuple[int, int], tuple[Any, ...], float] | None:
        live, live_day = self.live_meeting()
        rows = {
            (r["date_id"], r["scene_num"]): r
            for r in self.store.scene_summaries() if r.get("sealed")
        }
        now = time.monotonic()

        def pending(race):
            if race not in rows or self._failed.get(race, 0.0) > now:
                return None
            stamp = self._stamp(rows[race])
            return None if self._done.get(race) == stamp else stamp

        duty = LIVE_DUTY if live else 1.0
        with self._lock:
            wanted = list(self._wanted)
        for race in wanted:
            with self._lock:
                self._wanted.pop(race, None)
            stamp = pending(race)
            if stamp is not None:
                return race, stamp, duty
        for race in sorted(rows, key=lambda r: (-r[0], r[1])):
            # While a meeting runs, older days wait.
            if live and race[0] != live_day:
                continue
            stamp = pending(race)
            if stamp is not None:
                return race, stamp, duty
        return None

    def _views_job(self) -> tuple[tuple[int, int], tuple[Any, ...]] | None:
        if self.views is None:
            return None
        live, live_day = self.live_meeting()
        rows = {(r["date_id"], r["scene_num"]): r for r in self.store.scene_summaries() if r.get("sealed")}
        with self._lock:
            wanted = [r for r in self._wanted_views if r in rows]
            self._wanted_views.clear()
        order = wanted + [
            r for r in sorted(rows, key=lambda r: (-r[0], r[1])) if not live or r[0] == live_day
        ]
        now = time.monotonic()
        for race in order:
            if self._failed.get(("views", race), 0.0) > now:
                continue
            prev = rows.get((race[0], race[1] - 1))
            stamp = (self._stamp(rows[race]), prev and self._stamp(prev))
            if race in wanted or self.views.stale(race, stamp):
                return race, stamp
        return None

    def step(self) -> bool:
        # History views take well under a second each, so they go first.
        todo = self._views_job()
        if todo is not None:
            race, stamp = todo
            try:
                if self.views.build(race, stamp):
                    return True
            except Exception:  # noqa: BLE001
                if not self._stop.is_set():
                    log.exception("history views build failed %s", race)
            self._failed[("views", race)] = time.monotonic() + 60.0
            return True
        job = self.next_job()
        if job is None:
            return False
        race, stamp, duty = job
        try:
            self.build(race, duty=duty)
            self._done[race] = stamp
            self._failed.pop(race, None)
        except Exception:  # noqa: BLE001
            if not self._stop.is_set():
                log.exception("fund frames build failed %s", race)
            self._failed[race] = time.monotonic() + RETRY_SEC
        return True

    def _loop(self) -> None:
        self._wake.wait(self.start_delay)
        try:
            self.prune()
            if self.views is not None:
                self.views.prune()
            if self.directory.is_dir():
                for tmp in self.directory.glob("*.json.gz.tmp"):
                    tmp.unlink(missing_ok=True)
        except OSError:
            log.exception("fund frames prune failed")
        while not self._stop.is_set():
            self._wake.clear()
            try:
                if self.step():
                    continue
            except Exception:  # noqa: BLE001
                log.exception("fund frames scan failed")
            self._wake.wait(self.scan_sec)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="cashflow-fund-frames", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        child = self._child
        if child is not None:
            child.kill()
