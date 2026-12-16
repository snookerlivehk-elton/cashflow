from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from cashflow.client import J18Client
from cashflow.parse import HKT
from cashflow.poller import Poller, PollerConfig, SceneRuntime
from cashflow.store import JsonlSnapshotStore


class FakeClient(J18Client):
    def __init__(self, fixtures: Path, *, running_status: int = 1, date_id: int = 571):
        super().__init__()
        self.odds = json.loads(
            (fixtures / "j18-live-calc-odds-raw-scene1.json").read_text()
        )
        self.rank = json.loads((fixtures / "j18-live-rank-sample.json").read_text())
        self.helper = json.loads((fixtures / "j18-helper-titles.json").read_text())
        self.running_status = running_status
        self.date_id = date_id
        self.timely_calls = 0
        self.odds_calls = 0
        self.rank_calls = 0
        self.helper_calls = 0

    def fetch_timely(self):
        self.timely_calls += 1
        return {
            "data": {
                "data": {
                    "running_status": self.running_status,
                    "date_id": self.date_id,
                    "scene_count": 9,
                    "time": "2026-12-16 18:35:49",
                    "scene_status": {
                        "scene_num": 1,
                        "type": 2,
                    },
                    "scene_result": {"scene_num": None},
                }
            }
        }

    def fetch_rank(self, scene_num: int):
        self.rank_calls += 1
        return self.rank

    def fetch_odds(self, scene_num: int):
        self.odds_calls += 1
        return self.odds

    def fetch_helper(self, *, all_races: bool = True):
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
    client = FakeClient(fixtures_dir, running_status=0)
    poller = Poller(
        client,
        store,
        PollerConfig(scenes=[1, 2], global_min_interval=0.0),
        sleep_fn=lambda _s: None,
        clock=lambda: 1000.0,
    )
    written = poller.poll_once()
    assert written == []
    assert client.timely_calls == 1
    assert client.odds_calls == 0
    assert client.rank_calls == 0
    assert client.helper_calls == 0
    assert poller.meeting_active is False
    assert poller.next_sleep_seconds() >= 300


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
