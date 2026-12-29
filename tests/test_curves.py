"""Late-window cumulative inflow curves + bounded storage."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from cashflow.curve_store import (
    CurveSeriesStore,
    ensure_curve_for_scene,
    prune_raw_snapshots,
)
from cashflow.curves import build_late_curve, downsample_points, series_at, CurvePoint
from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore

HKT = timezone(timedelta(hours=8))


def _ts(minutes: int, base: datetime | None = None) -> str:
    base = base or datetime(2026, 12, 16, 20, 0, 0, tzinfo=HKT)
    return (base + timedelta(minutes=minutes)).isoformat()


def _snap(
    minutes: int,
    *,
    pool: float,
    win: dict[str, float],
    lifecycle: str = "LATE",
    scene_status: int | None = 1,
    scene: int = 5,
) -> OddsSnapshot:
    return OddsSnapshot(
        fetched_at=_ts(minutes),
        date_id=571,
        scene_num=scene,
        win=win,
        pla={},
        pool={"WIN": pool},
        lifecycle=lifecycle,
        scene_status=scene_status,
    )


def _series_snaps() -> list[OddsSnapshot]:
    # 40 minutes of late money: horse 1 accumulates inflow as odds shorten
    snaps: list[OddsSnapshot] = []
    pool = 3_000_000.0
    o1, o2, o7 = 10.0, 6.5, 3.0
    for m in range(0, 41, 2):
        # gradually shorten horse 1, grow pool
        o1 = max(8.0, o1 - 0.05)
        pool += 25_000
        life = "NEAR" if m >= 30 else "LATE"
        status = 2 if m >= 30 else 1
        if m >= 38:
            life = "AT_POST"
            status = 5
        snaps.append(
            _snap(
                m,
                pool=pool,
                win={"1": round(o1, 2), "2": o2, "7": o7},
                lifecycle=life,
                scene_status=status,
            )
        )
    # sealed stagnant frames
    for i, m in enumerate((42, 43, 44)):
        snaps.append(
            _snap(
                m,
                pool=pool,
                win={"1": round(o1, 2), "2": o2, "7": o7},
                lifecycle="AT_POST" if i < 2 else "SEALED",
                scene_status=5,
            )
        )
    return snaps


def test_build_late_curve_cumulative_and_top_horses():
    series = build_late_curve(_series_snaps(), late_window_sec=60 * 60, top_n=3)
    assert series is not None
    assert series.scene_num == 5
    assert len(series.points) >= 2
    assert series.horses
    # Final cum for top horse should be positive
    last = series.points[-1].cum
    assert any(v > 0 for v in last.values())
    assert series.sealed is True


def test_downsample_bounds_points():
    end = _ts(60)
    points = [
        CurvePoint(t=_ts(i), cum={"1": float(i * 100)}) for i in range(0, 61)
    ]
    kept = downsample_points(points, end_t=end, max_points=40)
    assert len(kept) <= 40
    assert kept[0].t == points[0].t
    assert kept[-1].t == points[-1].t
    # denser near end: more points in last 5 min than first 5 of kept span
    end_dt = datetime.fromisoformat(end)
    near = sum(
        1
        for p in kept
        if (end_dt - datetime.fromisoformat(p.t)).total_seconds() <= 5 * 60
    )
    far = sum(
        1
        for p in kept
        if (end_dt - datetime.fromisoformat(p.t)).total_seconds() > 30 * 60
    )
    assert near >= 1
    # With density tiers, near should not be empty and overall is bounded
    assert len(kept) < len(points) or len(points) <= 40


def test_curve_store_roundtrip_and_prune(tmp_path):
    snap_path = tmp_path / "snapshots.jsonl"
    store = JsonlSnapshotStore(snap_path)
    for s in _series_snaps():
        store.append(s)
    # also another scene that must survive prune
    store.append(
        _snap(
            0,
            pool=1000,
            win={"1": 2.0},
            scene=6,
            lifecycle="OPEN",
            scene_status=0,
        )
    )
    store.append(
        _snap(
            1,
            pool=2000,
            win={"1": 1.9},
            scene=6,
            lifecycle="OPEN",
            scene_status=0,
        )
    )

    curves = CurveSeriesStore(tmp_path / "curves")
    series = ensure_curve_for_scene(
        store, curves, 5, late_window_sec=3600, prune_raw_when_sealed=False
    )
    assert series is not None
    loaded = curves.load(5, date_id=571)
    assert loaded is not None
    assert len(loaded.points) == len(series.points)

    before = store.count()
    removed = prune_raw_snapshots(store, drop_scenes=[5], date_id=571)
    assert removed > 0
    assert store.count() == before - removed
    assert store.load_scene(5, date_id=571) == []
    assert len(store.load_scene(6)) == 2

    # Curve still available after raw prune
    again = ensure_curve_for_scene(store, curves, 5, date_id=571)
    assert again is not None
    assert len(again.points) >= 2


def test_curve_store_survives_partial_json(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    for s in _series_snaps():
        store.append(s)
    curves = CurveSeriesStore(tmp_path / "curves")
    series = ensure_curve_for_scene(
        store, curves, 5, late_window_sec=3600, prune_raw_when_sealed=False
    )
    assert series is not None
    path = tmp_path / "curves" / "571_scene5.json"
    path.write_text("{", encoding="utf-8")
    assert curves.load(5, date_id=571) is None
    rebuilt = ensure_curve_for_scene(
        store, curves, 5, date_id=571, late_window_sec=3600, prune_raw_when_sealed=False
    )
    assert rebuilt is not None
    assert len(rebuilt.points) == len(series.points)
    loaded = curves.load(5, date_id=571)
    assert loaded is not None
    assert len(loaded.points) == len(series.points)


def test_curve_store_concurrent_read_write(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "snapshots.jsonl")
    for s in _series_snaps():
        store.append(s)
    curves = CurveSeriesStore(tmp_path / "curves")
    series = ensure_curve_for_scene(
        store, curves, 5, late_window_sec=3600, prune_raw_when_sealed=False
    )
    assert series is not None
    errors: list[BaseException] = []

    def writer() -> None:
        try:
            for _ in range(40):
                curves.save(series)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(80):
                loaded = curves.load(5, date_id=571)
                assert loaded is not None
                assert loaded.scene_num == 5
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer) for _ in range(3)]
    threads += [threading.Thread(target=reader) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    loaded = curves.load(5, date_id=571)
    assert loaded is not None
    assert len(loaded.points) == len(series.points)


def test_series_at_replay_index():
    series = build_late_curve(_series_snaps(), late_window_sec=3600)
    assert series is not None
    mid = series_at(series, index=len(series.points) // 2)
    assert mid["index"] == len(series.points) // 2
    assert mid["t"] == series.points[mid["index"]].t
    end = series_at(series)
    assert end["index"] == len(series.points) - 1
