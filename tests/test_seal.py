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
    client.win += 1_000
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
