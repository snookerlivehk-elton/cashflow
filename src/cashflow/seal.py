"""Single 封盤 rule shared by every scoring and display path.

A race is sealed once both the WIN and PLA pools have stayed unchanged for
``SEAL_QUIET_SEC`` after the race started. The anchor is the last meaningful
pool change; ``sealed_view`` folds later negligible adjustments into it. Stored ``SEALED`` labels are not trusted as confirmation.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from .models import OddsSnapshot, parse_fetched_at

SEAL_QUIET_SEC = 90.0
SEAL_MIN_QUIET_FRAMES = 2
POOL_CHANGE_EPS = 1.0
# Trailing adjustments below this share of the final WIN+PLA pool keep the anchor.
LATE_ADJUST_SHARE = 0.005

_POST_LABELS = frozenset({"AT_POST", "SEALED", "CLOSED"})
RECORDING_ENDED = "recording_ended"


@dataclass(frozen=True)
class SealState:
    sealed: bool = False
    anchor_index: int | None = None
    confirmed_at: str | None = None
    anchor_at: str | None = None
    quiet_sec: float = 0.0
    last_change_index: int | None = None


def pool_changed(prev: OddsSnapshot, cur: OddsSnapshot) -> bool:
    return (
        abs(cur.pool_win - prev.pool_win) >= POOL_CHANGE_EPS
        or abs(cur.pool_pla - prev.pool_pla) >= POOL_CHANGE_EPS
    )


def is_post_signal(snap: OddsSnapshot) -> bool:
    status = snap.scene_status
    return (isinstance(status, int) and status >= 5) or snap.lifecycle in _POST_LABELS


def is_closed(snap: OddsSnapshot) -> bool:
    return snap.lifecycle == "CLOSED"


def is_legacy_tail(snap: OddsSnapshot) -> bool:
    """A SEALED frame from the poller that stopped recording without a CLOSED frame."""
    return snap.lifecycle == "SEALED" and "quiet_sec" not in (snap.raw_meta or {})


def mark_recording_ended(snaps: list[OddsSnapshot]) -> list[OddsSnapshot]:
    """Flag in memory that an old recording has finished."""
    last = snaps[-1]
    marked = replace(last, raw_meta={**(last.raw_meta or {}), RECORDING_ENDED: True})
    return [*snaps[:-1], marked]


def _ts(snap: OddsSnapshot) -> datetime | None:
    try:
        return parse_fetched_at(snap.fetched_at)
    except (AttributeError, TypeError, ValueError):
        return None


def _gap(a: datetime | None, b: datetime | None) -> float:
    if a is None or b is None:
        return 0.0
    try:
        return (b - a).total_seconds()
    except TypeError:
        return 0.0


def last_pool_change_index(snaps: list[OddsSnapshot]) -> int | None:
    """Index of the latest frame whose WIN or PLA pool moved."""
    if not snaps:
        return None
    for i in range(len(snaps) - 1, 0, -1):
        if pool_changed(snaps[i - 1], snaps[i]):
            return i
    return 0


def _change_size(prev: OddsSnapshot, cur: OddsSnapshot) -> float:
    return abs(cur.pool_win - prev.pool_win) + abs(cur.pool_pla - prev.pool_pla)


def _anchor_index(snaps: list[OddsSnapshot], post_i: int, change_i: int) -> int:
    """Last pool change, skipping trailing adjustments under 0.5% of the pools."""
    final = snaps[change_i]
    limit = LATE_ADJUST_SHARE * (final.pool_win + final.pool_pla)
    trailing = 0.0
    for i in range(change_i, post_i, -1):
        if not pool_changed(snaps[i - 1], snaps[i]):
            continue
        trailing += _change_size(snaps[i - 1], snaps[i])
        if trailing >= limit:
            return i
    return change_i


def resolve_seal(snapshots: list[OddsSnapshot]) -> SealState:
    """Resolve whether a scene is sealed and where its 封盤 anchor sits.

    Indexes refer to the list as given.
    """
    if not snapshots:
        return SealState()
    order = list(range(len(snapshots)))
    if any(
        snapshots[i].fetched_at < snapshots[i - 1].fetched_at
        for i in range(1, len(snapshots))
    ):
        order.sort(key=lambda i: snapshots[i].fetched_at)
    snaps = [snapshots[i] for i in order]

    post_i = next((i for i, s in enumerate(snaps) if is_post_signal(s)), None)
    if post_i is None:
        return SealState()

    change_i = post_i
    for i in range(len(snaps) - 1, post_i, -1):
        if pool_changed(snaps[i - 1], snaps[i]):
            change_i = i
            break

    start = _ts(snaps[change_i])
    quiet = _gap(start, _ts(snaps[-1]))
    after = len(snaps) - 1 - change_i

    closed_i = next((i for i in range(post_i, len(snaps)) if is_closed(snaps[i])), None)
    if closed_i is None and (snaps[-1].raw_meta or {}).get(RECORDING_ENDED):
        closed_i = len(snaps) - 1
    confirmed: str | None = None
    if closed_i is not None:
        confirmed = snaps[max(closed_i, change_i)].fetched_at
    elif quiet >= SEAL_QUIET_SEC and after >= SEAL_MIN_QUIET_FRAMES:
        confirmed = snaps[-1].fetched_at
        for i in range(change_i + SEAL_MIN_QUIET_FRAMES, len(snaps)):
            if _gap(start, _ts(snaps[i])) >= SEAL_QUIET_SEC:
                confirmed = snaps[i].fetched_at
                break
    if confirmed is None:
        return SealState(False, None, None, None, quiet, order[change_i])

    anchor_i = _anchor_index(snaps, post_i, change_i)
    return SealState(
        True, order[anchor_i], confirmed, snaps[anchor_i].fetched_at, quiet, order[change_i]
    )


def sealed_view(snapshots: list[OddsSnapshot]) -> tuple[list[OddsSnapshot], SealState]:
    """Sorted frames whose 封盤 anchor carries the final pools and odds."""
    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    state = resolve_seal(snaps)
    anchor, last = state.anchor_index, state.last_change_index
    if state.sealed and anchor is not None and last is not None and last != anchor:
        final = snaps[last]
        for i in range(anchor, last):
            snaps[i] = replace(
                snaps[i],
                win=final.win,
                pla=final.pla,
                pool=final.pool,
                combo=final.combo if final.combo is not None else snaps[i].combo,
            )
    return snaps, state


def seal_index(snapshots: list[OddsSnapshot]) -> int | None:
    return resolve_seal(snapshots).anchor_index


def through_seal(snapshots: list[OddsSnapshot]) -> list[OddsSnapshot]:
    """Frames up to and including the 封盤 anchor."""
    snaps, state = sealed_view(snapshots)
    if state.anchor_index is None:
        return list(snapshots)
    return snaps[: state.anchor_index + 1]


def effective_lifecycle(snapshots: list[OddsSnapshot], state: SealState | None = None) -> str:
    """Latest lifecycle, with 封盤 decided by ``resolve_seal``."""
    if not snapshots:
        return "SKIP"
    state = resolve_seal(snapshots) if state is None else state
    last = max(snapshots, key=lambda s: s.fetched_at)
    life = last.lifecycle
    if life == "CLOSED":
        return life
    if state.sealed:
        return "SEALED"
    if life == "SEALED":
        return "AT_POST"
    return life


def attribution_lifecycle(life: str | None) -> str | None:
    """Lifecycle used for inflow on or before the 封盤 anchor."""
    if life in {"SEALED", "CLOSED"}:
        return "AT_POST"
    return life
