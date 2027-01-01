from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

from cashflow.client import J18Client
from cashflow.parse import HKT
from cashflow.poller import Poller, PollerConfig, SceneRuntime
from cashflow.store import JsonlSnapshotStore


EMPTY_ODDS = {
    "code": 0,
    "message": "查询成功",
    "data": {
        "date_id": 571,
        "scene_num": 1,
        "win": {},
        "pla": {},
        "scene": {"json_data": {"pool": {}}},
    },
}


class FakeClient(J18Client):
    def __init__(
        self,
        fixtures: Path,
        *,
        running_status: int = 1,
        date_id: int | None = 571,
        empty_odds: bool = False,
        last_running_time: int | None = None,
        idle_timely_lists: bool = False,
        odds_date_id: int | None = None,
    ):
        super().__init__()
        self.odds = json.loads(
            (fixtures / "j18-live-calc-odds-raw-scene1.json").read_text()
        )
        self.rank = json.loads((fixtures / "j18-live-rank-sample.json").read_text())
        self.helper = json.loads((fixtures / "j18-helper-titles.json").read_text())
        self.running_status = running_status
        self.date_id = date_id
        self.empty_odds = empty_odds
        self.last_running_time = last_running_time
        self.idle_timely_lists = idle_timely_lists
        self.odds_date_id = odds_date_id
        self.timely_calls = 0
        self.odds_calls = 0
        self.rank_calls = 0
        self.helper_calls = 0
        self._lock = threading.Lock()
        self.fail_timely = False
        self.fail_rank_scenes: set[int] = set()
        self.fail_odds_scenes: set[int] = set()
        self.block_rank_scenes: dict[int, threading.Event] = {}
        self.rank_started: dict[int, threading.Event] = {}

    def fetch_timely(self):
        with self._lock:
            self.timely_calls += 1
            fail = self.fail_timely
        if fail:
            raise RuntimeError("The read operation timed out")
        scene_status: dict | list
        scene_result: dict | list
        if self.idle_timely_lists:
            scene_status = []
            scene_result = []
        else:
            scene_status = {"scene_num": 1, "type": 2}
            scene_result = {"scene_num": None}
        payload = {
            "running_status": self.running_status,
            "date_id": self.date_id,
            "scene_count": 9,
            "time": "2026-12-16 18:35:49",
            "scene_status": scene_status,
            "scene_result": scene_result,
        }
        if self.last_running_time is not None:
            payload["last_running_time"] = self.last_running_time
        return {"data": {"data": payload}}

    def fetch_rank(self, scene_num: int):
        started = self.rank_started.get(scene_num)
        if started is not None:
            started.set()
        blocked = self.block_rank_scenes.get(scene_num)
        if blocked is not None:
            blocked.wait(timeout=5)
        with self._lock:
            self.rank_calls += 1
            fail = scene_num in self.fail_rank_scenes
        if fail:
            raise RuntimeError("The read operation timed out")
        return self.rank

    def fetch_odds(self, scene_num: int):
        with self._lock:
            self.odds_calls += 1
            fail = scene_num in self.fail_odds_scenes
            empty_odds = self.empty_odds
        if fail:
            raise RuntimeError("HTTP 502")
        if empty_odds:
            empty = json.loads(json.dumps(EMPTY_ODDS))
            empty["data"]["date_id"] = self.date_id
            empty["data"]["scene_num"] = scene_num
            return empty
        odds = json.loads(json.dumps(self.odds))
        if self.odds_date_id is not None:
            odds["data"]["date_id"] = self.odds_date_id
            scene = odds["data"].get("scene")
            if isinstance(scene, dict):
                scene["date_id"] = self.odds_date_id
        return odds

    def fetch_helper(self, *, all_races: bool = True):
        with self._lock:
            self.helper_calls += 1
        return self.helper


