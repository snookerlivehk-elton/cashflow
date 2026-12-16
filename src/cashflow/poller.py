"""Lifecycle-aware poller: timely → rank → odds → snapshot store."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Callable

from .client import J18Client
from .lifecycle import (
    DEFAULT_STAGNANT_FRAMES,
    annotate_snapshot_lifecycle,
    cadence_seconds,
    classify_lifecycle,
    next_stagnant_frames,
    should_attribute,
    should_poll_odds,
    LifecycleInputs,
)
from .models import Lifecycle, OddsSnapshot
from .parse import parse_odds_response, parse_rank_lifecycle, parse_timely, _now_iso
from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)


@dataclass
class SceneRuntime:
    scene_num: int
    ever_at_post: bool = False
    stagnant_win_frames: int = 0
    last_pool_win: float | None = None
    last_poll_at: float = 0.0
    lifecycle: str = Lifecycle.SKIP.value


@dataclass
class PollerConfig:
    scenes: list[int] = field(default_factory=lambda: list(range(1, 12)))
    store_path: str = "data/snapshots.jsonl"
    max_polls: int | None = None
    global_min_interval: float = 2.0
    stagnant_threshold: int = DEFAULT_STAGNANT_FRAMES
    dry_run: bool = False


class Poller:
    def __init__(
        self,
        client: J18Client,
        store: JsonlSnapshotStore,
        config: PollerConfig | None = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self.store = store
        self.config = config or PollerConfig()
        self.sleep_fn = sleep_fn
        self.clock = clock
        self.runtime: dict[int, SceneRuntime] = {
            n: SceneRuntime(scene_num=n) for n in self.config.scenes
        }
        self._last_global_poll = 0.0
        self.polls_done = 0

    def _throttle(self) -> None:
        elapsed = self.clock() - self._last_global_poll
        wait = self.config.global_min_interval - elapsed
        if wait > 0:
            self.sleep_fn(wait)

    def poll_once(self) -> list[OddsSnapshot]:
        self._throttle()
        timely_raw = self.client.fetch_timely()
        timely = parse_timely(timely_raw)
        self._last_global_poll = self.clock()

        focus = timely.get("focus_scene")
        focus_type = timely.get("focus_type")
        result_scene = timely.get("result_scene")
        written: list[OddsSnapshot] = []

        # Decide which scenes to hit this round
        candidates: list[tuple[int, float]] = []
        now = self.clock()
        for scene_num, rt in self.runtime.items():
            # Cheap pre-classify using last known status + timely focus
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
                )
            )
            # Prefer last known lifecycle if we have it
            if rt.lifecycle not in (Lifecycle.SKIP.value,):
                try:
                    life = Lifecycle(rt.lifecycle)
                except ValueError:
                    pass

            if life == Lifecycle.CLOSED:
                continue
            if life == Lifecycle.SEALED:
                # occasional confirmation only — skip most rounds
                if now - rt.last_poll_at < cadence_seconds(life):
                    continue

            due = (now - rt.last_poll_at) >= cadence_seconds(life)
            if due or (focus == scene_num and life in {
                Lifecycle.LATE, Lifecycle.NEAR, Lifecycle.AT_POST, Lifecycle.OPEN
            }):
                candidates.append((scene_num, cadence_seconds(life)))

        # Always include focus scene when running
        if isinstance(focus, int) and focus in self.runtime:
            if focus not in [c[0] for c in candidates]:
                candidates.append((focus, cadence_seconds(Lifecycle.NEAR)))

        # Sort: fastest cadence first (at_post / near)
        candidates.sort(key=lambda x: x[1])

        for scene_num, _ in candidates:
            snap = self._poll_scene(
                scene_num,
                focus_scene=focus if isinstance(focus, int) else None,
                focus_type=focus_type if isinstance(focus_type, int) else None,
                result_scene=result_scene if isinstance(result_scene, int) else None,
            )
            if snap is not None:
                written.append(snap)

        self.polls_done += 1
        return written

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
            timely = {}
        focus = timely.get("focus_scene")
        focus_type = timely.get("focus_type")
        result_scene = timely.get("result_scene")
        return self._poll_scene(
            scene_num,
            focus_scene=focus if isinstance(focus, int) else None,
            focus_type=focus_type if isinstance(focus_type, int) else None,
            result_scene=result_scene if isinstance(result_scene, int) else None,
            force_odds=True,
        )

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
        try:
            self._throttle()
            rank_raw = self.client.fetch_rank(scene_num)
            rank = parse_rank_lifecycle(rank_raw)
            self._last_global_poll = self.clock()
        except Exception as exc:  # noqa: BLE001 — keep poller alive
            log.warning("rank fetch failed scene=%s: %s", scene_num, exc)
            rank = {"scene_status": None, "time_bar": {}}

        status = rank.get("scene_status")
        if status is not None and status >= 5:
            rt.ever_at_post = True

        pre = classify_lifecycle(
            LifecycleInputs(
                scene_num=scene_num,
                scene_status=status if isinstance(status, int) else None,
                focus_scene=focus_scene,
                focus_type=focus_type,
                result_scene=result_scene,
                time_bar=rank.get("time_bar") or {},
                stagnant_win_frames=rt.stagnant_win_frames,
                ever_at_post=rt.ever_at_post,
                stagnant_threshold=self.config.stagnant_threshold,
            )
        )
        rt.lifecycle = pre.value
        rt.last_poll_at = self.clock()

        if not force_odds:
            if not should_poll_odds(pre) and pre != Lifecycle.SEALED:
                return None
            if pre == Lifecycle.CLOSED:
                return None

        try:
            self._throttle()
            odds_raw = self.client.fetch_odds(scene_num)
            self._last_global_poll = self.clock()
        except Exception as exc:  # noqa: BLE001
            log.warning("odds fetch failed scene=%s: %s", scene_num, exc)
            return None

        snap = parse_odds_response(
            odds_raw,
            scene_num=scene_num,
            fetched_at=_now_iso(),
            scene_status=status if isinstance(status, int) else None,
            time_bar=rank.get("time_bar") or {},
            focus_type=focus_type if focus_scene == scene_num else None,
        )
        rt.stagnant_win_frames = next_stagnant_frames(
            rt.last_pool_win, snap.pool_win, rt.stagnant_win_frames
        )
        rt.last_pool_win = snap.pool_win
        if snap.scene_status is not None and snap.scene_status >= 5:
            rt.ever_at_post = True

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
            raw_meta=snap.raw_meta,
        )
        snap = annotate_snapshot_lifecycle(
            snap,
            focus_scene=focus_scene,
            focus_type=focus_type,
            result_scene=result_scene,
            ever_at_post=rt.ever_at_post,
            stagnant_threshold=self.config.stagnant_threshold,
        )
        rt.lifecycle = snap.lifecycle

        if self.config.dry_run:
            log.info(
                "dry-run snapshot scene=%s life=%s WIN=%.0f stagnant=%s attr=%s",
                scene_num,
                snap.lifecycle,
                snap.pool_win,
                snap.stagnant_win_frames,
                should_attribute(snap.lifecycle),
            )
        else:
            self.store.append(snap)
            log.info(
                "wrote snapshot scene=%s life=%s WIN=%.0f",
                scene_num,
                snap.lifecycle,
                snap.pool_win,
            )
        return snap

    def run_forever(self) -> None:
        backoff = self.config.global_min_interval
        while True:
            try:
                self.poll_once()
                backoff = self.config.global_min_interval
            except Exception as exc:  # noqa: BLE001
                log.exception("poll cycle failed: %s", exc)
                self.sleep_fn(backoff)
                backoff = min(backoff * 2, 60.0)
            if self.config.max_polls is not None and self.polls_done >= self.config.max_polls:
                log.info("reached max_polls=%s", self.config.max_polls)
                return
            # Sleep based on the hottest active lifecycle
            hottest = Lifecycle.OPEN
            for rt in self.runtime.values():
                try:
                    life = Lifecycle(rt.lifecycle)
                except ValueError:
                    continue
                if life in (Lifecycle.AT_POST, Lifecycle.NEAR, Lifecycle.LATE):
                    hottest = life
                    break
                if life == Lifecycle.OPEN:
                    hottest = Lifecycle.OPEN
            self.sleep_fn(cadence_seconds(hottest))
