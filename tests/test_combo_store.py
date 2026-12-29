"""連贏 and 位置Q combination odds storage."""

from __future__ import annotations

import copy
import json
from datetime import datetime

from test_poller import FakeClient

from cashflow.cli import main
from cashflow.combo_store import ComboStore, combo_record, default_combo_dir
from cashflow.parse import HKT, parse_odds_response
from cashflow.poller import Poller, PollerConfig
from cashflow.retention import apply_retention
from cashflow.store import JsonlSnapshotStore


def _sample(fixtures_dir):
    return json.loads((fixtures_dir / "j18-combo-odds-575-scene1.json").read_text(encoding="utf-8"))


def _poller(tmp_path, fixtures_dir, sample, **cfg):
    client = FakeClient(fixtures_dir, date_id=575)
    rank = copy.deepcopy(sample["rank"])
    rank["data"]["scene_status"] = 2
    rank["data"]["time_bar"] = {k: 0 for k in rank["data"]["time_bar"]}
    client.rank = rank
    client.odds = sample["odds"]
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    poller = Poller(
        client, store, PollerConfig(scenes=[1], global_min_interval=0.0, **cfg),
        sleep_fn=lambda _s: None, clock=lambda: 1000.0,
        wall_clock=lambda: datetime(2026, 12, 29, 18, 30, tzinfo=HKT),
    )
    return poller, store


def test_poll_writes_and_reads_combinations(tmp_path, fixtures_dir, capsys):
    sample = _sample(fixtures_dir)
    poller, store = _poller(tmp_path, fixtures_dir, sample)
    written = poller.poll_once()
    assert len(written) == 1
    snap = written[0]
    rows = ComboStore(default_combo_dir(store.path)).load_scene(575, 1)
    assert len(rows) == 1
    row = rows[0]
    assert row["fetched_at"] == snap.fetched_at
    assert row["pool"] == {"QIN": snap.pool["QIN"], "QPL": snap.pool["QPL"]}
    assert len(row["qin"]) == 66 and len(row["qpl"]) == 66
    assert row["qin"]["1_2"] == float(sample["rank"]["data"]["qin_list"]["1_2"]["value"])
    assert "qin" not in json.loads(store.path.read_text(encoding="utf-8"))
    assert main(["combos", "--store", str(store.path), "--date-id", "575", "--scene", "1"]) == 0
    assert "rows=1" in capsys.readouterr().out


def test_dry_run_and_failures_do_not_break_polling(tmp_path, fixtures_dir, monkeypatch):
    sample = _sample(fixtures_dir)
    poller, store = _poller(tmp_path, fixtures_dir, sample, dry_run=True)
    poller.poll_once()
    assert not default_combo_dir(store.path).exists()
    poller, store = _poller(tmp_path, fixtures_dir, sample)
    monkeypatch.setattr(poller.combos, "append", lambda row: (_ for _ in ()).throw(OSError("full")))
    assert len(poller.poll_once()) == 1


def test_record_parsing(fixtures_dir):
    sample = _sample(fixtures_dir)
    snap = parse_odds_response(sample["odds"], scene_num=1)
    rank = copy.deepcopy(sample["rank"])
    rank["data"]["qin_list"]["1_2"]["value"] = "退"
    row = combo_record(rank, snap)
    assert row["qin_other"] == {"1_2": "退"} and "1_2" not in row["qin"]
    rank["data"]["date_id"] = 574
    assert combo_record(rank, snap) is None
    assert combo_record({"data": {}}, snap) is None


def test_retention_compresses_old_combinations(tmp_path, fixtures_dir):
    from dataclasses import replace

    sample = _sample(fixtures_dir)
    snap = parse_odds_response(sample["odds"], scene_num=1)
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.extend([snap, replace(snap, date_id=576)])
    combos = ComboStore(default_combo_dir(store.path))
    row = combo_record(sample["rank"], snap)
    combos.append(row)
    apply_retention(store, keep_race_days=1)
    assert not combos.path_for(575, 1).exists()
    assert combos.load_scene(575, 1) == [row]
    assert combos.list_scenes() == [(575, 1)]