def test_poller_writes_snapshot(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    sleeps: list[float] = []
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1], max_polls=1, global_min_interval=0.0),
        sleep_fn=sleeps.append,
        clock=lambda: 1000.0,
        wall_clock=lambda: datetime(2026, 12, 16, 18, 30, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert len(written) == 1
    assert written[0].scene_num == 1
    assert written[0].pool_win > 0
    assert written[0].lifecycle in {"NEAR", "LATE", "OPEN", "AT_POST"}
    assert store.count() == 1
    assert client.timely_calls == 1
    assert client.odds_calls == 1
    assert client.helper_calls == 1
    assert poller.schedule[1].hour == 18


def test_poller_off_meeting_skips_odds(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(
        fixtures_dir, running_status=0, empty_odds=True, idle_timely_lists=True
    )
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
        wall_clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert written == []
    assert client.timely_calls == 1
    assert client.odds_calls == 1  # probe only
    assert client.rank_calls == 0
    assert client.helper_calls == 0
    assert poller.meeting_active is False
    assert poller.next_sleep_seconds() >= 300


def test_poller_wakes_on_odds_when_running_status_zero(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    # 2026-12-16 21:30 HKT — last race still ahead of the 10:00 wall clock
    last_post = int(datetime(2026, 12, 16, 21, 30, tzinfo=HKT).timestamp())
    client = FakeClient(
        fixtures_dir,
        running_status=0,
        last_running_time=last_post,
        idle_timely_lists=True,
    )
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
        wall_clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert poller.meeting_active is True
    assert poller.running_status == 0
    assert len(written) == 1
    assert written[0].pool_win > 0
    assert store.count() == 1
    assert client.odds_calls >= 2  # probe + scene poll
    assert client.rank_calls == 1
    assert client.helper_calls == 1
    # Far from post (>120 min) → 5 min cadence, not 10 min off-day sleep
    assert poller.next_sleep_seconds() == 300.0

    refreshed = poller.refresh_scene(1)
    assert refreshed is not None
    assert poller.meeting_active is True
    assert poller.running_status == 0


def test_poller_sleeps_after_last_race_even_if_odds_remain(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    last_post = int(datetime(2026, 12, 16, 21, 30, tzinfo=HKT).timestamp())
    client = FakeClient(
        fixtures_dir,
        running_status=0,
        last_running_time=last_post,
        idle_timely_lists=True,
    )
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
        wall_clock=lambda: datetime(2026, 12, 16, 22, 0, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert written == []
    assert poller.meeting_active is False
    assert client.odds_calls == 0  # last race done; skip probe
    assert client.rank_calls == 0
    assert poller.next_sleep_seconds() >= 300


def test_poller_sleeps_when_date_id_cleared(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir, running_status=0, date_id=None)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
    )
    written = poller.poll_once()
    assert written == []
    assert poller.meeting_active is False
    assert client.odds_calls == 0
    assert client.rank_calls == 0


def test_poller_sleeps_when_odds_date_id_mismatch(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(
        fixtures_dir,
        running_status=0,
        date_id=572,
        odds_date_id=571,
        idle_timely_lists=True,
    )
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
        wall_clock=lambda: datetime(2026, 12, 19, 23, 40, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert written == []
    assert poller.meeting_active is False
    assert client.odds_calls == 1
    assert client.rank_calls == 0


def test_poller_resets_runtime_on_date_id_change(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir, date_id=571)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
        wall_clock=lambda: datetime(2026, 12, 16, 18, 30, tzinfo=HKT),
    )
    poller.poll_once()
    poller.runtime[1].ever_at_post = True
    poller.runtime[1].stagnant_win_frames = 3
    client.date_id = 572
    poller.poll_once()
    rt = poller.runtime[1]
    assert rt.ever_at_post is False
    assert rt.stagnant_win_frames == 0
    assert isinstance(rt, SceneRuntime)
    assert poller.date_id == 572


class _Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_poller_far_cadence_polls_every_open_scene(tmp_path, fixtures_dir):
    """Open → T-120: one cycle must refresh every due scene, not one sparse scene."""
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    clock = _Clock(1000.0)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2, 5], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=clock,
        wall_clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert {s.scene_num for s in written} == {1, 2, 5}
    assert poller.minutes_to_post(1) > 120
    assert poller.next_sleep_seconds() == 300.0

    # Same scenes are due again after the 5-minute far interval.
    clock.t = 1000.0 + 300.0
    written2 = poller.poll_once()
    assert {s.scene_num for s in written2} == {1, 2, 5}
    assert store.count() == 6


def test_poller_mid_band_polls_every_due_scene(tmp_path, fixtures_dir):
    """120–30 min: each due scene is polled on the 2-minute interval."""
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    clock = _Clock(1000.0)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=clock,
        # Scene 1 posts 18:40, scene 2 posts 19:15 → both inside 120–30.
        wall_clock=lambda: datetime(2026, 12, 16, 17, 30, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert {s.scene_num for s in written} == {1, 2}
    assert 30 < poller.minutes_to_post(1) <= 120
    assert 30 < poller.minutes_to_post(2) <= 120
    assert poller.next_sleep_seconds() == 120.0

    clock.t = 1000.0 + 120.0
    written2 = poller.poll_once()
    assert {s.scene_num for s in written2} == {1, 2}


def test_poller_late_cadence_still_caps_sparse_scenes(tmp_path, fixtures_dir):
    """≤30 min stays dense; do not fetch every far scene in that same cycle."""
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2, 5], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
        # Scene 1 is 20 min from post (15s cadence); 2 and 5 are still sparse.
        wall_clock=lambda: datetime(2026, 12, 16, 18, 20, tzinfo=HKT),
    )
    written = poller.poll_once()
    scenes = {s.scene_num for s in written}
    assert 1 in scenes
    assert poller.minutes_to_post(1) <= 30
    assert len(scenes) < 3
    assert poller.next_sleep_seconds() == 15.0


def test_snapshot_floor_is_per_scene_not_per_http_call(tmp_path, fixtures_dir):
    """timely/rank/odds for one frame may run together; same scene waits 2s."""
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    clock = _Clock(1000.0)
    sleeps: list[float] = []

    def sleep_fn(seconds: float) -> None:
        sleeps.append(seconds)
        clock.t += seconds

    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2], global_min_interval=2.0),
        sleep_fn=sleep_fn,
        clock=clock,
        # Scene 1 posts 18:40 → 2 min before post → 2s cadence.
        wall_clock=lambda: datetime(2026, 12, 16, 18, 38, tzinfo=HKT),
    )
    written = poller.poll_once()
    first_scenes = {s.scene_num for s in written}
    assert 1 in first_scenes
    assert poller.minutes_to_post(1) <= 3
    # One frame is timely + rank + odds. A per-call 2s gap would sleep here.
    assert sleeps == []
    assert client.rank_calls == len(written)
    assert client.odds_calls == len(written)
    first_count = store.count()

    written_again = poller.poll_once()
    assert written_again == []
    assert store.count() == first_count

    clock.t += 2.0
    written_later = poller.poll_once()
    assert {s.scene_num for s in written_later} == {1}
    assert store.count() == first_count + 1
    assert poller.next_sleep_seconds() == 2.0


