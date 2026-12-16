"""Late-window per-horse cumulative inflow curves (lean, bounded).

Persists downsampled chart series only — not a full history warehouse.
Reuse attribution deltas from adjacent snapshots; denser sampling near post.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from .attribution import attribute_win_delta
from .leaderboard import looks_sealed
from .models import OddsSnapshot, parse_fetched_at

# Default: last 45 minutes before last/post frame
DEFAULT_LATE_WINDOW_SEC = 45 * 60
DEFAULT_MAX_POINTS = 160
DEFAULT_TOP_HORSES = 6

# Min gap between kept points by distance-to-end (seconds before end → min gap)
# Denser near post; coarser farther out.
_DENSITY_TIERS: tuple[tuple[float, float], ...] = (
    (5 * 60, 3.0),  # last 5 min: ~every 3s
    (15 * 60, 12.0),  # 5–15 min: ~12s
    (30 * 60, 30.0),  # 15–30 min: ~30s
    (float("inf"), 60.0),  # older: ~60s
)


@dataclass
class CurvePoint:
    t: str
    cum: dict[str, float]
    odds: dict[str, float] = field(default_factory=dict)
    lifecycle: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "t": self.t,
            "cum": {k: round(v, 2) for k, v in self.cum.items()},
        }
        if self.odds:
            out["odds"] = {k: float(v) for k, v in self.odds.items()}
        if self.lifecycle:
            out["lifecycle"] = self.lifecycle
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CurvePoint:
        return cls(
            t=str(data["t"]),
            cum={str(k): float(v) for k, v in (data.get("cum") or {}).items()},
            odds={str(k): float(v) for k, v in (data.get("odds") or {}).items()},
            lifecycle=data.get("lifecycle"),
        )


@dataclass
class CurveSeries:
    scene_num: int
    date_id: int | None
    window_start: str
    window_end: str
    horses: list[str]
    points: list[CurvePoint]
    sealed: bool = False
    source_snapshots: int = 0
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC

    def to_dict(self) -> dict[str, Any]:
        return {
            "scene_num": self.scene_num,
            "date_id": self.date_id,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "horses": list(self.horses),
            "points": [p.to_dict() for p in self.points],
            "sealed": self.sealed,
            "source_snapshots": self.source_snapshots,
            "late_window_sec": self.late_window_sec,
            "point_count": len(self.points),
            "disclaimer": (
                "estimated cumulative ΔI from pool + odds; "
                "late-window downsampled series — not official per-horse investment"
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CurveSeries:
        return cls(
            scene_num=int(data["scene_num"]),
            date_id=data.get("date_id"),
            window_start=str(data["window_start"]),
            window_end=str(data["window_end"]),
            horses=[str(h) for h in (data.get("horses") or [])],
            points=[CurvePoint.from_dict(p) for p in (data.get("points") or [])],
            sealed=bool(data.get("sealed")),
            source_snapshots=int(data.get("source_snapshots") or 0),
            late_window_sec=float(
                data.get("late_window_sec") or DEFAULT_LATE_WINDOW_SEC
            ),
        )


def _min_gap_for_offset(sec_before_end: float) -> float:
    for horizon, gap in _DENSITY_TIERS:
        if sec_before_end <= horizon:
            return gap
    return _DENSITY_TIERS[-1][1]


def downsample_points(
    points: list[CurvePoint],
    *,
    end_t: str,
    max_points: int = DEFAULT_MAX_POINTS,
) -> list[CurvePoint]:
    """Keep denser samples near end; always keep first and last."""
    if len(points) <= 2:
        return list(points)
    end_dt = parse_fetched_at(end_t)
    kept: list[CurvePoint] = [points[0]]
    last_kept_dt = parse_fetched_at(points[0].t)

    for p in points[1:-1]:
        pdt = parse_fetched_at(p.t)
        before = (end_dt - pdt).total_seconds()
        gap = _min_gap_for_offset(max(0.0, before))
        if (pdt - last_kept_dt).total_seconds() >= gap:
            kept.append(p)
            last_kept_dt = pdt

    if kept[-1].t != points[-1].t:
        kept.append(points[-1])

    # If still over budget, thin evenly while preserving ends
    if len(kept) > max_points and max_points >= 2:
        step = (len(kept) - 1) / (max_points - 1)
        idxs = sorted({0, len(kept) - 1} | {int(round(i * step)) for i in range(max_points)})
        kept = [kept[i] for i in idxs if 0 <= i < len(kept)]
    return kept


def build_late_curve(
    snapshots: list[OddsSnapshot],
    *,
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
    max_points: int = DEFAULT_MAX_POINTS,
    top_n: int = DEFAULT_TOP_HORSES,
) -> CurveSeries | None:
    """Build cumulative ΔI series for the late window from store snapshots."""
    if len(snapshots) < 2:
        return None

    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    end_snap = snaps[-1]
    end_dt = parse_fetched_at(end_snap.fetched_at)
    start_dt = end_dt - timedelta(seconds=late_window_sec)
    windowed = [s for s in snaps if parse_fetched_at(s.fetched_at) >= start_dt]
    if len(windowed) < 2:
        windowed = snaps[-min(len(snaps), max(2, max_points)) :]

    # Running cumulative from attribution deltas (skip sealed/closed pairs)
    cum: dict[str, float] = {}
    raw_points: list[CurvePoint] = []
    # Seed at first frame with zero cum + odds
    first = windowed[0]
    raw_points.append(
        CurvePoint(
            t=first.fetched_at,
            cum={},
            odds=dict(first.win),
            lifecycle=first.lifecycle,
        )
    )

    for t1, t2 in zip(windowed, windowed[1:]):
        if t2.lifecycle in {"SEALED", "CLOSED"}:
            # Freeze: still record end odds/lifecycle without adding ΔI
            raw_points.append(
                CurvePoint(
                    t=t2.fetched_at,
                    cum=dict(cum),
                    odds=dict(t2.win),
                    lifecycle=t2.lifecycle,
                )
            )
            continue
        d = attribute_win_delta(t1, t2)
        if d is None:
            continue
        if "field_changed" in d.flags or "odds_lag" in d.flags:
            # Still advance time marker without adding unreliable ΔI
            raw_points.append(
                CurvePoint(
                    t=t2.fetched_at,
                    cum=dict(cum),
                    odds=dict(t2.win),
                    lifecycle=t2.lifecycle,
                )
            )
            continue
        for h in d.horses:
            cum[h.horse] = cum.get(h.horse, 0.0) + h.delta_investment_est
        raw_points.append(
            CurvePoint(
                t=t2.fetched_at,
                cum=dict(cum),
                odds=dict(t2.win),
                lifecycle=t2.lifecycle,
            )
        )

    if len(raw_points) < 2:
        return None

    points = downsample_points(
        raw_points, end_t=end_snap.fetched_at, max_points=max_points
    )

    # Top horses by final positive cumulative inflow
    final = points[-1].cum
    ranked = sorted(
        ((h, v) for h, v in final.items() if v > 0),
        key=lambda x: x[1],
        reverse=True,
    )
    horses = [h for h, _ in ranked[:top_n]]
    if not horses and final:
        # Fall back to largest |cum| so chart is never empty when data exists
        horses = [
            h
            for h, _ in sorted(final.items(), key=lambda x: abs(x[1]), reverse=True)[
                :top_n
            ]
        ]

    # Trim cum/odds on points to tracked horses (+ keep full cum for replay scrub)
    # Keep full cum dicts — they're small (≤14 horses). horses list drives chart series.

    sealed = looks_sealed(snaps) or end_snap.lifecycle in {"SEALED", "CLOSED"}
    return CurveSeries(
        scene_num=end_snap.scene_num,
        date_id=end_snap.date_id,
        window_start=points[0].t,
        window_end=points[-1].t,
        horses=horses,
        points=points,
        sealed=sealed,
        source_snapshots=len(windowed),
        late_window_sec=late_window_sec,
    )


def series_at(
    series: CurveSeries, *, at: str | None = None, index: int | None = None
) -> dict[str, Any]:
    """Slice series for post-race replay scrub (by timestamp or point index)."""
    if not series.points:
        return {"index": None, "point": None, "horses": series.horses}
    if index is not None:
        i = max(0, min(int(index), len(series.points) - 1))
    elif at:
        target = parse_fetched_at(at)
        i = 0
        for j, p in enumerate(series.points):
            if parse_fetched_at(p.t) <= target:
                i = j
            else:
                break
    else:
        i = len(series.points) - 1
    p = series.points[i]
    ranked = sorted(p.cum.items(), key=lambda x: x[1], reverse=True)
    return {
        "index": i,
        "point_count": len(series.points),
        "t": p.t,
        "lifecycle": p.lifecycle,
        "cum": {k: round(v, 2) for k, v in p.cum.items()},
        "odds": dict(p.odds),
        "leaderboard": [
            {
                "rank": r,
                "horse": h,
                "delta_investment_est": round(v, 2),
                "odds": p.odds.get(h),
            }
            for r, (h, v) in enumerate(ranked[:12], start=1)
            if v > 0
        ],
        "horses": series.horses,
    }
