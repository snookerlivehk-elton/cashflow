from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore


def test_jsonl_roundtrip(tmp_path):
    path = tmp_path / "snaps.jsonl"
    store = JsonlSnapshotStore(path)
    a = OddsSnapshot(
        fetched_at="2026-12-16T20:00:00+08:00",
        date_id=571,
        scene_num=5,
        win={"1": 9.9},
        pla={},
        pool={"WIN": 1000},
        lifecycle="LATE",
    )
    b = OddsSnapshot(
        fetched_at="2026-12-16T20:00:10+08:00",
        date_id=571,
        scene_num=5,
        win={"1": 9.8},
        pla={},
        pool={"WIN": 2000},
        lifecycle="LATE",
    )
    store.append(a)
    store.append(b)
    loaded = store.load_scene(5, date_id=571)
    assert len(loaded) == 2
    assert loaded[1].win["1"] == 9.8
    assert store.count() == 2
    assert store.latest_date_id() == 571


def test_load_scene_reuses_index_until_file_grows(tmp_path, monkeypatch):
    path = tmp_path / "snaps.jsonl"
    store = JsonlSnapshotStore(path)
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:00:00+08:00",
            date_id=571,
            scene_num=1,
            win={"1": 9.9},
            pla={},
            pool={"WIN": 1000},
            lifecycle="OPEN",
        )
    )
    assert len(store.load_scene(1)) == 1

    import cashflow.store as store_mod

    calls = {"n": 0}
    orig = store_mod.json.loads

    def wrapped(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(store_mod.json, "loads", wrapped)
    assert len(store.load_scene(1)) == 1
    assert calls["n"] == 0

    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:00:10+08:00",
            date_id=571,
            scene_num=1,
            win={"1": 9.8},
            pla={},
            pool={"WIN": 2000},
            lifecycle="OPEN",
        )
    )
    assert len(store.load_scene(1)) == 2
    assert calls["n"] == 0


def test_append_to_existing_file_keeps_prior_rows(tmp_path):
    path = tmp_path / "existing.jsonl"
    first = JsonlSnapshotStore(path)
    first.append(
        OddsSnapshot(
            fetched_at="2026-12-20T13:00:00+08:00",
            date_id=572,
            scene_num=2,
            win={"1": 9.9, "14": 40.0},
            pla={},
            pool={"WIN": 1000},
            lifecycle="SEALED",
        )
    )
    second = JsonlSnapshotStore(path)
    second.append(
        OddsSnapshot(
            fetched_at="2026-12-23T18:00:00+08:00",
            date_id=573,
            scene_num=2,
            win={"1": 3.0, "12": 3.0},
            pla={},
            pool={"WIN": 2000},
            lifecycle="OPEN",
        )
    )
    assert second.count() == 2
    assert second.latest_date_id() == 573
    assert len(second.load_scene(2, date_id=572)) == 1
    assert len(second.load_scene(2, date_id=573)) == 1
