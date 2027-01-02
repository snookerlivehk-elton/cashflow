"""Lifecycle-aware poller: timely → schedule → rank → odds → snapshot store."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any, Callable

from .combo_store import ComboStore, combo_record, default_combo_dir
from .client import J18Client, RateLimited
from .lifecycle import (
    FINAL_CADENCE_SEC,
    DEFAULT_STAGNANT_FRAMES,
    LAST_RACE_GRACE_SEC,
    OFF_MEETING_SLEEP_SEC,
    SPARSE_STAGGER_MIN_SEC,
    annotate_snapshot_lifecycle,
    cadence_for_minutes_to_post,
    cadence_seconds,
    classify_lifecycle,
    estimate_minutes_from_time_bar,
    next_stagnant_frames,
    should_attribute,
    should_poll_odds,
    LifecycleInputs,
)
from .models import Lifecycle, OddsSnapshot, parse_fetched_at
from .seal import POOL_CHANGE_EPS, is_closed, is_post_signal, last_pool_change_index, resolve_seal
from .ops import OpsEventLog
from .parse import (
    HKT,
    parse_helper_schedule,
    odds_are_usable,
    parse_odds_response,
    parse_rank_lifecycle,
    parse_timely,
    _now_iso,
)
from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)

# Waits before each retry, by polling interval. The retry time of one round
# (rank and odds together) never exceeds that interval.
RETRY_WAITS_FAST = (0.5,)            # interval <= 5 s
RETRY_WAITS_MID = (1.0, 2.0)         # 5 s < interval <= 15 s
RETRY_WAITS_SLOW = (1.0, 3.0, 6.0)   # interval > 15 s
MAX_RETRY_WAIT_SEC = 2.0
LIVE_TIMEOUT_SEC = 3.0
SPARSE_TIMEOUT_SEC = 8.0
MIN_ATTEMPT_SEC = 0.5
RATE_LIMIT_DEFAULT_SEC = 10.0
RATE_LIMIT_MAX_SEC = 300.0
HELPER_RETRY_SEC = 60.0
# How long a background cycle waits for its scenes before moving on.
CYCLE_WAIT_SEC = 1.0


def _scene_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def retry_waits(interval: float) -> tuple[float, ...]:
    if interval <= 5:
        return RETRY_WAITS_FAST
    return RETRY_WAITS_MID if interval <= 15 else RETRY_WAITS_SLOW


def fetch_timeout(interval: float) -> float:
    return LIVE_TIMEOUT_SEC if interval < SPARSE_STAGGER_MIN_SEC else SPARSE_TIMEOUT_SEC


@dataclass
class _Budget:
    interval: float
    left: float


@dataclass
class SceneRuntime:
    scene_num: int
    ever_at_post: bool = False
    stagnant_win_frames: int = 0
    last_pool_win: float | None = None
    last_poll_at: float = 0.0
    lifecycle: str = Lifecycle.SKIP.value
    time_bar: dict[str, int] = field(default_factory=dict)
    polled: bool = False
    last_pool_pla: float | None = None
    last_change_at: datetime | None = None
    quiet_frames: int = 0
    restored: bool = False
    closed_written: bool = False


@dataclass
class PollerConfig:
    scenes: list[int] = field(default_factory=lambda: list(range(1, 12)))
    store_path: str = "data/snapshots.jsonl"
    max_polls: int | None = None
    global_min_interval: float = FINAL_CADENCE_SEC
    stagnant_threshold: int = DEFAULT_STAGNANT_FRAMES
    dry_run: bool = False
    off_meeting_sleep_sec: float = OFF_MEETING_SLEEP_SEC
    curve_dir: str | None = None
    retention_race_days: int = 15
    # Background loop: a slow scene keeps running and later cycles skip it.
    detach_slow_scenes: bool = False


class Poller:
    def __init__(
        self,
        client: J18Client,
        store: JsonlSnapshotStore,
        config: PollerConfig | None = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] | None = None,
        ops: OpsEventLog | None = None,
    ) -> None:
        self.client = client
        self.store = store
        self.combos = ComboStore(default_combo_dir(store.path))
        self.config = config or PollerConfig()
        self.sleep_fn = sleep_fn
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(tz=HKT))
        self.ops = ops or OpsEventLog()
        self.runtime: dict[int, SceneRuntime] = {}
        self._init_runtime(stagger=False)
        self._last_global_poll = 0.0
        self.polls_done = 0
        self.date_id: int | None = None
        self.focus_scene: int | None = None
        self.running_status: int | None = None
        self.meeting_active: bool = True
        self._was_off_meeting: bool = False
        self.schedule: dict[int, datetime] = {}
        self.last_running_time: int | None = None
        self._bootstrapped_date_id: int | None = None
        self.scene_count: int | None = None
        self.race_date: str | None = None
        self.first_running_time: int | None = None
        self._rank_scenes: set[int] = set()
        self._rank_posts: dict[int, datetime] = {}
        self._state_lock = threading.RLock()
        self._cycle_failed = False
        self._inflight: dict[int, Future] = {}
        self._pool: ThreadPoolExecutor | None = None
        self._cooldown_until = 0.0
        self._helper_retry_at = 0.0
        self._local = threading.local()

    def _init_runtime(self, *, stagger: bool) -> None:
        now = self.clock()
        scenes = list(self.config.scenes)
        n = max(len(scenes), 1)
        self.runtime = {}
        for i, scene_num in enumerate(scenes):
            last_poll = 0.0
            if stagger:
                # Spread first sparse polls across the sparse-stagger window
                fraction = i / n
                last_poll = now - (1.0 - fraction) * SPARSE_STAGGER_MIN_SEC
            self.runtime[scene_num] = SceneRuntime(
                scene_num=scene_num,
                last_poll_at=last_poll,
            )

    def _reset_for_date(self, date_id: int | None) -> None:
        """Reset ever_at_post / stagnant / schedule when meeting date_id changes."""
        if date_id is None or date_id == self.date_id:
            return
        if self.date_id is not None:
            self._close_unsealed_scenes()
        log.info("date_id changed %s → %s; resetting scene runtime", self.date_id, date_id)
        self.date_id = date_id
        self.schedule = {}
        self.scene_count = None
        self.race_date = None
        self.first_running_time = None
        self._rank_scenes = set()
        self._rank_posts = {}
        self._init_runtime(stagger=True)
        self._apply_retention()

    def _apply_retention(self) -> None:
        """Drop race days older than retention window (keep raw within window)."""
        try:
            from .retention import apply_retention

            report = apply_retention(
                self.store,
                curve_dir=self.config.curve_dir,
                keep_race_days=self.config.retention_race_days,
            )
            for did, error in report.archive_errors.items():
                self.ops.record("archive_fail", error, date_id=did)
            if report.dropped_date_ids:
                log.info("retention applied: %s", report.to_dict())
                self.ops.record(
                    "retention",
                    f"pruned date_ids={report.dropped_date_ids}",
                    dropped=report.dropped_date_ids,
                    kept=report.kept_date_ids,
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("retention prune failed: %s", exc)
            self.ops.record("retention_fail", str(exc))

    def _ensure_schedule(self) -> None:
        if self.schedule or self.clock() < self._helper_retry_at:
            return
        try:
            helper = self.client.fetch_helper(all_races=True)
            self.schedule = parse_helper_schedule(helper)
            log.info("loaded helper schedule for %s scenes", len(self.schedule))
            self._save_form(helper)
        except Exception as exc:  # noqa: BLE001
            log.warning("helper schedule fetch failed: %s", exc)
            self.ops.record("helper_fail", str(exc))
            self.schedule = {}
            self._helper_retry_at = self.clock() + HELPER_RETRY_SEC

    def _save_rank_runners(self, scene_num: int, rank_raw: dict[str, Any]) -> None:
        if self.date_id is None or self.config.dry_run:
            return
        try:
            from .horse_cards import default_runner_dir, save_rank_runners

            save_rank_runners(default_runner_dir(self.store.path), self.date_id, scene_num, rank_raw)
        except Exception as exc:  # noqa: BLE001 - identity cards must not stop polling
            log.warning("runner card save failed scene=%s: %s", scene_num, exc)

    def _save_form(self, helper: dict[str, Any]) -> None:
        if self.date_id is None or self.config.dry_run:
            return
        try:
            from .form_store import default_form_dir, save_helper_form

            save_helper_form(default_form_dir(self.store.path), self.date_id, helper, self.race_date)
        except Exception as exc:  # noqa: BLE001 - reference data must not stop polling
            log.warning("form save failed: %s", exc)

    def _remember_meeting(self, timely: dict[str, Any]) -> None:
        """Keep the meeting's race count, date and first/last post times."""
        try:
            count = int(timely.get("scene_count"))
        except (TypeError, ValueError):
            count = 0
        if count > 0:
            self.scene_count = count
        raw_date = timely.get("date_val")
        if raw_date:
            try:
                self.race_date = date.fromisoformat(
                    str(raw_date).strip().replace("/", "-")[:10]
                ).isoformat()
            except ValueError:
                pass
        first = timely.get("first_running_time")
        if isinstance(first, int) and first > 0:
            self.first_running_time = first

    def meeting_scenes(self) -> set[int] | None:
        """Scenes that exist for this meeting, or None while unknown."""
        if self.scene_count:
            return set(range(1, self.scene_count + 1))
        known = set(self.schedule) | self._rank_scenes
        return known or None

    def _meeting_runtime(self) -> list[tuple[int, SceneRuntime]]:
        scenes = self.meeting_scenes()
        return [
            (n, rt)
            for n, rt in self.runtime.items()
            if scenes is None or n in scenes
        ]

    def _post_time(self, scene_num: int) -> datetime | None:
        post = self.schedule.get(scene_num)
        if post is None:
            post = self._rank_posts.get(scene_num)
        if post is not None:
            return post
        first = self.first_running_time
        last = self.last_running_time
        if scene_num == 1 and first:
            return datetime.fromtimestamp(first, tz=HKT)
        if self.scene_count and scene_num == self.scene_count and isinstance(last, int) and last > 0:
            return datetime.fromtimestamp(last, tz=HKT)
        return None

    def minutes_to_post(self, scene_num: int, *, now: datetime | None = None) -> float | None:
        post = self._post_time(scene_num)
        if post is None:
            return None
        wall = now or self.wall_clock()
        if wall.tzinfo is None:
            wall = wall.replace(tzinfo=HKT)
        return (post - wall).total_seconds() / 60.0

    def _cadence_minutes(self, scene_num: int) -> float | None:
        """Minutes to post for cadence, falling back to the first race's post."""
        mins = self.minutes_to_post(scene_num)
        if mins is not None or not self.first_running_time:
            return mins
        first = datetime.fromtimestamp(self.first_running_time, tz=HKT)
        lower = (first - self._wall_now()).total_seconds() / 60.0
        # Later races post after the first one, so this bound never slows them.
        return lower if lower > 30 else None

    def _remember_rank(self, scene_num: int, rank: dict[str, Any]) -> None:
        rank_date = rank.get("date_id")
        if rank_date is not None and self.date_id is not None:
            try:
                if int(rank_date) != self.date_id:
                    return
            except (TypeError, ValueError):
                return
        scenes = rank.get("meeting_scenes") or []
        stamp = rank.get("post_time")
        post = None
        if stamp and stamp > 0 and scene_num not in self.schedule:
            try:
                post = datetime.fromtimestamp(stamp, tz=HKT)
            except (OverflowError, OSError, ValueError):
                post = None
            if post is not None:
                if self.race_date and post.date().isoformat() != self.race_date:
                    post = None
                else:
                    first, last = self.first_running_time, self.last_running_time
                    if first and stamp < first - 3600:
                        post = None
                    elif isinstance(last, int) and last > 0 and stamp > last + 3600:
                        post = None
        with self._state_lock:
            if scene_num in scenes:
                self._rank_scenes = set(scenes)
            if post is not None:
                self._rank_posts[scene_num] = post

    def meeting_race_date(self) -> str | None:
        """This meeting's race date from timely or its post times."""
        if self.race_date:
            return self.race_date
        posts = list(self.schedule.values()) or list(self._rank_posts.values())
        if posts:
            return min(posts).astimezone(HKT).date().isoformat()
        for stamp in (self.first_running_time, self.last_running_time):
            if isinstance(stamp, int) and stamp > 0:
                return datetime.fromtimestamp(stamp, tz=HKT).date().isoformat()
        return None

    def _snapshot_meeting_meta(self, snap: OddsSnapshot) -> dict[str, str]:
        if snap.date_id is None or snap.date_id != self.date_id:
            return {}
        meta: dict[str, str] = {}
        race_date = self.meeting_race_date()
        if race_date:
            meta["race_date"] = race_date
        post = self._post_time(snap.scene_num)
        if post is not None:
            meta["post_time"] = post.isoformat()
        return meta

    def _scene_idle(self, scene_num: int, rt: SceneRuntime, life: Lifecycle) -> bool:
        """A SKIP scene with no post time, or one already seen as SKIP."""
        if life != Lifecycle.SKIP:
            return False
        return rt.polled or self._cadence_minutes(scene_num) is None

    def _cooldown_left(self) -> float:
        return max(0.0, self._cooldown_until - self.clock())

    @staticmethod
    def _retry_budget(interval: float) -> float:
        # The fastest cadence keeps the retry budget of the earlier 2 s one.
        return 2.0 if interval == FINAL_CADENCE_SEC else interval

    def _scene_budget(self, scene_num: int, interval: float) -> float:
        """From T-3 on, retries keep the budget of the earlier 2 s cadence."""
        mins = self._cadence_minutes(scene_num)
        if mins is None:
            rt = self.runtime.get(scene_num)
            mins = estimate_minutes_from_time_bar(rt.time_bar if rt is not None else None)
        if mins is not None and mins <= 3 and interval <= 5:
            return 2.0
        return self._retry_budget(interval)

    def _begin_round(self, interval: float) -> None:
        self._local.budget = _Budget(interval, interval)

    def _fetch(self, call: Callable[[], Any]) -> Any:
        """Run one request with the retries its interval allows. 429 pauses all scenes."""
        if self._cooldown_left() > 0:
            raise RateLimited("paused after HTTP 429", self._cooldown_left())
        budget = getattr(self._local, "budget", None) or _Budget(2.0, 2.0)
        waits = retry_waits(budget.interval)
        limit = fetch_timeout(budget.interval)
        set_timeout = getattr(self.client, "set_timeout", lambda _s: None)
        attempt = 0
        try:
            while True:
                set_timeout(limit if not attempt else min(limit, budget.left))
                began = self.clock()
                try:
                    return call()
                except Exception as exc:  # noqa: BLE001
                    if attempt:
                        budget.left -= max(0.0, self.clock() - began)
                    delay = waits[attempt] if attempt < len(waits) else None
                    if isinstance(exc, RateLimited):
                        pause = RATE_LIMIT_DEFAULT_SEC if exc.retry_after is None else exc.retry_after
                        pause = min(pause, RATE_LIMIT_MAX_SEC)
                        with self._state_lock:
                            self._cooldown_until = max(self._cooldown_until, self.clock() + pause)
                        if delay is not None:
                            delay = max(delay, pause)
                            if not attempt and delay > MAX_RETRY_WAIT_SEC:
                                delay = None
                    if delay is None or delay + MIN_ATTEMPT_SEC > budget.left:
                        raise
                    log.info("fetch failed, retry %s in %ss: %s", attempt + 1, delay, exc)
                    self.sleep_fn(delay)
                    budget.left -= delay
                    attempt += 1
        finally:
            set_timeout(None)

    def _give_up(self, scene_num: int) -> None:
        """Drop this round; the scene waits for its next scheduled poll."""
        self.runtime[scene_num].last_poll_at = self.clock()
        self._cycle_failed = True

    def next_sleep_seconds(self) -> float:
        """How long the outer loop should wait before the next poll_once."""
        return max(self._scheduled_sleep(), self._cooldown_left())

    def _scheduled_sleep(self) -> float:
        if not self.meeting_active:
            return float(self.config.off_meeting_sleep_sec)

        hottest = float("inf")
        idle = False
        for scene_num, rt in self._meeting_runtime():
            try:
                life = Lifecycle(rt.lifecycle)
            except ValueError:
                life = Lifecycle.OPEN
            if life == Lifecycle.CLOSED:
                continue
            if self._scene_idle(scene_num, rt, life):
                idle = True
                continue
            cad = self._scene_cadence(scene_num, life)
            hottest = min(hottest, cad)
        if hottest == float("inf"):
            if idle:
                return SPARSE_STAGGER_MIN_SEC
            return cadence_seconds(Lifecycle.OPEN)
        # Cap outer sleep so we still notice meeting / focus changes.
        # Never schedule the loop faster than the per-scene snapshot floor.
        sleep_for = min(hottest, float(self.config.off_meeting_sleep_sec))
        floor = self._snapshot_floor_sec()
        if floor > 0:
            sleep_for = max(sleep_for, floor)
        return sleep_for

    def _snapshot_floor_sec(self) -> float:
        """Minimum seconds between snapshots of the same scene."""
        return max(0.0, float(self.config.global_min_interval))

    def _scene_snapshot_ready(self, scene_num: int, *, now: float | None = None) -> bool:
        """True when this scene may take another snapshot.

        timely / rank / odds for one frame are not spaced by this floor.
        """
        floor = self._snapshot_floor_sec()
        stamp = self.clock() if now is None else now
        if scene_num in self._inflight:
            return False
        if floor <= 0:
            return True
        rt = self.runtime[scene_num]
        if rt.last_poll_at <= 0:
            return True
        return (stamp - rt.last_poll_at) >= floor - 1e-6

    def _throttle(self) -> None:
        """No per-request delay. The floor is enforced per scene snapshot."""
        return

    def _scene_cadence(
        self,
        scene_num: int,
        life: Lifecycle,
        *,
        time_bar: dict[str, int] | None = None,
    ) -> float:
        mins = self._cadence_minutes(scene_num)
        if time_bar is None and mins is None:
            rt = self.runtime.get(scene_num)
            time_bar = rt.time_bar if rt is not None else None
        if mins is None and estimate_minutes_from_time_bar(time_bar) is None:
            if life == Lifecycle.SKIP:
                return SPARSE_STAGGER_MIN_SEC
            if life == Lifecycle.OPEN and time_bar:
                # time_bar has no T-30 flag yet: stay on the sparse schedule.
                return SPARSE_STAGGER_MIN_SEC
        cad = cadence_for_minutes_to_post(mins, lifecycle=life, time_bar=time_bar)
        floor = self._snapshot_floor_sec()
        if floor > 0 and life not in (Lifecycle.SEALED, Lifecycle.CLOSED):
            return max(cad, floor)
        return cad

    def _dense_cadence_active(self) -> bool:
        """True when any open scene is on the ≤30 min (sub-2-min) cadence."""
        for scene_num, rt in self._meeting_runtime():
            try:
                life = Lifecycle(rt.lifecycle)
            except ValueError:
                life = Lifecycle.OPEN
            if life == Lifecycle.CLOSED or self._scene_idle(scene_num, rt, life):
                continue
            if self._scene_cadence(scene_num, life) < SPARSE_STAGGER_MIN_SEC:
                return True
        return False

    def poll_once(self) -> list[OddsSnapshot]:
        self._throttle()
        self._cycle_failed = False
        self._reap_inflight()
        self._begin_round(self._retry_budget(self._scheduled_sleep()))
        try:
            timely = self._fetch(lambda: parse_timely(self.client.fetch_timely()))
        except Exception as exc:  # noqa: BLE001 — retry soon; do not invent snapshots
            log.warning("timely fetch failed: %s", exc)
            self.ops.record("timely_fail", str(exc), date_id=self.date_id)
            self.ops.mark_poll(ok=False)
            return []
        self._last_global_poll = self.clock()

        running = timely.get("running_status")
        try:
            self.running_status = int(running) if running is not None else None
        except (TypeError, ValueError):
            self.running_status = None

        date_id = timely.get("date_id")
        try:
            date_id_i = int(date_id) if date_id is not None else None
        except (TypeError, ValueError):
            date_id_i = None
        self._reset_for_date(date_id_i)
        self.last_running_time = timely.get("last_running_time")
        self._remember_meeting(timely)

        focus = timely.get("focus_scene")
        self.focus_scene = focus if isinstance(focus, int) else None
        focus_type = timely.get("focus_type")
        result_scene = _scene_int(timely.get("result_scene"))
        written: list[OddsSnapshot] = []

        active, reason = self._resolve_meeting_active(timely, date_id_i)
        if not active and date_id_i is not None and reason == "no usable odds":
            if self._has_unsealed_scene():
                active, reason = True, "race awaiting 封盤"
        if not active:
            if self.date_id is not None and not self._was_off_meeting:
                written.extend(self._close_unsealed_scenes(fetch=date_id_i is not None))
            self.meeting_active = False
            log.info("off-meeting sleep (%s)", reason)
            if not self._was_off_meeting:
                self.ops.record(
                    "off_meeting",
                    "休市／非賽馬日",
                    date_id=date_id_i,
                    running_status=self.running_status,
                    reason=reason,
                )
            self._was_off_meeting = True
            self._bootstrapped_date_id = None
            self.polls_done += 1
            self.ops.mark_poll(ok=True)
            return written

        woke = self._was_off_meeting
        if woke:
            self.ops.record(
                "meeting_resume",
                "賽馬日開始／恢復輪詢",
                date_id=date_id_i,
                running_status=self.running_status,
                reason=reason,
            )
        elif self.running_status == 0:
            log.info("running_status=0 but %s; meeting active", reason)
        self._was_off_meeting = False
        self.meeting_active = True
        self._ensure_schedule()
        if date_id_i != self._bootstrapped_date_id:
            # Date-id reset staggers sparse polls; first active cycle should write now.
            # Use clock()-large so this works even when monotonic is still < cadence.
            due_at = self.clock() - 10_000.0
            for rt in self.runtime.values():
                rt.last_poll_at = due_at
            self._bootstrapped_date_id = date_id_i

        candidates_dense: list[tuple[int, float]] = []
        candidates_sparse: list[tuple[int, float]] = []
        now = self.clock()
        meeting = dict(self._meeting_runtime())
        for scene_num, rt in meeting.items():
            life = classify_lifecycle(
                LifecycleInputs(
                    scene_num=scene_num,
                    scene_status=None
                    if focus != scene_num
                    else (focus_type if isinstance(focus_type, int) else None),
                    focus_scene=focus if isinstance(focus, int) else None,
                    focus_type=focus_type if isinstance(focus_type, int) else None,
                    result_scene=result_scene if isinstance(result_scene, int) else None,
                    stagnant_win_frames=rt.stagnant_win_frames,
                    ever_at_post=rt.ever_at_post,
                    stagnant_threshold=self.config.stagnant_threshold,
                    quiet_sec=self._quiet_sec(rt, self._wall_now()),
                    quiet_frames=rt.quiet_frames,
                )
            )
            if rt.lifecycle not in (Lifecycle.SKIP.value,) and life != Lifecycle.CLOSED:
                try:
                    life = Lifecycle(rt.lifecycle)
                except ValueError:
                    pass

            if life == Lifecycle.CLOSED:
                if not rt.closed_written:
                    self._restore_runtime(rt)
                    if rt.last_pool_win is not None and not rt.closed_written:
                        candidates_dense.append((scene_num, 0.0))
                    else:
                        rt.lifecycle = Lifecycle.CLOSED.value
                        rt.closed_written = True
                continue
            if life == Lifecycle.SKIP and self._cadence_minutes(scene_num) is not None:
                # Unpolled or briefly unknown race: follow its post-time cadence.
                life = Lifecycle.OPEN

            cad = self._scene_cadence(scene_num, life)
            if life == Lifecycle.SEALED:
                if now - rt.last_poll_at < cad:
                    continue

            due = (now - rt.last_poll_at) >= cad - 1e-6
            # From T-3 on even the focus scene waits out its interval.
            paced = cad in (5.0, FINAL_CADENCE_SEC) and self._scene_budget(scene_num, cad) == 2.0
            focus_hot = focus == scene_num and life in {
                Lifecycle.LATE,
                Lifecycle.NEAR,
                Lifecycle.AT_POST,
                Lifecycle.OPEN,
            }
            # Focus may refresh a scene before its own cadence, but never
            # inside the per-scene snapshot floor.
            if not self._scene_snapshot_ready(scene_num, now=now):
                continue
            if not (due or focus_hot):
                continue
            if not due and paced:
                continue

            item = (scene_num, cad)
            # Bucket by minutes-to-post cadence. Rank status NEAR on a far
            # scene must not pull a 5 min / 2 min scene into the dense path.
            if cad >= SPARSE_STAGGER_MIN_SEC:
                candidates_sparse.append(item)
            else:
                candidates_dense.append(item)

        # Always include focus scene when running
        if isinstance(focus, int) and focus in meeting:
            if focus not in [c[0] for c in candidates_dense + candidates_sparse]:
                focus_life = Lifecycle.OPEN
                try:
                    focus_life = Lifecycle(self.runtime[focus].lifecycle)
                except ValueError:
                    pass
                if not self._scene_snapshot_ready(focus, now=now):
                    pass
                else:
                    focus_cad = self._scene_cadence(focus, focus_life)
                if self._scene_snapshot_ready(focus, now=now) and not (
                    focus_cad in (5.0, FINAL_CADENCE_SEC) and self._scene_budget(focus, focus_cad) == 2.0
                    and now - self.runtime[focus].last_poll_at < focus_cad - 1e-6
                ):
                    focus_item = (focus, focus_cad)
                    if focus_cad >= SPARSE_STAGGER_MIN_SEC:
                        candidates_sparse.append(focus_item)
                    else:
                        candidates_dense.append(focus_item)

        candidates_dense.sort(key=lambda x: x[1])
        candidates_sparse.sort(key=lambda x: (self.runtime[x[0]].last_poll_at, x[1]))
        # Far (>120 min, 5 min) and mid (120–30 min, 2 min): poll every due
        # scene on its own interval. One sparse scene per cycle made 11 open
        # scenes update about every 56 min. Keep the one-sparse cap only while
        # a scene is on the denser late cadence (≤30 min), so late polls stay tight.
        due_items = candidates_dense + candidates_sparse
        if self._dense_cadence_active():
            candidates = candidates_dense + candidates_sparse[:1]
        else:
            candidates = list(due_items)

        focus_scene = focus if isinstance(focus, int) else None
        focus_type_i = focus_type if isinstance(focus_type, int) else None
        result_scene_i = result_scene if isinstance(result_scene, int) else None
        # Until the meeting's race list is known, poll in candidate order so a
        # rank payload can drop scenes that are not on this card.
        if self.meeting_scenes() is None:
            for scene_num, _ in candidates:
                known = self.meeting_scenes()
                if known is not None and scene_num not in known:
                    continue
                snap = self._poll_scene(
                    scene_num,
                    focus_scene=focus_scene,
                    focus_type=focus_type_i,
                    result_scene=result_scene_i,
                )
                if snap is not None:
                    written.append(snap)
        else:
            to_poll: list[int] = []
            known = self.meeting_scenes()
            for scene_num, _ in candidates:
                if known is not None and scene_num not in known:
                    continue
                to_poll.append(scene_num)
            written.extend(
                self._poll_scenes(
                    to_poll,
                    focus_scene=focus_scene,
                    focus_type=focus_type_i,
                    result_scene=result_scene_i,
                )
            )

        self.polls_done += 1
        self.ops.mark_poll(ok=not self._cycle_failed)
        return written

    def _read_rank(self, scene_num: int) -> tuple[dict[str, Any], dict[str, Any]]:
        raw = self.client.fetch_rank(scene_num)
        return raw, parse_rank_lifecycle(raw)

    def _read_odds(self, scene_num: int) -> tuple[dict[str, Any], OddsSnapshot]:
        raw = self.client.fetch_odds(scene_num)
        return raw, parse_odds_response(raw, scene_num=scene_num)

    def refresh_too_soon(self, scene_num: int) -> bool:
        """True when a manual refresh would fetch this scene inside the floor."""
        return scene_num in self.runtime and not self._scene_snapshot_ready(scene_num)

    def refresh_scene(self, scene_num: int) -> OddsSnapshot | None:
        """Fetch timely + one scene (for UI live refresh). Ensures scene is tracked."""
        if scene_num not in self.runtime:
            self.runtime[scene_num] = SceneRuntime(scene_num=scene_num)
        self._throttle()
        try:
            timely = parse_timely(self.client.fetch_timely())
            self._last_global_poll = self.clock()
        except Exception as exc:  # noqa: BLE001
            log.warning("timely fetch failed during refresh: %s", exc)
            self.ops.record("timely_fail", str(exc), scene_num=scene_num)
            timely = {}

        running = timely.get("running_status")
        try:
            self.running_status = int(running) if running is not None else None
        except (TypeError, ValueError):
            self.running_status = None

        date_id = timely.get("date_id")
        try:
            date_id_i = int(date_id) if date_id is not None else None
        except (TypeError, ValueError):
            date_id_i = None
        self._reset_for_date(date_id_i)
        self.last_running_time = timely.get("last_running_time")
        self._remember_meeting(timely)
        if scene_num not in self.runtime:
            self.runtime[scene_num] = SceneRuntime(scene_num=scene_num)
        active, _reason = self._resolve_meeting_active(
            timely, date_id_i, probe_scene=scene_num
        )
        self.meeting_active = active
        if self.meeting_active:
            self._ensure_schedule()

        focus = timely.get("focus_scene")
        self.focus_scene = focus if isinstance(focus, int) else None
        focus_type = timely.get("focus_type")
        result_scene = _scene_int(timely.get("result_scene"))
        snap = self._poll_scene(
            scene_num,
            focus_scene=focus if isinstance(focus, int) else None,
            focus_type=focus_type if isinstance(focus_type, int) else None,
            result_scene=result_scene if isinstance(result_scene, int) else None,
            force_odds=True,
        )
        return snap

    def _wall_now(self) -> datetime:
        wall = self.wall_clock()
        if wall.tzinfo is None:
            return wall.replace(tzinfo=HKT)
        return wall

    def _past_last_race(self, timely: dict[str, Any]) -> bool:
        last_ts = timely.get("last_running_time")
        if last_ts is None:
            last_ts = self.last_running_time
        try:
            last_i = int(last_ts) if last_ts is not None else None
        except (TypeError, ValueError):
            last_i = None
        if last_i is None:
            return False
        last_post = datetime.fromtimestamp(last_i, tz=HKT)
        return self._wall_now() >= last_post + timedelta(seconds=LAST_RACE_GRACE_SEC)

    def _probe_scene_num(
        self,
        timely: dict[str, Any],
        *,
        probe_scene: int | None = None,
    ) -> int:
        if probe_scene is not None:
            return int(probe_scene)
        focus = timely.get("focus_scene")
        try:
            focus_i = int(focus) if focus is not None else None
        except (TypeError, ValueError):
            focus_i = None
        meeting = dict(self._meeting_runtime())
        if focus_i is not None and focus_i in meeting:
            return focus_i
        if 1 in meeting:
            return 1
        if meeting:
            return min(meeting)
        if self.config.scenes:
            return int(self.config.scenes[0])
        return 1

    def _probe_usable_odds(
        self,
        *,
        date_id: int | None,
        scene_num: int,
    ) -> bool:
        if date_id is None:
            return False
        try:
            self._throttle()
            self._begin_round(self._retry_budget(self._scheduled_sleep()))
            _raw, snap = self._fetch(lambda: self._read_odds(scene_num))
            self._last_global_poll = self.clock()
        except Exception as exc:  # noqa: BLE001
            log.warning("odds probe failed scene=%s: %s", scene_num, exc)
            self.ops.record(
                "odds_fail",
                str(exc),
                scene_num=scene_num,
                date_id=date_id,
            )
            self._cycle_failed = True
            return False
        usable = odds_are_usable(snap, date_id=date_id)
        log.info(
            "odds probe scene=%s date_id=%s usable=%s WIN=%.0f",
            scene_num,
            snap.date_id,
            usable,
            snap.pool_win,
        )
        return usable

    def _resolve_meeting_active(
        self,
        timely: dict[str, Any],
        date_id: int | None,
        *,
        probe_scene: int | None = None,
    ) -> tuple[bool, str]:
        """running_status!=0 is live; status 0 still wakes when odds exist."""
        if self.running_status != 0:
            return True, "running_status"
        if date_id is None:
            return False, "date_id cleared"
        if self._past_last_race(timely):
            return False, "last race finished"
        scene = self._probe_scene_num(timely, probe_scene=probe_scene)
        if self._probe_usable_odds(date_id=date_id, scene_num=scene):
            return True, f"odds present scene={scene} date_id={date_id}"
        return False, "no usable odds"

    @staticmethod
    def _snap_time(snap: OddsSnapshot) -> datetime | None:
        try:
            ts = parse_fetched_at(snap.fetched_at)
        except (AttributeError, TypeError, ValueError):
            return None
        return ts if ts.tzinfo is not None else ts.replace(tzinfo=HKT)

    @staticmethod
    def _quiet_sec(rt: SceneRuntime, now: datetime | None) -> float:
        if rt.last_change_at is None or now is None:
            return 0.0
        return max(0.0, (now - rt.last_change_at).total_seconds())

    def _restore_runtime(self, rt: SceneRuntime) -> None:
        """Recover pool-quiet state from stored snapshots after a restart."""
        if rt.restored:
            return
        rt.restored = True
        if self.date_id is None or rt.last_pool_win is not None:
            return
        try:
            snaps = self.store.load_scene(rt.scene_num, date_id=self.date_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("runtime restore failed scene=%s: %s", rt.scene_num, exc)
            return
        if not snaps:
            return
        last = snaps[-1]
        change_i = last_pool_change_index(snaps) or 0
        post_i = next((i for i, s in enumerate(snaps) if is_post_signal(s)), None)
        if post_i is not None:
            rt.ever_at_post = True
            change_i = max(change_i, post_i)
        rt.last_pool_win = last.pool_win
        rt.last_pool_pla = last.pool_pla
        rt.last_change_at = self._snap_time(snaps[change_i])
        rt.quiet_frames = len(snaps) - 1 - change_i
        rt.stagnant_win_frames = last.stagnant_win_frames
        rt.closed_written = any(is_closed(s) for s in snaps)
        if rt.lifecycle == Lifecycle.SKIP.value and rt.ever_at_post:
            rt.lifecycle = (
                Lifecycle.SEALED.value if resolve_seal(snaps).sealed else Lifecycle.AT_POST.value
            )

    def _close_scene(self, scene_num: int, *, fetch: bool = False) -> OddsSnapshot | None:
        """Write a CLOSED frame for a started race that has not sealed."""
        if self.date_id is None or self.config.dry_run:
            return None
        snaps = self.store.load_scene(scene_num, date_id=self.date_id)
        if not snaps or not any(is_post_signal(s) for s in snaps) or resolve_seal(snaps).sealed:
            return None
        last = snaps[-1]
        final = last
        if fetch:
            try:
                fresh = parse_odds_response(self.client.fetch_odds(scene_num), scene_num=scene_num)
                if odds_are_usable(fresh, date_id=self.date_id):
                    final = fresh
            except Exception as exc:  # noqa: BLE001
                log.warning("final odds fetch failed scene=%s: %s", scene_num, exc)
        stamp = _now_iso()
        now = self._snap_time(replace(last, fetched_at=stamp))
        prev = self._snap_time(last)
        if now is not None and prev is not None and now <= prev:
            stamp = (prev + timedelta(milliseconds=1)).isoformat()
        snap = replace(
            last,
            fetched_at=stamp,
            win=final.win,
            pla=final.pla,
            pool=final.pool,
            scene_status=6,
            lifecycle=Lifecycle.CLOSED.value,
        )
        self.store.append(snap)
        rt = self.runtime.get(scene_num)
        if rt is not None:
            rt.closed_written = True
            rt.lifecycle = Lifecycle.CLOSED.value
        log.info("closed unsealed scene=%s", scene_num)
        return snap

    def _has_unsealed_scene(self) -> bool:
        for _n, rt in self._meeting_runtime():
            self._restore_runtime(rt)
            if (
                rt.ever_at_post
                and rt.last_pool_win is not None
                and not rt.closed_written
                and rt.lifecycle != Lifecycle.SEALED.value
            ):
                return True
        return False

    def _close_unsealed_scenes(self, *, fetch: bool = False) -> list[OddsSnapshot]:
        out: list[OddsSnapshot] = []
        for scene_num, rt in self._meeting_runtime():
            if rt.closed_written:
                continue
            snap = self._close_scene(scene_num, fetch=fetch)
            if snap is not None:
                out.append(snap)
        return out

    def _poll_scenes(
        self,
        scene_nums: list[int],
        *,
        focus_scene: int | None,
        focus_type: int | None,
        result_scene: int | None,
    ) -> list[OddsSnapshot]:
        """Poll due scenes together so one rank/odds timeout cannot stall the rest."""
        if not scene_nums:
            return []
        kwargs = {
            "focus_scene": focus_scene,
            "focus_type": focus_type,
            "result_scene": result_scene,
        }
        if self.config.detach_slow_scenes:
            return self._dispatch_scenes(scene_nums, kwargs)
        if len(scene_nums) == 1:
            snap = self._poll_scene(scene_nums[0], **kwargs)
            return [snap] if snap is not None else []

        written: dict[int, OddsSnapshot] = {}
        lock = threading.Lock()

        def _one(scene_num: int) -> None:
            try:
                snap = self._poll_scene(scene_num, **kwargs)
            except Exception as exc:  # noqa: BLE001 — one scene must not abort others
                log.exception("scene poll failed scene=%s: %s", scene_num, exc)
                self._give_up(scene_num)
                return
            if snap is not None:
                with lock:
                    written[scene_num] = snap

        workers = min(len(scene_nums), 11)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="cashflow-scene") as pool:
            list(pool.map(_one, scene_nums))
        return [written[n] for n in scene_nums if n in written]

    def _reap_inflight(self) -> None:
        for scene_num in [n for n, job in self._inflight.items() if job.done()]:
            del self._inflight[scene_num]

    def _dispatch_scenes(self, scene_nums: list[int], kwargs: dict[str, Any]) -> list[OddsSnapshot]:
        """Start each scene on its own; slow ones finish in the background."""
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="cashflow-scene")

        def _one(scene_num: int) -> OddsSnapshot | None:
            try:
                return self._poll_scene(scene_num, **kwargs)
            except Exception as exc:  # noqa: BLE001
                log.exception("scene poll failed scene=%s: %s", scene_num, exc)
                self._give_up(scene_num)
                return None

        jobs = {n: self._pool.submit(_one, n) for n in scene_nums}
        wait(jobs.values(), timeout=CYCLE_WAIT_SEC)
        written = []
        for n, job in jobs.items():
            if not job.done():
                self._inflight[n] = job
            elif job.result() is not None:
                written.append(job.result())
        return written

    def _poll_scene(
        self,
        scene_num: int,
        *,
        focus_scene: int | None,
        focus_type: int | None,
        result_scene: int | None,
        force_odds: bool = False,
    ) -> OddsSnapshot | None:
        rt = self.runtime[scene_num]
        self._restore_runtime(rt)
        was_at_post = rt.ever_at_post
        rank_raw = None
        try:
            known = Lifecycle(rt.lifecycle)
        except ValueError:
            known = Lifecycle.OPEN
        if known == Lifecycle.SKIP:
            known = Lifecycle.OPEN
        self._begin_round(self._scene_budget(scene_num, max(self._scene_cadence(scene_num, known), self._snapshot_floor_sec())))
        try:
            self._throttle()
            rank_raw, rank = self._fetch(lambda: self._read_rank(scene_num))
            self._save_rank_runners(scene_num, rank_raw)
            self._last_global_poll = self.clock()
        except Exception as exc:  # noqa: BLE001 — keep poller alive
            log.warning("rank fetch failed scene=%s: %s", scene_num, exc)
            self.ops.record(
                "rank_fail",
                str(exc),
                scene_num=scene_num,
                date_id=self.date_id,
            )
            # A failed rank is not SKIP; keep the scene's lifecycle.
            self._give_up(scene_num)
            return None

        status = rank.get("scene_status")
        if status is not None and status >= 5:
            rt.ever_at_post = True

        time_bar = rank.get("time_bar") or {}
        self._remember_rank(scene_num, rank)
        rt.time_bar = dict(time_bar)
        rt.polled = True
        pre = classify_lifecycle(
            LifecycleInputs(
                scene_num=scene_num,
                scene_status=status if isinstance(status, int) else None,
                focus_scene=focus_scene,
                focus_type=focus_type,
                result_scene=result_scene,
                time_bar=time_bar,
                stagnant_win_frames=rt.stagnant_win_frames,
                ever_at_post=rt.ever_at_post,
                stagnant_threshold=self.config.stagnant_threshold,
                quiet_sec=self._quiet_sec(rt, self._wall_now()),
                quiet_frames=rt.quiet_frames,
            )
        )
        rt.lifecycle = pre.value

        final_frame = (
            pre == Lifecycle.CLOSED
            and not rt.closed_written
            and rt.last_pool_win is not None
        )
        if not force_odds and not final_frame:
            if pre == Lifecycle.SKIP and rt.ever_at_post and rt.last_pool_win is not None:
                pre = Lifecycle.AT_POST
            if not should_poll_odds(pre) and pre != Lifecycle.SEALED:
                rt.last_poll_at = self.clock()
                return None
            if pre == Lifecycle.CLOSED:
                rt.last_poll_at = self.clock()
                return None

        try:
            self._throttle()
            odds_raw, _parsed = self._fetch(lambda: self._read_odds(scene_num))
            self._last_global_poll = self.clock()
        except Exception as exc:  # noqa: BLE001
            log.warning("odds fetch failed scene=%s: %s", scene_num, exc)
            self.ops.record(
                "odds_fail",
                str(exc),
                scene_num=scene_num,
                date_id=self.date_id,
            )
            self._give_up(scene_num)
            return None
        rt.last_poll_at = self.clock()

        snap = parse_odds_response(
            odds_raw,
            scene_num=scene_num,
            fetched_at=_now_iso(),
            scene_status=status if isinstance(status, int) else None,
            time_bar=time_bar,
            focus_type=focus_type if focus_scene == scene_num else None,
        )
        if final_frame and not force_odds and not odds_are_usable(snap, date_id=self.date_id):
            closed = self._close_scene(scene_num)
            rt.closed_written = True
            return closed
        if (
            rt.ever_at_post
            and rt.last_pool_win
            and snap.pool_win <= 0
            and snap.pool_pla <= 0
        ):
            return None
        rt.stagnant_win_frames = next_stagnant_frames(
            rt.last_pool_win, snap.pool_win, rt.stagnant_win_frames
        )
        if snap.scene_status is not None and snap.scene_status >= 5:
            rt.ever_at_post = True
        if focus_scene == scene_num and isinstance(focus_type, int) and focus_type >= 5:
            rt.ever_at_post = True
        now = self._snap_time(snap)
        moved = (
            rt.last_pool_win is None
            or rt.last_pool_pla is None
            or abs(snap.pool_win - rt.last_pool_win) >= POOL_CHANGE_EPS
            or abs(snap.pool_pla - rt.last_pool_pla) >= POOL_CHANGE_EPS
        )
        if moved or rt.last_change_at is None or (rt.ever_at_post and not was_at_post):
            rt.last_change_at = now
            rt.quiet_frames = 0
        else:
            rt.quiet_frames += 1
        rt.last_pool_win = snap.pool_win
        rt.last_pool_pla = snap.pool_pla
        quiet_sec = self._quiet_sec(rt, now)

        snap = OddsSnapshot(
            fetched_at=snap.fetched_at,
            date_id=snap.date_id,
            scene_num=snap.scene_num,
            win=snap.win,
            pla=snap.pla,
            pool=snap.pool,
            scene_status=snap.scene_status,
            focus_type=snap.focus_type,
            time_bar=snap.time_bar,
            lifecycle=snap.lifecycle,
            stagnant_win_frames=rt.stagnant_win_frames,
            raw_meta={
                **snap.raw_meta,
                **self._snapshot_meeting_meta(snap),
                "quiet_sec": round(quiet_sec, 3),
            },
        )
        snap = annotate_snapshot_lifecycle(
            snap,
            focus_scene=focus_scene,
            focus_type=focus_type,
            result_scene=result_scene,
            ever_at_post=rt.ever_at_post,
            stagnant_threshold=self.config.stagnant_threshold,
            quiet_sec=quiet_sec,
            quiet_frames=rt.quiet_frames,
        )
        if snap.lifecycle == Lifecycle.SKIP.value and rt.ever_at_post:
            snap = replace(snap, lifecycle=Lifecycle.AT_POST.value)
        rt.lifecycle = snap.lifecycle
        if snap.lifecycle == Lifecycle.CLOSED.value:
            rt.closed_written = True

        if self.config.dry_run:
            log.info(
                "dry-run snapshot scene=%s life=%s WIN=%.0f stagnant=%s attr=%s mtp=%s",
                scene_num,
                snap.lifecycle,
                snap.pool_win,
                snap.stagnant_win_frames,
                should_attribute(snap.lifecycle),
                self.minutes_to_post(scene_num),
            )
        else:
            self.store.append(snap)
            self._save_combos(rank_raw, snap)
            log.info(
                "wrote snapshot scene=%s life=%s WIN=%.0f",
                scene_num,
                snap.lifecycle,
                snap.pool_win,
            )
        return snap

    def _save_combos(self, rank_raw: Any, snap: OddsSnapshot) -> None:
        try:
            row = combo_record(rank_raw, snap)
            if row is not None:
                self.combos.append(row)
        except Exception as exc:  # noqa: BLE001 - combination odds must not stop polling
            log.warning("combo odds save failed scene=%s: %s", snap.scene_num, exc)

    def run_forever(self) -> None:
        while True:
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001
                log.exception("poll cycle failed: %s", exc)
                self.ops.record("poll_cycle_fail", str(exc), date_id=self.date_id)
                self.ops.mark_poll(ok=False)
            if self.config.max_polls is not None and self.polls_done >= self.config.max_polls:
                log.info("reached max_polls=%s", self.config.max_polls)
                return
            self.sleep_fn(self.next_sleep_seconds())
