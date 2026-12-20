"""Late-window checkpoint leaderboard frames (separate from continuous curves).

Per scene, store ranking boards at fixed offsets before post:
T-30, T-15, T-10, T-5, T-4, T-3, T-2, T-1 (minutes) and SEALED.

Never mark a frame as missed — if the poller did not hit the exact second,
pick the nearest sample (or interpolate straddling neighbors). Tolerances
document sample quality; they do not gate emission.

Curves keep continuous density downsample; checkpoints are a small parallel
JSON product on the same post-time axis.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .attribution import attribute_pla_delta, attribute_win_delta
from .leaderboard import looks_sealed
from .models import OddsSnapshot, parse_fetched_at
from .ranking import (
    PLA_SCORE_WEIGHT,
    clip_ranked,
    combined_amount,
    horse_sort_key,
    horses_with_usable_odds,
    ranking_sort_key,
    score_horse,
)

# Minute offsets before post (negative of minutes-to-post)
CHECKPOINT_OFFSETS_MIN: tuple[int, ...] = (30, 15, 10, 5, 4, 3, 2, 1)
SEALED_LABEL = "SEALED"

# Soft quality windows (seconds). Outside still emits nearest — never "missed".
TOLERANCE_SEC: dict[str, float] = {
    "T-30": 60.0,
    "T-15": 60.0,
    "T-10": 45.0,
    "T-5": 30.0,
    "T-4": 25.0,
    "T-3": 20.0,
    "T-2": 15.0,
    "T-1": 15.0,
    SEALED_LABEL: 30.0,
}

DEFAULT_TOP_N = None  # full field; a positive cap is CLI-only
DEFAULT_MIN_ABS_DELTA_I = 1.0  # unused for inclusion; kept for call-site compatibility


@dataclass
class CheckpointHorse:
    rank: int
    horse: str
    delta_investment_est: float | None  # combined ΔWIN + w·ΔPLA
    share_of_delta_pool: float | None
    odds: float | None
    confidence: str
    odds_t0: float | None = None  # WIN odds at late-window start (optional)
    delta_win: float | None = None
    delta_pla: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "horse": self.horse,
            "delta_investment_est": (
                None
                if self.delta_investment_est is None
                else round(self.delta_investment_est, 2)
            ),
            "delta_win": (
                None if self.delta_win is None else round(self.delta_win, 2)
            ),
            "delta_pla": (
                None if self.delta_pla is None else round(self.delta_pla, 2)
            ),
            "share_of_delta_pool": (
                None
                if self.share_of_delta_pool is None
                else round(self.share_of_delta_pool, 4)
            ),
            "odds": self.odds,
            "odds_t0": self.odds_t0,
            "confidence": self.confidence,
        }


@dataclass
class CheckpointFrame:
    label: str
    t: str
    target_t: str
    offset_sec: float
    sample_method: str  # nearest | interpolate
    within_tolerance: bool
    tolerance_sec: float
    lifecycle: str | None
    delta_pool: float
    leaderboard: list[CheckpointHorse]
    flags: list[str] = field(default_factory=list)
    source_index: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "t": self.t,
            "target_t": self.target_t,
            "offset_sec": round(self.offset_sec, 2),
            "sample_method": self.sample_method,
            "within_tolerance": self.within_tolerance,
            "tolerance_sec": self.tolerance_sec,
            "lifecycle": self.lifecycle,
            "delta_pool": round(self.delta_pool, 2),
            "flags": list(self.flags),
            "source_index": self.source_index,
            "leaderboard": [h.to_dict() for h in self.leaderboard],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CheckpointFrame:
        board = []
        for row in data.get("leaderboard") or []:
            board.append(
                CheckpointHorse(
                    rank=int(row["rank"]),
                    horse=str(row["horse"]),
                    delta_investment_est=(
                        None
                        if row.get("delta_investment_est") is None
                        else float(row["delta_investment_est"])
                    ),
                    share_of_delta_pool=(
                        None
                        if row.get("share_of_delta_pool") is None
                        else float(row["share_of_delta_pool"])
                    ),
                    odds=None if row.get("odds") is None else float(row["odds"]),
                    confidence=str(row.get("confidence") or "ok"),
                    odds_t0=(
                        None if row.get("odds_t0") is None else float(row["odds_t0"])
                    ),
                    delta_win=(
                        None
                        if row.get("delta_win") is None
                        else float(row["delta_win"])
                    ),
                    delta_pla=(
                        None
                        if row.get("delta_pla") is None
                        else float(row["delta_pla"])
                    ),
                )
            )
        return cls(
            label=str(data["label"]),
            t=str(data["t"]),
            target_t=str(data.get("target_t") or data["t"]),
            offset_sec=float(data.get("offset_sec") or 0.0),
            sample_method=str(data.get("sample_method") or "nearest"),
            within_tolerance=bool(data.get("within_tolerance", True)),
            tolerance_sec=float(data.get("tolerance_sec") or 0.0),
            lifecycle=data.get("lifecycle"),
            delta_pool=float(data.get("delta_pool") or 0.0),
            leaderboard=board,
            flags=list(data.get("flags") or []),
            source_index=data.get("source_index"),
        )


@dataclass
class CheckpointBoard:
    scene_num: int
    date_id: int | None
    post_time: str
    anchor: str  # sealed | last_snapshot
    late_window_start: str
    frames: list[CheckpointFrame]
    sealed: bool = False
    source_snapshots: int = 0
    tolerance_sec: dict[str, float] = field(default_factory=lambda: dict(TOLERANCE_SEC))

    def to_dict(self) -> dict[str, Any]:
        return {
            "scene_num": self.scene_num,
            "date_id": self.date_id,
            "post_time": self.post_time,
            "anchor": self.anchor,
            "late_window_start": self.late_window_start,
            "sealed": self.sealed,
            "source_snapshots": self.source_snapshots,
            "tolerance_sec": dict(self.tolerance_sec),
            "labels": [f.label for f in self.frames],
            "frames": [f.to_dict() for f in self.frames],
            "disclaimer": (
                "checkpoint ranking boards from nearest/interpolated samples; "
                "never marked missed — estimated ΔI, not official per-horse investment"
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CheckpointBoard:
        tol = data.get("tolerance_sec") or TOLERANCE_SEC
        return cls(
            scene_num=int(data["scene_num"]),
            date_id=data.get("date_id"),
            post_time=str(data["post_time"]),
            anchor=str(data.get("anchor") or "last_snapshot"),
            late_window_start=str(data.get("late_window_start") or data["post_time"]),
            frames=[CheckpointFrame.from_dict(f) for f in (data.get("frames") or [])],
            sealed=bool(data.get("sealed")),
            source_snapshots=int(data.get("source_snapshots") or 0),
            tolerance_sec={str(k): float(v) for k, v in tol.items()},
        )


@dataclass
class _CumPoint:
    """Internal cumulative series at every attributable snapshot (not downsampled)."""

    t: str
    dt: datetime
    cum: dict[str, float]  # combined amounts for ranking
    odds: dict[str, float]  # WIN odds
    lifecycle: str | None
    pool_win: float
    snap_index: int
    flags: list[str]
    cum_win: dict[str, float] = field(default_factory=dict)
    cum_pla: dict[str, float] = field(default_factory=dict)
    pool_pla: float = 0.0
    odds_pla: dict[str, float] = field(default_factory=dict)


def _label_for_offset(minutes: int) -> str:
    return f"T-{int(minutes)}"


def resolve_post_time(snapshots: list[OddsSnapshot]) -> tuple[datetime, str, str]:
    """Return (post_dt, post_iso, anchor).

    Prefer first SEALED/CLOSED frame after at_post; else first looks_sealed moment;
    else last snapshot.
    """
    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    for i, s in enumerate(snaps):
        if s.lifecycle in {"SEALED", "CLOSED"}:
            return parse_fetched_at(s.fetched_at), s.fetched_at, "sealed"
    # Detect sealed via stagnant rule — use last frame in the stagnant window
    if looks_sealed(snaps):
        # Approximate sealed onset: last snapshot
        last = snaps[-1]
        return parse_fetched_at(last.fetched_at), last.fetched_at, "sealed"
    last = snaps[-1]
    return parse_fetched_at(last.fetched_at), last.fetched_at, "last_snapshot"


def _combined_cum(
    cum_win: dict[str, float],
    cum_pla: dict[str, float],
    *,
    pla_weight: float = PLA_SCORE_WEIGHT,
) -> dict[str, float]:
    horses = set(cum_win) | set(cum_pla)
    return {
        h: combined_amount(
            cum_win.get(h, 0.0), cum_pla.get(h, 0.0), pla_weight=pla_weight
        )
        for h in horses
    }


def build_cumulative_series(
    snapshots: list[OddsSnapshot],
    *,
    pla_weight: float = PLA_SCORE_WEIGHT,
) -> list[_CumPoint]:
    """Full-resolution cumulative ΔWIN/ΔPLA along snapshots (no density downsample)."""
    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    if not snaps:
        return []

    cum_win: dict[str, float] = {}
    cum_pla: dict[str, float] = {}
    points: list[_CumPoint] = [
        _CumPoint(
            t=snaps[0].fetched_at,
            dt=parse_fetched_at(snaps[0].fetched_at),
            cum={},
            odds=dict(snaps[0].win),
            lifecycle=snaps[0].lifecycle,
            pool_win=snaps[0].pool_win,
            snap_index=0,
            flags=[],
            cum_win={},
            cum_pla={},
            pool_pla=snaps[0].pool_pla,
            odds_pla=dict(snaps[0].pla),
        )
    ]

    for i, (t1, t2) in enumerate(zip(snaps, snaps[1:]), start=1):
        if t2.lifecycle in {"SEALED", "CLOSED"}:
            points.append(
                _CumPoint(
                    t=t2.fetched_at,
                    dt=parse_fetched_at(t2.fetched_at),
                    cum=_combined_cum(cum_win, cum_pla, pla_weight=pla_weight),
                    odds=dict(t2.win),
                    lifecycle=t2.lifecycle,
                    pool_win=t2.pool_win,
                    snap_index=i,
                    flags=["sealed"] if t2.lifecycle == "SEALED" else ["closed"],
                    cum_win=dict(cum_win),
                    cum_pla=dict(cum_pla),
                    pool_pla=t2.pool_pla,
                    odds_pla=dict(t2.pla),
                )
            )
            continue
        d_win = attribute_win_delta(t1, t2)
        d_pla = attribute_pla_delta(t1, t2)
        flags: list[str] = []
        if d_win is not None:
            flags.extend(d_win.flags)
            if "field_changed" not in d_win.flags and "odds_lag" not in d_win.flags:
                for h in d_win.horses:
                    cum_win[h.horse] = (
                        cum_win.get(h.horse, 0.0) + h.delta_investment_est
                    )
        if d_pla is not None:
            for f in d_pla.flags:
                if f not in flags:
                    flags.append(f)
            if "field_changed" not in d_pla.flags and "odds_lag" not in d_pla.flags:
                for h in d_pla.horses:
                    cum_pla[h.horse] = (
                        cum_pla.get(h.horse, 0.0) + h.delta_investment_est
                    )
        points.append(
            _CumPoint(
                t=t2.fetched_at,
                dt=parse_fetched_at(t2.fetched_at),
                cum=_combined_cum(cum_win, cum_pla, pla_weight=pla_weight),
                odds=dict(t2.win),
                lifecycle=t2.lifecycle,
                pool_win=t2.pool_win,
                snap_index=i,
                flags=flags,
                cum_win=dict(cum_win),
                cum_pla=dict(cum_pla),
                pool_pla=t2.pool_pla,
                odds_pla=dict(t2.pla),
            )
        )
    return points


def _lerp(a: float, b: float, w: float) -> float:
    return a + (b - a) * w


def _interp_dicts(
    a: dict[str, float], b: dict[str, float], w: float
) -> dict[str, float]:
    keys = set(a) | set(b)
    return {k: _lerp(a.get(k, 0.0), b.get(k, 0.0), w) for k in keys}


def sample_at(
    points: list[_CumPoint],
    target: datetime,
    *,
    tolerance_sec: float,
) -> tuple[_CumPoint, str, float, bool]:
    """Nearest or interpolate; always returns a point (never missed)."""
    if not points:
        raise ValueError("empty cumulative series")
    if len(points) == 1:
        p = points[0]
        off = (p.dt - target).total_seconds()
        return p, "nearest", off, abs(off) <= tolerance_sec

    # Find closest index
    best_i = 0
    best_abs = abs((points[0].dt - target).total_seconds())
    for i, p in enumerate(points[1:], start=1):
        d = abs((p.dt - target).total_seconds())
        if d < best_abs:
            best_abs = d
            best_i = i

    # Prefer interpolation when neighbors straddle target
    if best_i > 0:
        left = points[best_i - 1]
        right = points[best_i]
        if left.dt <= target <= right.dt and left.dt != right.dt:
            span = (right.dt - left.dt).total_seconds()
            w = (target - left.dt).total_seconds() / span
            cum_win = _interp_dicts(left.cum_win, right.cum_win, w)
            cum_pla = _interp_dicts(left.cum_pla, right.cum_pla, w)
            fused = _CumPoint(
                t=target.isoformat(),
                dt=target,
                cum=_combined_cum(cum_win, cum_pla),
                odds=_interp_dicts(left.odds, right.odds, w),
                lifecycle=right.lifecycle if w >= 0.5 else left.lifecycle,
                pool_win=_lerp(left.pool_win, right.pool_win, w),
                snap_index=right.snap_index if w >= 0.5 else left.snap_index,
                flags=list(dict.fromkeys(left.flags + right.flags)),
                cum_win=cum_win,
                cum_pla=cum_pla,
                pool_pla=_lerp(left.pool_pla, right.pool_pla, w),
                odds_pla=_interp_dicts(left.odds_pla, right.odds_pla, w),
            )
            return fused, "interpolate", 0.0, True
    if best_i < len(points) - 1:
        left = points[best_i]
        right = points[best_i + 1]
        if left.dt <= target <= right.dt and left.dt != right.dt:
            span = (right.dt - left.dt).total_seconds()
            w = (target - left.dt).total_seconds() / span
            cum_win = _interp_dicts(left.cum_win, right.cum_win, w)
            cum_pla = _interp_dicts(left.cum_pla, right.cum_pla, w)
            fused = _CumPoint(
                t=target.isoformat(),
                dt=target,
                cum=_combined_cum(cum_win, cum_pla),
                odds=_interp_dicts(left.odds, right.odds, w),
                lifecycle=right.lifecycle if w >= 0.5 else left.lifecycle,
                pool_win=_lerp(left.pool_win, right.pool_win, w),
                snap_index=right.snap_index if w >= 0.5 else left.snap_index,
                flags=list(dict.fromkeys(left.flags + right.flags)),
                cum_win=cum_win,
                cum_pla=cum_pla,
                pool_pla=_lerp(left.pool_pla, right.pool_pla, w),
                odds_pla=_interp_dicts(left.odds_pla, right.odds_pla, w),
            )
            return fused, "interpolate", 0.0, True

    p = points[best_i]
    off = (p.dt - target).total_seconds()
    return p, "nearest", off, abs(off) <= tolerance_sec


def _rank_frame(
    *,
    label: str,
    sample: _CumPoint,
    target_t: str,
    offset_sec: float,
    method: str,
    within: bool,
    tolerance: float,
    start_pool: float,
    start_odds: dict[str, float],
    top_n: int | None,
    min_abs_delta_i: float,
    start_pool_pla: float = 0.0,
) -> CheckpointFrame:
    del min_abs_delta_i  # full field includes zero / negative / missing amounts
    delta_pool_win = sample.pool_win - start_pool
    delta_pool_pla = sample.pool_pla - start_pool_pla
    delta_pool = delta_pool_win + PLA_SCORE_WEIGHT * delta_pool_pla
    duration = max(abs(offset_sec), 1.0)
    board_flags = [f for f in sample.flags if f not in {"closed"}]
    scored: list[
        tuple[
            str,
            float | None,
            float | None,
            float | None,
            float | None,
            Any,
            float | None,
            float | None,
        ]
    ] = []
    attributed = set(sample.cum) | set(sample.cum_win) | set(sample.cum_pla)
    horses = horses_with_usable_odds(sample.odds, sample.odds_pla)
    for horse in sorted(attributed, key=horse_sort_key):
        if horse not in horses:
            horses.append(horse)
    for horse in horses:
        has_amount = horse in attributed
        dw = (
            float(sample.cum_win[horse])
            if horse in sample.cum_win
            else (0.0 if has_amount else None)
        )
        dp = (
            float(sample.cum_pla[horse])
            if horse in sample.cum_pla
            else (0.0 if has_amount else None)
        )
        if has_amount:
            di = sample.cum.get(horse)
            if di is None:
                di = combined_amount(dw or 0.0, dp or 0.0)
        else:
            di = None
        share = (
            (di / delta_pool) if di is not None and abs(delta_pool) >= 1e-9 else None
        )
        odds_now = sample.odds.get(horse)
        odds_t0 = start_odds.get(horse)
        sig = (
            None
            if di is None
            else score_horse(
                delta_i=di,
                share=share,
                odds_t1=odds_t0,
                odds_t2=odds_now,
                lifecycle=sample.lifecycle,
                duration_sec=max(duration, 60.0),
                board_flags=board_flags,
            )
        )
        scored.append((horse, di, dw, dp, share, sig, odds_now, odds_t0))

    # Sort by combined amount (ΔWIN+ΔPLA); missing amounts last
    scored.sort(key=lambda x: ranking_sort_key(x[0], x[1]))
    leaderboard: list[CheckpointHorse] = []
    for i, (horse, di, dw, dp, share, sig, odds_now, odds_t0) in enumerate(
        clip_ranked(scored, top_n), start=1
    ):
        leaderboard.append(
            CheckpointHorse(
                rank=i,
                horse=horse,
                delta_investment_est=di,
                share_of_delta_pool=share,
                odds=odds_now,
                confidence=sig.confidence if sig else "ok",
                odds_t0=odds_t0,
                delta_win=dw,
                delta_pla=dp,
            )
        )

    return CheckpointFrame(
        label=label,
        t=sample.t,
        target_t=target_t,
        offset_sec=offset_sec,
        sample_method=method,
        within_tolerance=within,
        tolerance_sec=tolerance,
        lifecycle=sample.lifecycle,
        delta_pool=delta_pool,
        leaderboard=leaderboard,
        flags=board_flags,
        source_index=sample.snap_index,
    )


def build_checkpoint_board(
    snapshots: list[OddsSnapshot],
    *,
    post_time: datetime | None = None,
    late_window_sec: float | None = None,
    top_n: int | None = DEFAULT_TOP_N,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
    offsets_min: tuple[int, ...] = CHECKPOINT_OFFSETS_MIN,
    tolerance_sec: dict[str, float] | None = None,
) -> CheckpointBoard | None:
    """Build T-N + SEALED ranking frames. Always emits a frame per label when data exists."""
    if len(snapshots) < 2:
        return None

    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    if post_time is None:
        post_dt, post_iso, anchor = resolve_post_time(snaps)
    else:
        post_dt = post_time
        post_iso = post_time.isoformat()
        anchor = "provided"

    tol = dict(TOLERANCE_SEC if tolerance_sec is None else tolerance_sec)

    # Restrict to late window ending at post (same axis as curves)
    if late_window_sec is None:
        # Cover farthest checkpoint + a little slack
        late_window_sec = max(offsets_min) * 60 + 120.0
    start_dt = post_dt - timedelta(seconds=late_window_sec)
    windowed = [s for s in snaps if parse_fetched_at(s.fetched_at) >= start_dt]
    if len(windowed) < 2:
        windowed = snaps

    series = build_cumulative_series(windowed)
    if len(series) < 1:
        return None

    start_pool = series[0].pool_win
    start_pool_pla = series[0].pool_pla
    start_odds = dict(series[0].odds)
    late_start = series[0].t

    frames: list[CheckpointFrame] = []
    for minutes in offsets_min:
        label = _label_for_offset(minutes)
        target = post_dt - timedelta(minutes=minutes)
        t_tol = float(tol.get(label, 30.0))
        sample, method, offset, within = sample_at(
            series, target, tolerance_sec=t_tol
        )
        frames.append(
            _rank_frame(
                label=label,
                sample=sample,
                target_t=target.isoformat(),
                offset_sec=offset,
                method=method,
                within=within,
                tolerance=t_tol,
                start_pool=start_pool,
                start_odds=start_odds,
                top_n=top_n,
                min_abs_delta_i=min_abs_delta_i,
                start_pool_pla=start_pool_pla,
            )
        )

    # 封盤 frame: first sealed/closed point, else last point
    sealed_pt = None
    for p in series:
        if p.lifecycle in {"SEALED", "CLOSED"} or "sealed" in p.flags:
            sealed_pt = p
            break
    if sealed_pt is None and looks_sealed(windowed):
        sealed_pt = series[-1]
    if sealed_pt is None:
        sealed_pt = series[-1]

    s_tol = float(tol.get(SEALED_LABEL, 30.0))
    # Sample at 封盤 actual time (offset vs post_time for quality note)
    sealed_offset = (sealed_pt.dt - post_dt).total_seconds()
    frames.append(
        _rank_frame(
            label=SEALED_LABEL,
            sample=sealed_pt,
            target_t=post_iso,
            offset_sec=sealed_offset,
            method="nearest",
            within=abs(sealed_offset) <= s_tol or sealed_pt.lifecycle
            in {"SEALED", "CLOSED"},
            tolerance=s_tol,
            start_pool=start_pool,
            start_odds=start_odds,
            top_n=top_n,
            min_abs_delta_i=min_abs_delta_i,
            start_pool_pla=start_pool_pla,
        )
    )

    sealed = looks_sealed(snaps) or snaps[-1].lifecycle in {"SEALED", "CLOSED"}
    return CheckpointBoard(
        scene_num=snaps[-1].scene_num,
        date_id=snaps[-1].date_id,
        post_time=post_iso,
        anchor=anchor,
        late_window_start=late_start,
        frames=frames,
        sealed=sealed,
        source_snapshots=len(windowed),
        tolerance_sec=tol,
    )


def frame_by_label(board: CheckpointBoard, label: str) -> CheckpointFrame | None:
    for f in board.frames:
        if f.label == label:
            return f
    return None
