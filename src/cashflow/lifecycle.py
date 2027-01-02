"""Race lifecycle state machine and poll cadences.

Rules from docs/complete-dev-plan.md (2026-12-16 Happy Valley night R5):

  CLOSED   ← scene_status==6 or timely.scene_result points at this scene
  SEALED   ← (status≥5 or ever at_post) and WIN and PLA pools quiet ≥90 s
  AT_POST  ← status≥5 or focus_type≥5 (this scene is focus) and not yet SEALED
  NEAR     ← status==2 or time_bar 5/4/3/2/1/0 any == 1
  LATE     ← status==1 or time_bar 15/10 == 1
  OPEN     ← status==0 and recent ΔWIN>0 (or unknown; treat as open when status==0)
  SKIP     ← otherwise

Do NOT treat type/status==5 alone as sealed — large pool updates continue after at_post.
time_bar.start==1 is NOT a start signal by itself.

Minutes-to-post poll table (preferred when helper post times are known):

  running_status=0     → probe odds; if usable WIN/PLA+pool for this date_id
                         and last race has not finished, treat meeting active
                         and use the minutes-to-post table; otherwise timely
                         (+ one odds probe) every 5–15 min
  m > 120              → 5 min
  120 >= m > 30        → 2 min
  30  >= m > 15        → 15 s
  15  >= m > 5         → 10 s
  5   >= m > 3         → 5 s
  3   >= m until 封盤  → 2 s
  SEALED / CLOSED      → 20–45 s confirm / skip

The 2 s value is a floor for one scene snapshot. Requests that make up
the same frame (timely, rank, odds) may run together.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Lifecycle, OddsSnapshot
from .seal import SEAL_MIN_QUIET_FRAMES, SEAL_QUIET_SEC

NEAR_BAR_KEYS = ("5", "4", "3", "2", "1", "0")
LATE_BAR_KEYS = ("15", "10")
TIME_BAR_MINUTE_KEYS = (0, 1, 2, 3, 4, 5, 10, 15, 30)

# Cadence ranges in seconds (min, max) — fallback when minutes_to_post unknown
CADENCE_SEC: dict[Lifecycle, tuple[float, float]] = {
    Lifecycle.OPEN: (15.0, 30.0),
    Lifecycle.LATE: (5.0, 10.0),
    Lifecycle.NEAR: (5.0, 10.0),
    Lifecycle.AT_POST: (2.0, 5.0),
    Lifecycle.SEALED: (20.0, 45.0),  # confirmation only; no attribution
    Lifecycle.CLOSED: (20.0, 45.0),
    Lifecycle.SKIP: (30.0, 60.0),
}

# Off-meeting recheck (seconds): timely + one odds probe
OFF_MEETING_CADENCE_SEC: tuple[float, float] = (300.0, 900.0)  # 5–15 min
OFF_MEETING_SLEEP_SEC = 600.0  # midpoint
# After last_running_time, keep polling briefly so the last race can seal
LAST_RACE_GRACE_SEC = 20 * 60

# Sparse schedule buckets (2 min / 5 min). Each due scene is polled on its
# own interval unless a scene is already on the denser ≤30 min cadence.
SPARSE_STAGGER_MIN_SEC = 120.0  # 2 min / 5 min

DEFAULT_STAGNANT_FRAMES = 3
DEFAULT_WIN_EPS = 1.0  # treat |ΔWIN| < eps as stagnant


@dataclass
class LifecycleInputs:
    scene_num: int
    scene_status: int | None = None
    focus_scene: int | None = None
    focus_type: int | None = None
    result_scene: int | None = None
    time_bar: dict[str, int] | None = None
    delta_win: float | None = None
    stagnant_win_frames: int = 0
    ever_at_post: bool = False
    stagnant_threshold: int = DEFAULT_STAGNANT_FRAMES
    win_eps: float = DEFAULT_WIN_EPS
    quiet_sec: float = 0.0
    quiet_frames: int | None = None


def _bar_on(time_bar: dict[str, int] | None, keys: tuple[str, ...]) -> bool:
    if not time_bar:
        return False
    for key in keys:
        if int(time_bar.get(key, 0) or 0) == 1:
            return True
    return False


def classify_lifecycle(inp: LifecycleInputs) -> Lifecycle:
    """Classify one scene into OPEN…CLOSED using status, focus, bars, ΔWIN."""
    status = inp.scene_status
    if status is None and inp.focus_scene == inp.scene_num and inp.focus_type is not None:
        status = inp.focus_type

    if status == 6 or inp.result_scene == inp.scene_num:
        return Lifecycle.CLOSED

    at_post_signal = False
    if status is not None and status >= 5:
        at_post_signal = True
    if (
        inp.focus_scene == inp.scene_num
        and inp.focus_type is not None
        and inp.focus_type >= 5
    ):
        at_post_signal = True

    ever = inp.ever_at_post or at_post_signal
    enough_frames = inp.quiet_frames is None or inp.quiet_frames >= SEAL_MIN_QUIET_FRAMES
    if ever and inp.quiet_sec >= SEAL_QUIET_SEC and enough_frames:
        return Lifecycle.SEALED

    if at_post_signal or (ever and status is not None and status >= 5):
        return Lifecycle.AT_POST

    if status == 2 or _bar_on(inp.time_bar, NEAR_BAR_KEYS):
        return Lifecycle.NEAR

    if status == 1 or _bar_on(inp.time_bar, LATE_BAR_KEYS):
        return Lifecycle.LATE

    if status == 0:
        return Lifecycle.OPEN

    return Lifecycle.SKIP


def next_stagnant_frames(
    prev_pool_win: float | None,
    pool_win: float,
    prev_stagnant: int = 0,
    *,
    win_eps: float = DEFAULT_WIN_EPS,
) -> int:
    if prev_pool_win is None:
        return 0
    if abs(float(pool_win) - float(prev_pool_win)) < win_eps:
        return prev_stagnant + 1
    return 0


def cadence_seconds(lifecycle: Lifecycle | str) -> float:
    """Preferred sleep between polls for this lifecycle bucket (fallback)."""
    if isinstance(lifecycle, str):
        lifecycle = Lifecycle(lifecycle)
    lo, hi = CADENCE_SEC[lifecycle]
    # Prefer faster end for near/at_post; mid for open
    if lifecycle in (Lifecycle.NEAR, Lifecycle.AT_POST, Lifecycle.LATE):
        return lo
    return (lo + hi) / 2.0


def estimate_minutes_from_time_bar(time_bar: dict[str, int] | None) -> float | None:
    """Upper-bound minutes-to-post from rank time_bar flags; None if all off (>30)."""
    if not time_bar:
        return None
    active: list[int] = []
    for key in TIME_BAR_MINUTE_KEYS:
        if int(time_bar.get(str(key), 0) or 0) == 1:
            active.append(key)
    if not active:
        return None
    return float(min(active))


# From T-1 until 封盤, including a delayed start. J18 refreshes every 3 s.
FINAL_CADENCE_FROM_MIN = 1.0
FINAL_CADENCE_SEC = 3.05


def cadence_for_minutes_to_post(
    minutes: float | None,
    *,
    lifecycle: Lifecycle | str | None = None,
    time_bar: dict[str, int] | None = None,
) -> float:
    """Poll interval (seconds) from minutes-to-post table; lifecycle/time_bar fallback."""
    life: Lifecycle | None = None
    if lifecycle is not None:
        if isinstance(lifecycle, str):
            try:
                life = Lifecycle(lifecycle)
            except ValueError:
                life = None
        else:
            life = lifecycle

    if life in (Lifecycle.SEALED, Lifecycle.CLOSED):
        return cadence_seconds(life)

    m = minutes
    if m is None:
        m = estimate_minutes_from_time_bar(time_bar)

    if m is None:
        return cadence_seconds(life or Lifecycle.OPEN)

    if m > 120:
        return 300.0  # 5 min
    if m > 30:
        return 120.0  # 2 min
    if m > 15:
        return 15.0
    if m > 5:
        return 10.0
    if m > 3:
        return 5.0
    if m > FINAL_CADENCE_FROM_MIN:
        return 2.0
    return FINAL_CADENCE_SEC  # 1 >= m until 封盤 (incl. past post)


# UI auto-refresh defaults (lifecycle fallback when minutes unknown)
UI_REFRESH_SEC: dict[Lifecycle, float] = {
    Lifecycle.OPEN: 20.0,
    Lifecycle.LATE: 8.0,
    Lifecycle.NEAR: 8.0,
    Lifecycle.AT_POST: 2.0,
    Lifecycle.SEALED: 0.0,  # stop / do not hammer
    Lifecycle.CLOSED: 0.0,
    Lifecycle.SKIP: 30.0,
}


def ui_refresh_seconds(
    lifecycle: Lifecycle | str | None,
    *,
    minutes_to_post: float | None = None,
    time_bar: dict[str, int] | None = None,
    meeting_active: bool = True,
) -> float:
    """Suggested browser refresh interval; 0 = pause (off-day / sealed / closed)."""
    if not meeting_active:
        return 0.0

    life: Lifecycle | None = None
    if lifecycle is None:
        life = None
    elif isinstance(lifecycle, str):
        try:
            life = Lifecycle(lifecycle)
        except ValueError:
            life = Lifecycle.SKIP
    else:
        life = lifecycle

    if life in (Lifecycle.SEALED, Lifecycle.CLOSED):
        return 0.0

    m = minutes_to_post
    if m is None:
        m = estimate_minutes_from_time_bar(time_bar)

    if m is not None:
        # Same table as poller (UI uses the interval directly)
        cadence = cadence_for_minutes_to_post(m, lifecycle=life)
        # The board follows the poller, down to its 2s floor.
        return max(2.0, cadence) if cadence > 0 else cadence

    if life is None:
        return UI_REFRESH_SEC[Lifecycle.OPEN]
    return UI_REFRESH_SEC[life]


def should_attribute(lifecycle: Lifecycle | str) -> bool:
    if isinstance(lifecycle, str):
        lifecycle = Lifecycle(lifecycle)
    return lifecycle in {
        Lifecycle.OPEN,
        Lifecycle.LATE,
        Lifecycle.NEAR,
        Lifecycle.AT_POST,
    }


def should_poll_odds(lifecycle: Lifecycle | str) -> bool:
    """Whether to fetch calculate/v1/odds for this scene."""
    if isinstance(lifecycle, str):
        lifecycle = Lifecycle(lifecycle)
    return lifecycle not in {Lifecycle.CLOSED, Lifecycle.SKIP}


def annotate_snapshot_lifecycle(
    snap: OddsSnapshot,
    *,
    focus_scene: int | None = None,
    focus_type: int | None = None,
    result_scene: int | None = None,
    ever_at_post: bool = False,
    stagnant_threshold: int = DEFAULT_STAGNANT_FRAMES,
    quiet_sec: float | None = None,
    quiet_frames: int | None = None,
) -> OddsSnapshot:
    if quiet_sec is None:
        try:
            quiet_sec = float((snap.raw_meta or {}).get("quiet_sec") or 0.0)
        except (TypeError, ValueError):
            quiet_sec = 0.0
    life = classify_lifecycle(
        LifecycleInputs(
            scene_num=snap.scene_num,
            scene_status=snap.scene_status,
            focus_scene=focus_scene,
            focus_type=focus_type,
            result_scene=result_scene,
            time_bar=snap.time_bar,
            stagnant_win_frames=snap.stagnant_win_frames,
            ever_at_post=ever_at_post or snap.lifecycle
            in (Lifecycle.AT_POST.value, Lifecycle.SEALED.value),
            stagnant_threshold=stagnant_threshold,
            quiet_sec=quiet_sec,
            quiet_frames=quiet_frames,
        )
    )
    return OddsSnapshot(
        fetched_at=snap.fetched_at,
        date_id=snap.date_id,
        scene_num=snap.scene_num,
        win=snap.win,
        pla=snap.pla,
        pool=snap.pool,
        scene_status=snap.scene_status,
        focus_type=focus_type if focus_scene == snap.scene_num else snap.focus_type,
        time_bar=snap.time_bar,
        lifecycle=life.value,
        stagnant_win_frames=snap.stagnant_win_frames,
        raw_meta=snap.raw_meta,
    )
