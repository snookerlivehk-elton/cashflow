"""Background finalizing and long-term 模擬投注 history."""

from __future__ import annotations

from dataclasses import replace

from test_checkpoint_stats import _series

from cashflow.checkpoint_stats import CHECKPOINT_LABELS
from cashflow.hypothetical_returns import evaluate_hypothetical_returns
from cashflow.retention import apply_retention
from cashflow.store import JsonlSnapshotStore
from cashflow.web import AppState


def _state(tmp_path):
    path = tmp_path / "snapshots.jsonl"
    JsonlSnapshotStore(path).extend(_series(sealed=True))
    state = AppState(
        store_path=str(path), scenes=[5], default_scene=5, window=0,
        base_url="https://example.invalid", enable_poller=False, min_interval=0.0,
        fetch_hkjc_results=False,
    )
    state.results.save(571, {
        "date_id": 571, "race_date": "2026-12-16", "status": "ok",
        "races": {"5": {"scene_num": 5, "finish": [{"place": 1, "horse": "1"}],
                        "payouts": {"WIN": [{"combo": "1", "amount": 40.0}]}}},
    })
    return state


def test_finalize_waits_for_meeting_end(tmp_path):
    state = _state(tmp_path)
    state.poller.date_id = 571
    state.poller.meeting_active = True
    assert state.finalize_days() == []
    stored = state.returns.load(571)
    assert stored is None or stored["races"]["5"]["status"] != "settled"

    state.poller.meeting_active = False
    assert state.finalize_days() == [571]
    assert state.checkpoints.load(5, date_id=571).stat_boards_locked
    assert state.returns.load(571)["races"]["5"]["status"] == "settled"
    nodes = state.checkpoint_returns.load(571)["checkpoints"]
    assert set(nodes) == set(CHECKPOINT_LABELS)


def test_archived_day_stays_in_simulated_returns(tmp_path):
    state = _state(tmp_path)
    state.poller.meeting_active = False
    state.finalize_days()
    state.store.extend([replace(s, date_id=572) for s in _series(sealed=True)])
    apply_retention(state.store, keep_race_days=1)
    assert not state.store.has_date(571)

    state.returns.path_for(571).unlink()
    state.checkpoint_returns.path_for(571).unlink()
    state.finalize_days()
    for checkpoint in (None, "T-5"):
        payload = evaluate_hypothetical_returns(
            state.store, state.results, state.returns, fetch=False,
            checkpoint=checkpoint, checkpoint_returns=state.checkpoint_returns,
            checkpoints=state.checkpoints,
        )
        if checkpoint:
            assert 571 in payload["date_ids"]
    nodes = state.checkpoint_returns.load(571)["checkpoints"]
    assert nodes["T-5"]["races"]["5"]["status"] == "settled"

    payload = evaluate_hypothetical_returns(
        state.store, state.results, state.returns, fetch=False, date_id=571,
    )
    assert payload["meetings"][0]["settled_races"] == 1


def test_late_payouts_fill_after_meeting_end(tmp_path):
    state = _state(tmp_path)
    state.results.path_for(571).unlink()
    state.poller.date_id = 571
    state.poller.meeting_active = True
    assert state.finalize_days() == []
    payload = evaluate_hypothetical_returns(
        state.store, state.results, state.returns, fetch=False, date_id=571,
    )
    assert payload["n_unsettled"] == 1

    state.poller.meeting_active = False
    assert state.finalize_days() == []
    payload = evaluate_hypothetical_returns(
        state.store, state.results, state.returns, fetch=False, date_id=571,
    )
    assert payload["n_unsettled"] == 1

    state.results.save(571, {
        "date_id": 571, "race_date": "2026-12-16", "status": "ok",
        "races": {"5": {"scene_num": 5, "finish": [{"place": 1, "horse": "1"}],
                        "payouts": {"WIN": [{"combo": "1", "amount": 40.0}]}}},
    })
    assert state.finalize_days() == [571]
    payload = evaluate_hypothetical_returns(
        state.store, state.results, state.returns, fetch=False, date_id=571,
    )
    assert payload["n_unsettled"] == 0
    assert payload["meetings"][0]["settled_races"] == 1
