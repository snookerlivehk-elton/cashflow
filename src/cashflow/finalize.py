"""Background finalizing of finished race days.

Checkpoints, official results and 模擬投注 records are otherwise written only
when someone opens a page. This pass writes them for every finished day that
still has raw snapshots, so the records outlive the retention window.
"""

from __future__ import annotations

import logging
from typing import Any

from .candle_store import CandleStore, persist_sealed_candles
from .candidates import has_candidates
from .checkpoint_stats import CHECKPOINT_LABELS, fill_candidates
from .checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from .curves import DEFAULT_LATE_WINDOW_SEC
from .form_store import default_form_dir, merge_result_form
from .hypothetical_returns import (
    ensure_meeting_results,
    missing_runners,
    race_is_stored_settled,
    race_result_ready,
    settle_and_store_checkpoint_meeting,
    settle_and_store_meeting,
)
from .result_store import ResultStore
from .return_store import ReturnStore
from .seal import resolve_seal
from .scoring_version import SCORING_VERSION, is_current_version
from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)

FINALIZE_INTERVAL_SEC = 15 * 60


def _all_settled(races: Any, scenes: list[int]) -> bool:
    races = races if isinstance(races, dict) else {}
    for scene in scenes:
        record = races.get(str(scene))
        if not race_is_stored_settled(record):
            return False
        if is_current_version(record) and "odds_win" not in record:
            return False
    return True


def day_is_finalized(
    results: ResultStore,
    returns: ReturnStore,
    checkpoint_returns: ReturnStore,
    date_id: int,
    scenes: list[int],
) -> bool:
    meeting = results.load(date_id) or {}
    official = meeting.get("races") or {}
    if meeting.get("venue_zh") and missing_runners(meeting):
        return False
    if not all(race_result_ready(official.get(str(scene))) for scene in scenes):
        return False
    if not _all_settled((returns.load(date_id) or {}).get("races"), scenes):
        return False
    nodes = (checkpoint_returns.load(date_id) or {}).get("checkpoints") or {}
    return all(
        _all_settled((nodes.get(label) or {}).get("races"), scenes)
        for label in CHECKPOINT_LABELS
    )


def persist_sealed_checkpoints(
    store: JsonlSnapshotStore,
    checkpoints: CheckpointBoardStore,
    *,
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
) -> None:
    """Write locked checkpoint files for sealed races. Does not settle 模擬投注."""
    for date_id in store.date_ids():
        for scene in store.scenes_for(date_id):
            if not store.scene_is_sealed(scene, date_id):
                continue
            board = checkpoints.load(scene, date_id=date_id)
            if (
                board is not None
                and board.sealed
                and board.stat_boards_locked
                and board.scoring_version == SCORING_VERSION
            ):
                continue
            ensure_checkpoints_for_scene(
                store,
                checkpoints,
                scene,
                date_id=date_id,
                late_window_sec=late_window_sec,
            )


def persist_sealed_display(
    store: JsonlSnapshotStore,
    checkpoints: CheckpointBoardStore,
    candles: CandleStore,
    *,
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
) -> None:
    """Write sealed checkpoint and candle files. Does not settle 模擬投注."""
    persist_sealed_checkpoints(
        store, checkpoints, late_window_sec=late_window_sec
    )
    persist_sealed_candles(store, candles)


def finalize_day(
    store: JsonlSnapshotStore,
    checkpoints: CheckpointBoardStore,
    results: ResultStore,
    returns: ReturnStore,
    checkpoint_returns: ReturnStore,
    date_id: int,
    *,
    fetch: bool = True,
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
) -> bool:
    """Write checkpoints, results and 模擬投注 for one day. True when complete."""
    def sealed_scenes() -> list[int]:
        raw = store.scenes_for(date_id)
        if raw:
            return [
                scene
                for scene in raw
                if resolve_seal(store.load_scene(scene, date_id=date_id)).sealed
            ]
        sealed = []
        for scene in checkpoints.index().get(int(date_id), []):
            board = checkpoints.load(scene, date_id=date_id)
            if board is not None and board.sealed:
                sealed.append(scene)
        return sealed

    scenes = sealed_scenes()
    if not scenes:
        return False
    every = len(store.scenes_for(date_id)) or len(scenes)
    for scene in scenes:
        board = checkpoints.load(scene, date_id=date_id)
        snaps = store.load_scene(scene, date_id=date_id)
        if (
            board is not None
            and board.stat_boards_locked
            and board.scoring_version == SCORING_VERSION
            and not has_candidates(board)
            and snaps
            and fill_candidates(board, snaps)
        ):
            checkpoints.save(board)
    form_dir = default_form_dir(store.path)
    if day_is_finalized(results, returns, checkpoint_returns, date_id, scenes):
        merge_result_form(form_dir, date_id, results.load(date_id) or {})
        return len(scenes) == every
    meeting = ensure_meeting_results(store, results, date_id, fetch=fetch, runners=True)
    merge_result_form(form_dir, date_id, meeting)
    # Stored results can confirm an older recording that stopped early.
    scenes = sealed_scenes()
    for scene in scenes:
        ensure_checkpoints_for_scene(
            store, checkpoints, scene, date_id=date_id, late_window_sec=late_window_sec
        )
    official = meeting.get("races") or {}
    if any(race_result_ready(official.get(str(scene))) for scene in scenes):
        settle_and_store_meeting(store, results, returns, date_id, fetch=False)
        for label in CHECKPOINT_LABELS:
            settle_and_store_checkpoint_meeting(
                store, results, checkpoint_returns, checkpoints, date_id, label, fetch=False
            )
    return len(scenes) == every and day_is_finalized(
        results, returns, checkpoint_returns, date_id, scenes
    )


def finalize_pending_days(
    store: JsonlSnapshotStore,
    checkpoints: CheckpointBoardStore,
    results: ResultStore,
    returns: ReturnStore,
    checkpoint_returns: ReturnStore,
    *,
    skip_date_id: int | None = None,
    done: set[int] | None = None,
    fetch: bool = True,
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
    on_error=None,
) -> list[int]:
    """Finalize every stored day except ``skip_date_id``. Returns completed days."""
    finished: list[int] = []
    done = set() if done is None else done
    date_ids = set(store.date_ids())
    date_ids.update(results.list_date_ids())
    date_ids.update(returns.list_date_ids())
    date_ids.update(checkpoint_returns.list_date_ids())
    date_ids.update(checkpoints.index())
    for date_id in reversed(sorted(date_ids)):
        if date_id == skip_date_id:
            continue
        if date_id in done:
            scenes = store.scenes_for(date_id) or checkpoints.index().get(int(date_id), [])
            if scenes and day_is_finalized(
                results, returns, checkpoint_returns, date_id, scenes
            ):
                continue
            done.discard(date_id)
        try:
            ok = finalize_day(
                store,
                checkpoints,
                results,
                returns,
                checkpoint_returns,
                date_id,
                fetch=fetch,
                late_window_sec=late_window_sec,
            )
        except Exception as exc:  # noqa: BLE001 - one bad day must not stop the rest
            log.exception("finalize failed date_id=%s", date_id)
            if on_error is not None:
                on_error(date_id, exc)
            continue
        if ok:
            done.add(date_id)
            finished.append(date_id)
    return finished
