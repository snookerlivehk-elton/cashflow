"""Bounded persistence for late-window checkpoint ranking boards.

One small JSON file per (date_id, scene_num). Separate from continuous
curve series — same post-time axis, fixed T-N + SEALED frames only.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from .checkpoint_stats import attach_stat_boards, board_has_stat_boards, drop_absent_horses
from .index_cache import cached_checkpoint_board
from .checkpoints import (
    CHECKPOINT_OFFSETS_MIN,
    DEFAULT_MIN_ABS_DELTA_I,
    DEFAULT_TOP_N,
    CheckpointBoard,
    build_checkpoint_board,
)
from .curves import DEFAULT_LATE_WINDOW_SEC
from .models import OddsSnapshot
from .scoring_version import SCORING_VERSION
from .seal import resolve_seal
from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)


class CheckpointBoardStore:
    """One JSON file per (date_id, scene_num) under a directory."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, scene_num: int, date_id: int | None) -> Path:
        did = "na" if date_id is None else str(date_id)
        return self.directory / f"{did}_scene{scene_num}.json"

    def save(self, board: CheckpointBoard) -> Path:
        path = self._path(board.scene_num, board.date_id)
        payload = json.dumps(board.to_dict(), ensure_ascii=False, indent=2) + "\n"
        tmp = path.with_name(path.name + ".tmp")
        with self._lock:
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(path)
        return path

    def _read_board(self, path: Path) -> CheckpointBoard | None:
        try:
            return CheckpointBoard.from_dict(
                json.loads(path.read_text(encoding="utf-8"))
            )
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            log.warning("failed to read checkpoints %s: %s", path, exc)
            return None

    def load(
        self, scene_num: int, *, date_id: int | None = None
    ) -> CheckpointBoard | None:
        with self._lock:
            if date_id is not None:
                path = self._path(scene_num, date_id)
                if path.exists():
                    return self._read_board(path)
                return None
            matches = sorted(self.directory.glob(f"*_scene{scene_num}.json"))
            if not matches:
                return None
            return self._read_board(matches[-1])

    def upsert_from_snapshots(
        self,
        snapshots: list[OddsSnapshot],
        *,
        late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
        top_n: int | None = DEFAULT_TOP_N,
        min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
        force: bool = False,
    ) -> CheckpointBoard | None:
        existing = self.load(snapshots[-1].scene_num, date_id=snapshots[-1].date_id) if snapshots else None
        if (
            not force
            and existing is not None
            and existing.sealed
            and existing.stat_boards_locked
            and board_has_stat_boards(existing)
        ):
            # Older versions wait for `cashflow rebuild` instead of a mass rewrite.
            if existing.scoring_version != SCORING_VERSION:
                return existing
            seal = resolve_seal(snapshots)
            if seal.sealed and seal.anchor_at == existing.post_time:
                if drop_absent_horses(existing):
                    attach_stat_boards(existing, snapshots)
                    self.save(existing)
                return existing
        build = build_checkpoint_board if force else cached_checkpoint_board
        board = build(
            snapshots,
            late_window_sec=late_window_sec,
            top_n=top_n,
            min_abs_delta_i=min_abs_delta_i,
            offsets_min=CHECKPOINT_OFFSETS_MIN,
        )
        if board is None:
            return None
        attach_stat_boards(board, snapshots)
        self.save(board)
        return board

    def index(self) -> dict[int, list[int]]:
        """Stored scenes per race day, read from file names."""
        out: dict[int, list[int]] = {}
        for path in self.directory.glob("*_scene*.json"):
            did, _, scene = path.stem.partition("_scene")
            if did.isdigit() and scene.isdigit():
                out.setdefault(int(did), []).append(int(scene))
        return {did: sorted(scenes) for did, scenes in out.items()}

    def list_scenes(self) -> list[tuple[int | None, int]]:
        out: list[tuple[int | None, int]] = []
        for path in sorted(self.directory.glob("*_scene*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                out.append((data.get("date_id"), int(data["scene_num"])))
            except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
        return out


def ensure_checkpoints_for_scene(
    snap_store: JsonlSnapshotStore,
    checkpoint_store: CheckpointBoardStore,
    scene_num: int,
    *,
    date_id: int | None = None,
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
    top_n: int | None = DEFAULT_TOP_N,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
) -> CheckpointBoard | None:
    """Rebuild checkpoint boards from snapshots; fall back to persisted JSON."""
    snaps = snap_store.load_scene(scene_num, date_id=date_id)
    if len(snaps) < 2:
        stored = checkpoint_store.load(scene_num, date_id=date_id)
        if stored is not None and stored.scoring_version == SCORING_VERSION and drop_absent_horses(stored):
            checkpoint_store.save(stored)
        return stored
    # Interval ranking is full-field; ignore a leftover min threshold from
    # callers that still pass the live-board cutoff.
    min_abs_delta_i = 0.0
    if not top_n:
        top_n = 0

    board = checkpoint_store.upsert_from_snapshots(
        snaps,
        late_window_sec=late_window_sec,
        top_n=top_n,
        min_abs_delta_i=min_abs_delta_i,
    )
    if board:
        log.debug(
            "checkpoints scene=%s frames=%s sealed=%s",
            scene_num,
            len(board.frames),
            board.sealed,
        )
    return board
