"""Fixed, clock-aligned time buckets for cumulative scoring."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from .models import OddsSnapshot, parse_fetched_at
from .parse import HKT
from .seal import SealState, resolve_seal

BASELINE_MIN_POOL = 200_000.0
PLACEHOLDER_ODDS = 999.0
BASELINE_PENDING_ZH = "彩池未達 $20 萬，暫不計分"

FAR_BUCKET_SEC = 300
MID_BUCKET_SEC = 120
LATE_BUCKET_SEC = 30
MID_FROM_MIN = 120
LATE_FROM_MIN = 30


def snapshot_time(snap: OddsSnapshot) -> datetime | None:
    try:
        ts = parse_fetched_at(snap.fetched_at)
    except (AttributeError, TypeError, ValueError):
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=HKT)


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=HKT)


def has_placeholder_odds(snap: OddsSnapshot) -> bool:
    for odds in (snap.win, snap.pla):
        for value in (odds or {}).values():
            try:
                if float(value) >= PLACEHOLDER_ODDS:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def is_baseline_candidate(snap: OddsSnapshot) -> bool:
    return (
        snap.pool_win >= BASELINE_MIN_POOL
        and snap.pool_pla >= BASELINE_MIN_POOL
        and bool(snap.win)
        and not has_placeholder_odds(snap)
    )


def recorded_post_time(snaps: list[OddsSnapshot]) -> datetime | None:
    for snap in reversed(snaps):
        raw = (snap.raw_meta or {}).get("post_time")
        if not raw:
            continue
        try:
            return _aware(parse_fetched_at(str(raw)))
        except (TypeError, ValueError):
            continue
    return None


def scene_post_time(snaps: list[OddsSnapshot]) -> datetime | None:
    """Scheduled post time: poller-recorded, else the time_bar estimate."""
    recorded = recorded_post_time(snaps)
    if recorded is not None:
        return recorded
    from .anomalies import scheduled_post_time

    estimated = scheduled_post_time(snaps)
    return None if estimated is None else _aware(estimated)


def late_start_index(
    snaps: list[OddsSnapshot], post_dt: datetime | None
) -> int | None:
    """Index of the T-30 frame, or None before T-30 is reached."""
    if not snaps or post_dt is None:
        return None
    target = _aware(post_dt) - timedelta(minutes=LATE_FROM_MIN)
    last = snapshot_time(snaps[-1])
    if last is None or last < target:
        return None
    chosen = 0
    for i, snap in enumerate(snaps):
        ts = snapshot_time(snap)
        if ts is None:
            continue
        if ts > target:
            break
        chosen = i
    return chosen


@dataclass(frozen=True)
class Baseline:
    index: int
    fallback: bool = False


def resolve_baseline(
    snaps: list[OddsSnapshot],
    *,
    post_dt: datetime | None = None,
    seal: SealState | None = None,
) -> Baseline | None:
    """First frame with both pools ≥ $200,000 and no 999 odds.

    Falls back to the T-30 frame when the threshold is not met by T-30.
    """
    if not snaps:
        return None
    if post_dt is None:
        post_dt = scene_post_time(snaps)
    if post_dt is None and seal is not None and seal.sealed and seal.anchor_index is not None:
        post_dt = snapshot_time(snaps[seal.anchor_index])
    late_i = late_start_index(snaps, post_dt)
    limit = len(snaps) if late_i is None else late_i + 1
    for i in range(limit):
        if is_baseline_candidate(snaps[i]):
            return Baseline(i)
    if late_i is not None:
        return Baseline(late_i, True)
    return None


@dataclass(frozen=True)
class SamplePoint:
    index: int
    bucket_sec: int
    bucket_end: float


@dataclass(frozen=True)
class SampleGrid:
    start: int | None
    points: tuple[SamplePoint, ...]
    post_dt: datetime | None
    sealed: bool
    end: int
    fallback: bool = False

    def intervals(self) -> list[tuple[int, SamplePoint]]:
        out: list[tuple[int, SamplePoint]] = []
        prev = self.start
        for point in self.points:
            out.append((prev, point))
            prev = point.index
        return out


def _bucket(epoch: float, post: float | None) -> tuple[int, float]:
    """Bucket length and end for a timestamp, aligned to the clock."""
    if post is None:
        size, boundary = FAR_BUCKET_SEC, None
    else:
        mid = post - MID_FROM_MIN * 60
        late = post - LATE_FROM_MIN * 60
        if epoch < mid:
            size, boundary = FAR_BUCKET_SEC, mid
        elif epoch < late:
            size, boundary = MID_BUCKET_SEC, late
        else:
            size, boundary = LATE_BUCKET_SEC, None
    end = (math.floor(epoch / size) + 1) * size
    if boundary is not None and boundary < end:
        end = boundary
    return size, float(end)


def sample_grid(
    snaps: list[OddsSnapshot],
    *,
    post_dt: datetime | None = None,
    seal: SealState | None = None,
) -> SampleGrid:
    """Last frame of each finished time bucket from the baseline to 封盤."""
    if not snaps:
        return SampleGrid(None, (), post_dt, False, -1)
    seal = resolve_seal(snaps) if seal is None else seal
    end = seal.anchor_index if seal.sealed and seal.anchor_index is not None else len(snaps) - 1
    scope = snaps[: end + 1]
    if post_dt is None:
        post_dt = scene_post_time(snaps)
    baseline = resolve_baseline(scope, post_dt=post_dt, seal=seal)
    if baseline is None:
        return SampleGrid(None, (), post_dt, seal.sealed, end)

    post = None if post_dt is None else _aware(post_dt).timestamp()
    end_ts = snapshot_time(scope[end])
    end_epoch = 0.0 if end_ts is None else end_ts.timestamp()

    points: list[SamplePoint] = []
    cur: SamplePoint | None = None
    for i in range(baseline.index, end + 1):
        ts = snapshot_time(scope[i])
        if ts is None:
            continue
        size, bucket_end = _bucket(ts.timestamp(), post)
        if cur is not None and bucket_end != cur.bucket_end:
            if cur.index != baseline.index:
                points.append(cur)
        cur = SamplePoint(i, size, bucket_end)
    if cur is not None and cur.index != baseline.index:
        if seal.sealed or end_epoch >= cur.bucket_end:
            points.append(cur)
    return SampleGrid(
        baseline.index, tuple(points), post_dt, seal.sealed, end, baseline.fallback
    )


# Rolling window of 區間資金, longest first: (minutes before post, seconds).
# Longer windows early, where pools grow slowly; shorter ones near post.
ROLLING_WINDOWS = ((MID_FROM_MIN, 1200), (LATE_FROM_MIN, 600), (5, 60))
ROLLING_FINAL_SEC = 30


def rolling_window_sec(snap: OddsSnapshot, post_dt: datetime | None) -> int:
    """Length of the rolling window that ends at ``snap``."""
    ts = snapshot_time(snap)
    if post_dt is None or ts is None:
        return ROLLING_WINDOWS[0][1]
    minutes = (_aware(post_dt) - ts).total_seconds() / 60
    for limit, seconds in ROLLING_WINDOWS:
        if minutes > limit:
            return seconds
    return ROLLING_FINAL_SEC


def rolling_start_index(
    snaps: list[OddsSnapshot], end: int, seconds: float, usable=None
) -> int:
    """Latest frame at or before ``end - seconds``, else the earliest usable one.

    The window never reaches back across a change of field. ``usable`` skips
    frames that lack the data being compared.
    """
    end_ts = snapshot_time(snaps[end])
    target = None if end_ts is None else end_ts.timestamp() - seconds
    field = set(snaps[end].win)
    start = end - 1
    for i in range(end - 1, -1, -1):
        snap = snaps[i]
        if set(snap.win) != field:
            break
        if usable is not None and not usable(snap):
            continue
        start = i
        ts = snapshot_time(snap)
        if target is None or ts is None or ts.timestamp() <= target:
            break
    return start
