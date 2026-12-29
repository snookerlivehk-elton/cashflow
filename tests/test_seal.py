"""封盤 needs both pools quiet for 90 seconds."""

from __future__ import annotations

from datetime import datetime, timedelta

from cashflow import poller as poller_mod
from cashflow.attribution import attribute_win_delta
from cashflow.client import J18Client
from cashflow.models import OddsSnapshot
from cashflow.parse import HKT
from cashflow.poller import Poller, PollerConfig
from cashflow.seal import effective_lifecycle, resolve_seal
from cashflow.store import JsonlSnapshotStore

T0 = datetime(2026, 12, 29, 18, 40, tzinfo=HKT)


def _snap(sec, win=1_000_000.0, pla=500_000.0, life="AT_POST", status=5):
    return OddsSnapshot(
        fetched_at=(T0 + timedelta(seconds=sec)).isoformat(),
        date_id=575,
        scene_num=1,
        win={"1": 3.0, "2": 5.0},
        pla={"1": 1.5, "2": 2.0},
        pool={"WIN": win, "PLA": pla},
        lifecycle=life,
        scene_status=status,
    )


def _quiet(start, end, step=10, **kw):
    return [_snap(s, **kw) for s in range(start, end + 1, step)]


def test_three_unchanged_frames_do_not_seal():
    snaps = [_snap(0, win=900_000), *_quiet(2, 8, 2)]
    assert resolve_seal(snaps).sealed is False


def test_seals_after_90_seconds_at_last_change():
    snaps = [_snap(0, win=900_000), *_quiet(10, 90)]
    assert resolve_seal(snaps).sealed is False
    snaps.append(_snap(100))
    state = resolve_seal(snaps)
    assert state.sealed is True
    assert state.anchor_index == 1
    assert state.anchor_at == snaps[1].fetched_at
    assert state.confirmed_at == snaps[-1].fetched_at


def test_needs_two_frames_after_last_change():
    snaps = [_snap(0, win=900_000), _snap(10), _snap(120)]
    assert resolve_seal(snaps).sealed is False
    assert resolve_seal([*snaps, _snap(130)]).sealed is True


def test_pla_only_change_resets_timer():
    snaps = [_snap(0, win=900_000), *_quiet(10, 60), *_quiet(70, 150, pla=510_000)]
    assert resolve_seal(snaps).sealed is False
    state = resolve_seal([*snaps, _snap(160, pla=510_000)])
    assert state.sealed is True
    assert state.anchor_at == (T0 + timedelta(seconds=70)).isoformat()


def test_movement_after_confirmation_unseals():
    snaps = [_snap(0, win=900_000), *_quiet(10, 100)]
    assert resolve_seal(snaps).sealed is True
    snaps.append(_snap(130, win=1_000_500, life="SEALED"))
    assert resolve_seal(snaps).sealed is False
    assert effective_lifecycle(snaps) == "AT_POST"


def test_old_sealed_labels_are_ignored():
    snaps = [_snap(0, win=900_000, life="SEALED"), _snap(5, life="SEALED")]
    assert resolve_seal(snaps).sealed is False
    delta = attribute_win_delta(snaps[0], snaps[1])
    assert "sealed" not in delta.flags


def test_closed_frame_confirms_at_last_change():
    snaps = [_snap(0, win=900_000), _snap(5), _snap(20, life="CLOSED", status=6)]
    state = resolve_seal(snaps)
    assert state.sealed is True
    assert state.anchor_index == 1


def test_no_seal_before_race_starts():
    snaps = _quiet(0, 300, 30, life="OPEN", status=0)
    assert resolve_seal(snaps).sealed is False


class _Client(J18Client):
    def __init__(self):
        super().__init__()
        self.status = 5
        self.win = 1_000_000
        self.pla = 500_000

    def fetch_timely(self):
        return {"data": {"data": {"running_status": 1, "date_id": 575, "date_val": "2026-12-29",
                                  "scene_count": 1, "scene_status": [], "scene_result": []}}}

    def fetch_helper(self, *, all_races=True):
        return {"code": 0, "data": {"1": {"title": T0.strftime("%Y年%m月%d日 %H:%M 跑馬地 草地")}}}

    def fetch_rank(self, scene_num):
        return {"code": 0, "data": {"scene_status": self.status, "date_id": 575, "time_bar": {}}}

    def fetch_odds(self, scene_num):
        return {"code": 0, "data": {"date_id": 575, "win": {"1": 3.0, "2": 4.0},
                                    "pla": {"1": 1.5, "2": 1.8},
                                    "pool": {"WIN": self.win, "PLA": self.pla}}}


def test_poller_tracks_quiet_time_restores_and_writes_final_frame(tmp_path, monkeypatch):
    now = {"sec": 0}
    monkeypatch.setattr(poller_mod, "_now_iso", lambda: (T0 + timedelta(seconds=now["sec"])).isoformat())
    client = _Client()
    path = tmp_path / "s.jsonl"

    def make():
        return Poller(client, JsonlSnapshotStore(path),
                      PollerConfig(scenes=[1], store_path=str(path), global_min_interval=0.0),
                      sleep_fn=lambda _s: None, clock=lambda: 1000.0 + now["sec"],
                      wall_clock=lambda: T0 + timedelta(seconds=now["sec"]))

    def poll(p, sec):
        now["sec"] = sec
        return p.poll_once()

    p = make()
    poll(p, 0)
    client.win += 10_000
    poll(p, 10)
    client.pla += 5_000
    snap = poll(p, 20)[0]
    assert snap.raw_meta["quiet_sec"] == 0
    assert snap.raw_meta["race_date"] == "2026-12-29"
    assert poll(p, 60)[0].lifecycle == "AT_POST"

    restarted = make()
    snap = poll(restarted, 110)[0]
    assert snap.lifecycle == "SEALED"
    assert snap.raw_meta["quiet_sec"] == 90

    client.status = 6
    client.win += 100_000
    final = poll(restarted, 150)
    assert [s.lifecycle for s in final] == ["CLOSED"]
    assert poll(restarted, 200) == []
    state = resolve_seal(restarted.store.load_scene(1))
    assert state.sealed and state.anchor_at == final[0].fetched_at


