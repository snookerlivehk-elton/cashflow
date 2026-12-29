"""Late-window per-horse cumulative inflow curves (WIN + PLA, lean, bounded).

Persists downsampled chart series — not a full history warehouse.
WIN and PLA cum series are kept separately for UI comparison; horse
selection uses combined ΔWIN+ΔPLA ranking amounts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from .attribution import attribute_pla_delta, attribute_win_delta
from .combo_inflow import combo_delta
from .seal import sealed_view
from .models import OddsSnapshot, parse_fetched_at
from .ranking import PLA_SCORE_WEIGHT, combined_amount

# Default: last 45 minutes before last/post frame
DEFAULT_LATE_WINDOW_SEC = 45 * 60
DEFAULT_MAX_POINTS = 160
DEFAULT_TOP_HORSES = 6

# Min gap between kept points by distance-to-end (seconds before end → min gap)
_DENSITY_TIERS: tuple[tuple[float, float], ...] = (
    (5 * 60, 3.0),  # last 5 min: ~every 3s
    (15 * 60, 12.0),  # 5–15 min: ~12s
    (30 * 60, 30.0),  # 15–30 min: ~30s
    (float("inf"), 60.0),  # older: ~60s
)


@dataclass
class CurvePoint:
    t: str
    cum: dict[str, float]  # WIN cumulative (compat alias)
    odds: dict[str, float] = field(default_factory=dict)  # WIN odds
    lifecycle: str | None = None
    cum_pla: dict[str, float] = field(default_factory=dict)
    odds_pla: dict[str, float] = field(default_factory=dict)
    cum_combo: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "t": self.t,
            "cum": {k: round(v, 2) for k, v in self.cum.items()},
            "cum_win": {k: round(v, 2) for k, v in self.cum.items()},
            "cum_pla": {k: round(v, 2) for k, v in self.cum_pla.items()},
        }
        if self.cum_combo:
            out["cum_combo"] = {k: round(v, 2) for k, v in self.cum_combo.items()}
        if self.odds:
            out["odds"] = {k: float(v) for k, v in self.odds.items()}
        if self.odds_pla:
            out["odds_pla"] = {k: float(v) for k, v in self.odds_pla.items()}
        if self.lifecycle:
            out["lifecycle"] = self.lifecycle
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CurvePoint:
        cum = data.get("cum_win") or data.get("cum") or {}
        return cls(
            t=str(data["t"]),
            cum={str(k): float(v) for k, v in cum.items()},
            odds={str(k): float(v) for k, v in (data.get("odds") or {}).items()},
            lifecycle=data.get("lifecycle"),
            cum_combo={str(k): float(v) for k, v in (data.get("cum_combo") or {}).items()},
            cum_pla={
                str(k): float(v) for k, v in (data.get("cum_pla") or {}).items()
            },
            odds_pla={
                str(k): float(v) for k, v in (data.get("odds_pla") or {}).items()
            },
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
            "pools": ["WIN", "PLA"],
            "disclaimer": (
                "estimated cumulative ΔWIN / ΔPLA from pool + odds; "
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

    if len(kept) > max_points and max_points >= 2:
        step = (len(kept) - 1) / (max_points - 1)
        idxs = sorted({0, len(kept) - 1} | {int(round(i * step)) for i in range(max_points)})
        kept = [kept[i] for i in idxs if 0 <= i < len(kept)]
    return kept


def _apply_delta(
    cum: dict[str, float],
    delta,
) -> None:
    if delta is None:
        return
    if "field_changed" in delta.flags or "odds_lag" in delta.flags:
        return
    for h in delta.horses:
        cum[h.horse] = cum.get(h.horse, 0.0) + h.delta_investment_est


def build_late_curve(
    snapshots: list[OddsSnapshot],
    *,
    late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
    max_points: int = DEFAULT_MAX_POINTS,
    top_n: int = DEFAULT_TOP_HORSES,
    pla_weight: float = PLA_SCORE_WEIGHT,
) -> CurveSeries | None:
    """Build cumulative ΔWIN / ΔPLA series for the late window from store snapshots."""
    if len(snapshots) < 2:
        return None

    snaps, seal = sealed_view(snapshots)
    end_snap = snaps[-1]
    end_dt = parse_fetched_at(end_snap.fetched_at)
    start_dt = end_dt - timedelta(seconds=late_window_sec)
    windowed = [s for s in snaps if parse_fetched_at(s.fetched_at) >= start_dt]
    if len(windowed) < 2:
        windowed = snaps[-min(len(snaps), max(2, max_points)) :]

    cum_win: dict[str, float] = {}
    cum_pla: dict[str, float] = {}
    cum_combo: dict[str, float] = {}
    raw_points: list[CurvePoint] = []
    first = windowed[0]
    raw_points.append(
        CurvePoint(
            t=first.fetched_at,
            cum={},
            odds=dict(first.win),
            lifecycle=first.lifecycle,
            cum_pla={},
            odds_pla=dict(first.pla),
        )
    )

    for t1, t2 in zip(windowed, windowed[1:]):
        if seal.sealed and seal.anchor_at is not None and t2.fetched_at > seal.anchor_at:
            raw_points.append(
                CurvePoint(
                    t=t2.fetched_at,
                    cum=dict(cum_win),
                    odds=dict(t2.win),
                    lifecycle=t2.lifecycle,
                    cum_pla=dict(cum_pla),
                    cum_combo=dict(cum_combo),
                    odds_pla=dict(t2.pla),
                )
            )
            continue
        d_win = attribute_win_delta(t1, t2)
        d_pla = attribute_pla_delta(t1, t2)
        d_combo, _ = combo_delta(t1, t2)
        if d_win is None and d_pla is None and not d_combo:
            continue
        if d_combo and not (d_win is not None and "field_changed" in d_win.flags):
            for horse, amount in d_combo.items():
                cum_combo[horse] = cum_combo.get(horse, 0.0) + amount
        _apply_delta(cum_win, d_win)
        _apply_delta(cum_pla, d_pla)
        # Still emit a marker when only flagged frames advanced time
        if d_win is not None and (
            "field_changed" in d_win.flags or "odds_lag" in d_win.flags
        ):
            if d_pla is None or (
                "field_changed" in d_pla.flags or "odds_lag" in d_pla.flags
            ):
                raw_points.append(
                    CurvePoint(
                        t=t2.fetched_at,
                        cum=dict(cum_win),
                        odds=dict(t2.win),
                        lifecycle=t2.lifecycle,
                        cum_pla=dict(cum_pla),
                    cum_combo=dict(cum_combo),
                        odds_pla=dict(t2.pla),
                    )
                )
                continue
        raw_points.append(
            CurvePoint(
                t=t2.fetched_at,
                cum=dict(cum_win),
                odds=dict(t2.win),
                lifecycle=t2.lifecycle,
                cum_pla=dict(cum_pla),
                cum_combo=dict(cum_combo),
                odds_pla=dict(t2.pla),
            )
        )

    if len(raw_points) < 2:
        return None

    points = downsample_points(
        raw_points, end_t=end_snap.fetched_at, max_points=max_points
    )

    final_win = points[-1].cum
    final_pla = points[-1].cum_pla
    final_combo = points[-1].cum_combo
    horses_set = set(final_win) | set(final_pla) | set(final_combo)
    ranked = sorted(
        (
            (h, combined_amount(final_win.get(h, 0.0), final_pla.get(h, 0.0), pla_weight=pla_weight,
                                delta_combo=final_combo.get(h, 0.0)))
            for h in horses_set
        ),
        key=lambda x: x[1],
        reverse=True,
    )
    horses = [h for h, v in ranked if v > 0][:top_n]
    if not horses and ranked:
        horses = [h for h, _ in ranked[:top_n]]

    sealed = seal.sealed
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
    horses = set(p.cum) | set(p.cum_pla) | set(p.cum_combo)
    ranked = sorted(
        (
            (
                h,
                combined_amount(p.cum.get(h, 0.0), p.cum_pla.get(h, 0.0),
                                delta_combo=p.cum_combo.get(h, 0.0)),
                p.cum.get(h, 0.0),
                p.cum_pla.get(h, 0.0),
            )
            for h in horses
        ),
        key=lambda x: x[1],
        reverse=True,
    )
    return {
        "index": i,
        "point_count": len(series.points),
        "t": p.t,
        "lifecycle": p.lifecycle,
        "cum": {k: round(v, 2) for k, v in p.cum.items()},
        "cum_win": {k: round(v, 2) for k, v in p.cum.items()},
        "cum_pla": {k: round(v, 2) for k, v in p.cum_pla.items()},
        "odds": dict(p.odds),
        "odds_pla": dict(p.odds_pla),
        "leaderboard": [
            {
                "rank": r,
                "horse": h,
                "delta_investment_est": round(combined, 2),
                "delta_win": round(dw, 2),
                "delta_pla": round(dp, 2),
                "odds": p.odds.get(h),
            }
            for r, (h, combined, dw, dp) in enumerate(ranked[:12], start=1)
            if combined > 0
        ],
        "horses": series.horses,
    }