def test_far_scenes_are_not_polled_every_two_seconds(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    clock = _Clock(1000.0)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2], global_min_interval=2.0),
        sleep_fn=lambda _s: None,
        clock=clock,
        wall_clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert {s.scene_num for s in written} == {1, 2}
    assert poller.minutes_to_post(1) > 120
    assert poller.minutes_to_post(2) > 120

    # Same instant: even the focus scene stays inside the 2s snapshot floor.
    assert poller.poll_once() == []
    assert store.count() == 2

    clock.t += 2.0
    written2 = poller.poll_once()
    # Fixture focus is scene 1, so focus may refresh it after the floor.
    # Scene 2 is not due on the 5-minute far cadence.
    assert 2 not in {s.scene_num for s in written2}
    assert poller.next_sleep_seconds() == 300.0


def test_rank_failure_does_not_write_snapshot_and_retries_soon(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    clock = _Clock(1000.0)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1], global_min_interval=2.0),
        sleep_fn=lambda _s: None,
        clock=clock,
        wall_clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=HKT),
    )
    written = poller.poll_once()
    assert len(written) == 1
    last_poll = poller.runtime[1].last_poll_at
    life = poller.runtime[1].lifecycle

    client.fail_rank_scenes = {1}
    clock.t += 300.0
    failed = poller.poll_once()
    assert failed == []
    assert store.count() == 1
    assert poller.runtime[1].last_poll_at == last_poll
    assert poller.runtime[1].lifecycle == life
    assert poller.runtime[1].lifecycle != "SKIP"
    assert poller.next_sleep_seconds() == 2.0

    # Same instant is still inside the 2 s floor.
    rank_after_fail = client.rank_calls
    assert poller.poll_once() == []
    assert client.rank_calls == rank_after_fail

    client.fail_rank_scenes = set()
    clock.t += 2.0
    retried = poller.poll_once()
    assert len(retried) == 1
    assert store.count() == 2
    # Successful far cadence stays 5 minutes; retry did not densify the table.
    assert poller.next_sleep_seconds() == 300.0


