from __future__ import annotations

import json
from pathlib import Path

from cashflow.client import J18Client
from cashflow.poller import Poller, PollerConfig
from cashflow.store import JsonlSnapshotStore


class FakeClient(J18Client):
    def __init__(self, fixtures: Path):
        super().__init__()
        self.odds = json.loads(
            (fixtures / "j18-live-calc-odds-raw-scene1.json").read_text()
        )
        self.rank = json.loads((fixtures / "j18-live-rank-sample.json").read_text())
        self.timely_calls = 0
        self.odds_calls = 0

    def fetch_timely(self):
        self.timely_calls += 1
        return {
            "data": {
                "data": {
                    "running_status": 1,
                    "date_id": 571,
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
        return self.rank

    def fetch_odds(self, scene_num: int):
        self.odds_calls += 1
        return self.odds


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
    )
    written = poller.poll_once()
    assert len(written) == 1
    assert written[0].scene_num == 1
    assert written[0].pool_win > 0
    assert written[0].lifecycle in {"NEAR", "LATE", "OPEN", "AT_POST"}
    assert store.count() == 1
    assert client.timely_calls == 1
    assert client.odds_calls == 1
