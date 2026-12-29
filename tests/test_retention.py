"""~15 race-day retention for snapshots and curves; long-term records."""

from __future__ import annotations

from cashflow.curve_store import CurveSeriesStore
from cashflow.curves import CurveSeries, CurvePoint
from cashflow.models import OddsSnapshot
from cashflow.retention import (
    DEFAULT_RETENTION_RACE_DAYS,
    apply_retention,
    archive_path,
    load_archived_day,
    date_ids_to_keep,
    list_date_ids,
)
from cashflow.store import JsonlSnapshotStore


def _snap(date_id: int, scene: int = 1, pool: float = 1000.0) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=f"2026-01-{date_id % 28 + 1:02d}T12:00:00+08:00",
        date_id=date_id,
        scene_num=scene,
        win={"1": 2.0},
        pla={"1": 1.5},
        pool={"WIN": pool, "PLA": pool * 0.6},
        lifecycle="LATE",
    )


def test_date_ids_to_keep_newest():
    assert date_ids_to_keep(range(560, 580), keep_race_days=15) == list(
        range(565, 580)
    )
    assert DEFAULT_RETENTION_RACE_DAYS == 15


def test_apply_retention_prunes_old_snapshots_and_json(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    curves = CurveSeriesStore(tmp_path / "curves")
    cp_dir = tmp_path / "checkpoints"
    cp_dir.mkdir()

    for did in range(560, 580):
        store.append(_snap(did))
        store.append(_snap(did, scene=2, pool=2000))
        series = CurveSeries(
            scene_num=1,
            date_id=did,
            window_start="t0",
            window_end="t1",
            horses=["1"],
            points=[
                CurvePoint(t="t0", cum={"1": 0.0}, cum_pla={"1": 0.0}),
                CurvePoint(t="t1", cum={"1": 100.0}, cum_pla={"1": 40.0}),
            ],
        )
        curves.save(series)
        (cp_dir / f"{did}_scene1.json").write_text(
            '{"scene_num":1,"date_id":%s,"frames":[]}\n' % did, encoding="utf-8"
        )

    assert list_date_ids(store) == list(range(560, 580))
    report = apply_retention(
        store,
        curve_dir=curves.directory,
        keep_race_days=15,
    )
    assert report.kept_date_ids == list(range(565, 580))
    assert report.dropped_date_ids == list(range(560, 565))
    assert report.snapshots_removed == 10  # 5 days × 2 scenes
    assert store.load_scene(1, date_id=560) == []
    assert len(store.load_scene(1, date_id=579)) == 1
    assert curves.load(1, date_id=560) is None
    assert curves.load(1, date_id=579) is not None
    assert (cp_dir / "560_scene1.json").exists()
    assert report.archived_date_ids == list(range(560, 565))
    assert sorted(load_archived_day(store.path, 560)) == [1, 2]
    assert (cp_dir / "579_scene1.json").exists()


def test_failed_archive_keeps_raw_snapshots(tmp_path, monkeypatch):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    for did in (1, 2):
        store.append(_snap(did))

    def boom(*_args):
        raise OSError("disk full")

    monkeypatch.setattr("cashflow.retention.archive_snapshots", boom)
    report = apply_retention(store, keep_race_days=1)
    assert report.archive_errors == {1: "disk full"}
    assert report.dropped_date_ids == []
    assert len(store.load_scene(1, date_id=1)) == 1


def test_prune_raw_snapshots_merges_into_archive(tmp_path):
    from cashflow.curve_store import prune_raw_snapshots

    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    store.append(_snap(7, scene=1))
    store.append(_snap(7, scene=2))
    store.append(_snap(8))
    assert prune_raw_snapshots(store, drop_scenes=[1], date_id=7) == 1
    apply_retention(store, keep_race_days=1)
    assert archive_path(store.path, 7).is_file()
    assert sorted(load_archived_day(store.path, 7)) == [1, 2]
