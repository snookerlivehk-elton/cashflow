from __future__ import annotations

from cashflow.models import OddsSnapshot
from cashflow.ops import (
    OpsEventLog,
    history_days_payload,
    ops_status_payload,
    scan_snapshot_gaps,
)
from cashflow.store import JsonlSnapshotStore


def test_ops_event_log_ring_and_summary():
    log = OpsEventLog(capacity=3)
    log.record("odds_fail", "timeout", scene_num=5)
    log.record("rank_fail", "503", scene_num=5)
    log.record("snapshot", "ok", scene_num=5)
    log.record("off_meeting", "休市")
    events = log.list_events(limit=10)
    assert len(events) == 3  # capacity
    assert events[0]["kind"] == "off_meeting"  # newest first
    summary = log.summary()
    assert summary["event_count"] == 3
    assert summary["polls_fail"] >= 1


def test_scan_snapshot_gaps_and_history(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:10:00+08:00",
            date_id=571,
            scene_num=5,
            win={"1": 3.0},
            pla={},
            pool={"WIN": 1_000_000},
            lifecycle="LATE",
        )
    )
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:12:00+08:00",
            date_id=571,
            scene_num=5,
            win={"1": 2.9},
            pla={},
            pool={"WIN": 1_050_000},
            lifecycle="LATE",
        )
    )
    gaps = scan_snapshot_gaps(store, max_gap_sec=30)
    assert gaps
    assert gaps[0]["scene_num"] == 5
    assert gaps[0]["gap_sec"] == 120.0

    hist = history_days_payload(
        store,
        curve_index=[(571, 5)],
        checkpoint_index=[(571, 5)],
        keep_race_days=15,
    )
    assert hist["date_ids"] == [571]
    scene = hist["days"][0]["scenes"][0]
    assert scene["has_curve"] is True
    assert scene["has_checkpoints"] is True
    assert scene["snapshot_count"] == 2

    def boom(*_args, **_kwargs):
        raise AssertionError("history must not scan every snapshot")

    store.iter_all = boom  # type: ignore[method-assign]
    again = history_days_payload(store, keep_race_days=15)
    assert again["date_ids"] == [571]
    assert again["days"][0]["scenes"][0]["snapshot_count"] == 2


def test_ops_off_day_follows_meeting_active_not_running_status(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    payload = ops_status_payload(
        event_log=OpsEventLog(),
        store=store,
        meeting_active=True,
        running_status=0,
        poller_running=True,
    )
    assert payload["meeting_active"] is True
    assert payload["running_status"] == 0
    assert payload["off_day"] is False
    idle = ops_status_payload(
        event_log=OpsEventLog(),
        store=store,
        meeting_active=False,
        running_status=0,
        poller_running=True,
    )
    assert idle["off_day"] is True
