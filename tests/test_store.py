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
