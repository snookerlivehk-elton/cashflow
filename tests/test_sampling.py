"""Fixed time buckets for 累計名次指數 and 突發流入指數."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from conftest import seal_tail

from cashflow.anomalies import build_anomaly_boards
from cashflow.models import OddsSnapshot, parse_fetched_at
from cashflow.parse import HKT
from cashflow.rank_points import build_interval_rank_points
from cashflow.sampling import sample_grid, scene_post_time

POST = datetime(2026, 12, 29, 18, 40, tzinfo=HKT)


def _snap(minutes_before, i, *, post=True, **kw):
    ts = POST - timedelta(minutes=minutes_before)
    fav = str(i % 3 + 1)
    win = {h: (2.5 if h == fav else 6.0) for h in ("1", "2", "3")}
    return OddsSnapshot(
        fetched_at=ts.isoformat(),
        date_id=575,
        scene_num=1,
        win=win,
        pla={h: v / 2 for h, v in win.items()},
        pool={"WIN": 2_000_000 + i * 400_000, "PLA": 1_000_000 + i * 200_000},
        lifecycle=kw.get("lifecycle", "OPEN"),
        scene_status=kw.get("status", 0),
        time_bar=kw.get("time_bar", {}),
        raw_meta={"post_time": POST.isoformat()} if post else {},
    )


def _series():
    minutes = [m / 2 for m in range(300, 0, -1)]
    snaps = [_snap(m, i) for i, m in enumerate(minutes)]
    snaps[-1] = replace(snaps[-1], lifecycle="AT_POST", scene_status=5)
    return seal_tail(snaps)


def test_bucket_sizes_follow_time_to_post():
    snaps = _series()
    grid = sample_grid(snaps)
    sizes = {}
    for point in grid.points:
        before = (POST - parse_fetched_at(snaps[point.index].fetched_at)).total_seconds() / 60
        key = "far" if before > 120 else "mid" if before > 30 else "late"
        sizes.setdefault(key, set()).add(point.bucket_sec)
        assert point.bucket_end % point.bucket_sec == 0
    assert sizes == {"far": {300}, "mid": {120}, "late": {30}}
    assert grid.points[-1].index == grid.end


def test_open_bucket_is_not_scored():
    snaps = [_snap(10, 0), _snap(9.9, 1), _snap(9.4, 2)]
    grid = sample_grid(snaps)
    assert [p.index for p in grid.points] == [1]


def test_unknown_post_time_uses_five_minute_buckets():
    snaps = [_snap(100 - i, i, post=False) for i in range(20)]
    assert scene_post_time(snaps) is None
    assert {p.bucket_sec for p in sample_grid(snaps).points} == {300}


def test_post_time_falls_back_to_time_bar():
    snaps = [_snap(30, 0, post=False, time_bar={"30": 1})]
    assert scene_post_time(snaps) == POST


def test_grid_starts_at_baseline():
    early = replace(_snap(60, 0), pool={"WIN": 1_000.0, "PLA": 500.0})
    snaps = [early, _snap(50, 1), _snap(40, 2)]
    assert sample_grid(snaps).start == 1


def test_duplicate_frames_do_not_change_scores():
    snaps = _series()
    doubled = []
    for snap in snaps[:-2]:
        ts = parse_fetched_at(snap.fetched_at) + timedelta(seconds=5)
        doubled += [snap, replace(snap, fetched_at=ts.isoformat())]
    doubled = doubled[:-1] + snaps[-2:]

    def points(rows):
        return {r["horse"]: r["points"] for r in build_interval_rank_points(rows)["leaderboard"]}

    def bursts(rows):
        return {r["horse"]: r["event_count"] for r in build_anomaly_boards(rows)["count_board"]}

    assert sum(points(snaps).values()) > 0
    assert points(doubled) == points(snaps)
    assert bursts(snaps)
    assert bursts(doubled) == bursts(snaps)