def test_odds_failure_does_not_write_fake_snapshot(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    clock = _Clock(1000.0)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1], global_min_interval=2.0),
        sleep_fn=lambda _s: None,
        clock=clock,
        wall_clock=lambda: datetime(2026, 12, 16, 18, 20, tzinfo=HKT),
    )
    assert len(poller.poll_once()) == 1
    last_poll = poller.runtime[1].last_poll_at
    assert poller.next_sleep_seconds() == 15.0

    client.fail_odds_scenes = {1}
    clock.t += 15.0
    assert poller.poll_once() == []
    assert store.count() == 1
    assert poller.runtime[1].last_poll_at == last_poll
    assert poller.next_sleep_seconds() == 2.0

    client.fail_odds_scenes = set()
    clock.t += 2.0
    written = poller.poll_once()
    assert len(written) == 1
    assert store.count() == 2
    assert poller.next_sleep_seconds() == 15.0


def test_timely_failure_retries_soon_without_snapshots(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    clock = _Clock(1000.0)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2], global_min_interval=2.0),
        sleep_fn=lambda _s: None,
        clock=clock,
        wall_clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=HKT),
    )
    client.fail_timely = True
    assert poller.poll_once() == []
    assert store.count() == 0
    assert client.rank_calls == 0
    assert poller.next_sleep_seconds() == 2.0

    client.fail_timely = False
    clock.t += 2.0
    written = poller.poll_once()
    assert {s.scene_num for s in written} == {1, 2}
    assert poller.next_sleep_seconds() == 300.0


def test_one_scene_rank_timeout_does_not_block_other_scenes(tmp_path, fixtures_dir):
    store = JsonlSnapshotStore(tmp_path / "out.jsonl")
    client = FakeClient(fixtures_dir)
    hold = threading.Event()
    started = threading.Event()
    client.block_rank_scenes = {1: hold}
    client.rank_started = {1: started}
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
        wall_clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=HKT),
    )
    result: list = []

    def run() -> None:
        result.extend(poller.poll_once())

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(timeout=2)
    deadline = time.time() + 2
    scene2_written = False
    while time.time() < deadline:
        if any(s.scene_num == 2 for s in store.load_scene(2)):
            scene2_written = True
            break
        time.sleep(0.01)
    assert scene2_written
    assert store.load_scene(1) == []
    hold.set()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert {s.scene_num for s in result} == {1, 2}
    assert store.count() == 2
