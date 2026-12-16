"""~10 race-day retention for snapshots + curve/checkpoint JSON."""

from __future__ import annotations

from cashflow.curve_store import CurveSeriesStore
from cashflow.curves import CurveSeries, CurvePoint
from cashflow.models import OddsSnapshot
from cashflow.retention import (
    DEFAULT_RETENTION_RACE_DAYS,
    apply_retention,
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
    assert date_ids_to_keep(range(560, 575), keep_race_days=10) == list(
        range(565, 575)
    )
    assert DEFAULT_RETENTION_RACE_DAYS == 10


def test_apply_retention_prunes_old_snapshots_and_json(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    curves = CurveSeriesStore(tmp_path / "curves")
    cp_dir = tmp_path / "checkpoints"
    cp_dir.mkdir()

    for did in range(560, 575):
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

    assert list_date_ids(store) == list(range(560, 575))
    report = apply_retention(
        store,
        curve_dir=curves.directory,
        checkpoint_dir=cp_dir,
        keep_race_days=10,
    )
    assert report.kept_date_ids == list(range(565, 575))
    assert report.dropped_date_ids == list(range(560, 565))
    assert report.snapshots_removed == 10  # 5 days × 2 scenes
    assert store.load_scene(1, date_id=560) == []
    assert len(store.load_scene(1, date_id=574)) == 1
    assert curves.load(1, date_id=560) is None
    assert curves.load(1, date_id=574) is not None
    assert not (cp_dir / "560_scene1.json").exists()
    assert (cp_dir / "574_scene1.json").exists()