def test_finished_legacy_recording_seals_at_last_change(tmp_path):
    import json
    from dataclasses import replace

    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    snaps = [_snap(0, win=900_000), *_quiet(10, 30, 10, life="SEALED")]
    store.extend(snaps)
    assert resolve_seal(store.load_scene(1, date_id=575)).sealed is False

    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "575.json").write_text(
        json.dumps({"races": {"1": {"finish": [{"place": 1, "horse": "1"}]}}}), encoding="utf-8"
    )
    state = resolve_seal(store.load_scene(1, date_id=575))
    assert state.sealed is True and state.anchor_index == 1

    store.append(replace(_snap(40, life="SEALED"), raw_meta={"quiet_sec": 30.0}))
    assert resolve_seal(store.load_scene(1, date_id=575)).sealed is False


def test_legacy_recording_ends_when_next_race_starts(tmp_path):
    from dataclasses import replace

    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.extend([_snap(0, win=900_000), *_quiet(10, 30, 10, life="SEALED")])
    store.append(replace(_snap(1800), scene_num=2))
    assert resolve_seal(store.load_scene(1, date_id=575)).sealed is True


def test_negligible_late_adjustment_keeps_anchor_and_final_values():
    from dataclasses import replace

    from cashflow.checkpoints import SEALED_LABEL, build_checkpoint_board, frame_by_label
    from cashflow.leaderboard import live_interval_pair
    from cashflow.seal import sealed_view

    snaps = [_snap(-60, win=600_000), _snap(0, win=1_000_000), _snap(30, win=1_000_000)]
    late = replace(_snap(70, win=1_002_000), win={"1": 2.9, "2": 5.1})
    snaps += [late] + [replace(late, fetched_at=_snap(s).fetched_at) for s in (120, 160)]
    state = resolve_seal(snaps)
    assert state.sealed and state.anchor_index == 1
    view, _ = sealed_view(snaps)
    assert view[1].pool_win == 1_002_000 and view[1].win == late.win
    assert resolve_seal(view).anchor_index == 1

    board = build_checkpoint_board(snaps)
    assert board.post_time == snaps[1].fetched_at
    frame = frame_by_label(board, SEALED_LABEL)
    assert frame.t == snaps[1].fetched_at
    assert round(frame.delta_pool_win) == 402_000
    assert {h.horse: h.odds for h in frame.leaderboard}["1"] == 2.9
    pair = live_interval_pair(snaps)
    assert pair[1].fetched_at == snaps[1].fetched_at and pair[1].pool_win == 1_002_000


def test_meaningful_late_change_moves_anchor():
    snaps = [_snap(-60, win=600_000), _snap(0), *_quiet(70, 160, 30, win=1_020_000)]
    assert resolve_seal(snaps).anchor_index == 2


class _LastRaceClient(_Client):
    def __init__(self):
        super().__init__()
        self.running = 1
        self.odds_ok = True

    def fetch_timely(self):
        raw = super().fetch_timely()
        raw["data"]["data"].update(running_status=self.running, last_running_time=int(T0.timestamp()))
        return raw

    def fetch_odds(self, scene_num):
        if not self.odds_ok:
            return {"code": 0, "data": {"date_id": 575, "win": {}, "pla": {}, "pool": {}}}
        return super().fetch_odds(scene_num)


def _last_race(tmp_path, monkeypatch):
    now = {"sec": 0}
    monkeypatch.setattr(poller_mod, "_now_iso", lambda: (T0 + timedelta(seconds=now["sec"])).isoformat())
    client = _LastRaceClient()
    path = tmp_path / "s.jsonl"
    poller = Poller(client, JsonlSnapshotStore(path),
                    PollerConfig(scenes=[1], store_path=str(path), global_min_interval=2.0),
                    sleep_fn=lambda _s: None, clock=lambda: 1000.0 + now["sec"],
                    wall_clock=lambda: T0 + timedelta(seconds=now["sec"]))

    def run_until(sec):
        while now["sec"] < sec:
            poller.poll_once()
            now["sec"] += max(1, int(poller.next_sleep_seconds()))

    return client, poller, run_until


def test_last_race_is_recorded_until_quiet_period(tmp_path, monkeypatch):
    client, poller, run_until = _last_race(tmp_path, monkeypatch)
    client.running = 0
    run_until(20)
    client.win += 50_000
    run_until(130)
    state = resolve_seal(poller.store.load_scene(1))
    assert state.sealed and state.quiet_sec >= 90


def test_last_race_closes_when_meeting_ends_or_final_odds_vanish(tmp_path, monkeypatch):
    client, poller, run_until = _last_race(tmp_path / "a", monkeypatch)
    run_until(10)
    client.status = 6
    client.odds_ok = False
    run_until(20)
    assert resolve_seal(poller.store.load_scene(1)).sealed

    client, poller, run_until = _last_race(tmp_path / "b", monkeypatch)
    run_until(10)
    client.running = 0
    client.odds_ok = False
    run_until(1300)
    snaps = poller.store.load_scene(1)
    assert snaps[-1].lifecycle == "CLOSED"
    assert resolve_seal(snaps).sealed
