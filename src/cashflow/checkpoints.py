"""Late-window checkpoint interval ranks (separate from continuous curves).

Per scene, store ranking boards at fixed offsets before post:
T-30, T-15, T-10, T-5, T-4, T-3, T-2, T-1 (minutes) and SEALED (封盤).

Primary record at each node is THAT interval's money flow:
ΔWIN, ΔPLA, 連贏 and 位置Q when stored, combined amount, and rank
for every horse with usable odds. Missing combo odds keep ΔWIN＋ΔPLA.
Cumulative amount is stored only as a reference and is not the sort key.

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

from .attribution import (
    SpanInflow,
    allocate_interval_from_floor,
    attribute_pla_delta,
    attribute_win_delta,
)
from .combo_inflow import ComboSpan
from .models import OddsSnapshot, parse_fetched_at
from .ranking import PLA_SCORE_WEIGHT, combined_amount, score_horse
from .scoring_version import SCORING_VERSION, record_scoring_version
from .seal import SealState, attribution_lifecycle, sealed_view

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

# 0 = every horse with usable odds (interval boards are full-field).
DEFAULT_TOP_N = 0
DEFAULT_MIN_ABS_DELTA_I = 0.0
RANK_BASIS = "interval_delta_win_plus_delta_pla"
INTERVAL_START_LABEL = "late_window_start"


@dataclass
class CheckpointHorse:
    rank: int
    horse: str
    delta_investment_est: float  # interval combined inflow (sort key)
    share_of_delta_pool: float | None
    odds: float | None
    confidence: str
    odds_t0: float | None = None  # WIN odds at late-window start (optional)
    delta_win: float | None = None  # interval ΔWIN
    delta_pla: float | None = None  # interval ΔPLA
    delta_combo: float | None = None  # interval Δ連贏+Δ位置Q when stored
    cum_combined: float | None = None  # cumulative reference, not the sort key
    cum_win: float | None = None
    cum_pla: float | None = None
    cum_combo: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "horse": self.horse,
            "delta_investment_est": round(self.delta_investment_est, 2),
            "delta_win": (
                None if self.delta_win is None else round(self.delta_win, 2)
            ),
            "delta_pla": (
                None if self.delta_pla is None else round(self.delta_pla, 2)
            ),
            **(
                {}
                if self.delta_combo is None
                else {"delta_combo": round(self.delta_combo, 2)}
            ),
            "share_of_delta_pool": (
                None
                if self.share_of_delta_pool is None
                else round(self.share_of_delta_pool, 4)
            ),
            "odds": self.odds,
            "odds_t0": self.odds_t0,
            "confidence": self.confidence,
            "cum_combined": (
                None if self.cum_combined is None else round(self.cum_combined, 2)
            ),
            "cum_win": None if self.cum_win is None else round(self.cum_win, 2),
            "cum_pla": None if self.cum_pla is None else round(self.cum_pla, 2),
            **(
                {}
                if self.cum_combo is None
                else {"cum_combo": round(self.cum_combo, 2)}
            ),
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
    delta_pool: float  # interval pool inflow
    leaderboard: list[CheckpointHorse]
    flags: list[str] = field(default_factory=list)
    source_index: int | None = None
    interval_from: str = INTERVAL_START_LABEL
    interval_from_t: str | None = None
    cum_delta_pool: float = 0.0
    delta_pool_win: float = 0.0
    delta_pool_pla: float = 0.0
    delta_pool_combo: float | None = None
    cumulative_leaderboard: list[CheckpointHorse] = field(default_factory=list)
    stat_boards: dict[str, Any] | None = None
    lag_sec: float | None = None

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
            "delta_pool_win": round(self.delta_pool_win, 2),
            "delta_pool_pla": round(self.delta_pool_pla, 2),
            **(
                {}
                if self.delta_pool_combo is None
                else {"delta_pool_combo": round(self.delta_pool_combo, 2)}
            ),
            "cum_delta_pool": round(self.cum_delta_pool, 2),
            "interval_from": self.interval_from,
            "interval_from_t": self.interval_from_t,
            "rank_basis": RANK_BASIS,
            "flags": list(self.flags),
            "source_index": self.source_index,
            "leaderboard": [h.to_dict() for h in self.leaderboard],
            "cumulative_leaderboard": [
                h.to_dict() for h in self.cumulative_leaderboard
            ],
            "lag_sec": None if self.lag_sec is None else round(self.lag_sec, 2),
            "stat_boards": self.stat_boards,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CheckpointFrame:
        board = [_horse_from_dict(row) for row in (data.get("leaderboard") or [])]
        cum_board = [
            _horse_from_dict(row)
            for row in (data.get("cumulative_leaderboard") or [])
        ]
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
            interval_from=str(data.get("interval_from") or INTERVAL_START_LABEL),
            interval_from_t=data.get("interval_from_t"),
            cum_delta_pool=float(data.get("cum_delta_pool") or 0.0),
            delta_pool_win=float(data.get("delta_pool_win") or 0.0),
            delta_pool_pla=float(data.get("delta_pool_pla") or 0.0),
            delta_pool_combo=(
                None
                if data.get("delta_pool_combo") is None
                else float(data["delta_pool_combo"])
            ),
            cumulative_leaderboard=cum_board,
            stat_boards=data.get("stat_boards"),
            lag_sec=None if data.get("lag_sec") is None else float(data["lag_sec"]),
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
    latest_label: str | None = None
    stat_boards_locked: bool = False
    scoring_version: int = SCORING_VERSION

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
            "latest_label": self.latest_label,
            "stat_boards_locked": self.stat_boards_locked,
            "scoring_version": self.scoring_version,
            "rank_basis": RANK_BASIS,
            "cumulative_is_reference": True,
            "frames": [f.to_dict() for f in self.frames],
            "rank_curve": build_rank_curve(self.frames),
            "disclaimer": (
                "checkpoint interval ranks from nearest/interpolated samples; "
                "sort key is this interval's money inflow; cumulative is reference only; "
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
            latest_label=data.get("latest_label"),
            stat_boards_locked=bool(data.get("stat_boards_locked")),
            scoring_version=record_scoring_version(data),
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
    cum_combo: dict[str, float] = field(default_factory=dict)
    pool_combo: float = 0.0
    combo_used: bool = False
    # Raw holding and pool change per pool since the first frame.
    raw: dict[str, tuple[dict[str, float], float]] = field(default_factory=dict)


def _label_for_offset(minutes: int) -> str:
    return f"T-{int(minutes)}"


def first_sealed_snapshot(
    snapshots: list[OddsSnapshot],
) -> OddsSnapshot | None:
    """The 封盤 anchor frame (last pool change), or None while open."""
    snaps, state = sealed_view(snapshots)
    anchor = state.anchor_index
    return None if anchor is None else snaps[anchor]


def resolve_post_time(snapshots: list[OddsSnapshot]) -> tuple[datetime, str, str]:
    """Return (post_dt, post_iso, anchor).

    Use the 封盤 anchor once sealed, else the last snapshot.
    """
    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    sealed = first_sealed_snapshot(snaps)
    if sealed is not None:
        return parse_fetched_at(sealed.fetched_at), sealed.fetched_at, "sealed"
    last = snaps[-1]
    return parse_fetched_at(last.fetched_at), last.fetched_at, "last_snapshot"


def _combined_cum(
    cum_win: dict[str, float],
    cum_pla: dict[str, float],
    *,
    pla_weight: float = PLA_SCORE_WEIGHT,
    cum_combo: dict[str, float] | None = None,
) -> dict[str, float]:
    combo = cum_combo or {}
    horses = set(cum_win) | set(cum_pla) | set(combo)
    return {
        h: combined_amount(
            cum_win.get(h, 0.0),
            cum_pla.get(h, 0.0),
            pla_weight=pla_weight,
            delta_combo=combo.get(h, 0.0),
        )
        for h in horses
    }


def build_cumulative_series(
    snapshots: list[OddsSnapshot],
    *,
    pla_weight: float = PLA_SCORE_WEIGHT,
    seal: SealState | None = None,
) -> list[_CumPoint]:
    """Full-resolution cumulative inflow: each frame minus the first frame."""
    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    if not snaps:
        return []
    if seal is None:
        snaps, seal = sealed_view(snaps)

    win_span, pla_span, combo_span = SpanInflow(), SpanInflow(), ComboSpan()
    combo_span.add(snaps[0])
    raw: dict[str, tuple[dict[str, float], float]] = {}
    cum_win: dict[str, float] = {}
    cum_pla: dict[str, float] = {}
    cum_combo: dict[str, float] = {}
    pool_combo = 0.0
    combo_used = False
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
            cum_combo={},
            pool_combo=0.0,
            combo_used=False,
        )
    ]

    anchor_at = seal.anchor_at if seal.sealed else None
    for i, (t1, t2) in enumerate(zip(snaps, snaps[1:]), start=1):
        if anchor_at is not None and t2.fetched_at > anchor_at:
            points.append(
                _CumPoint(
                    t=t2.fetched_at,
                    dt=parse_fetched_at(t2.fetched_at),
                    cum=_combined_cum(
                        cum_win, cum_pla, pla_weight=pla_weight, cum_combo=cum_combo
                    ),
                    odds=dict(t2.win),
                    lifecycle=t2.lifecycle,
                    pool_win=t2.pool_win,
                    snap_index=i,
                    flags=["closed"] if t2.lifecycle == "CLOSED" else ["sealed"],
                    cum_win=dict(cum_win),
                    cum_pla=dict(cum_pla),
                    pool_pla=t2.pool_pla,
                    odds_pla=dict(t2.pla),
                    cum_combo=dict(cum_combo),
                    pool_combo=pool_combo,
                    combo_used=combo_used,
                raw=raw,
                )
            )
            continue
        d_win = attribute_win_delta(t1, t2)
        d_pla = attribute_pla_delta(t1, t2)
        flags: list[str] = list(d_win.flags) if d_win is not None else []
        if d_pla is not None:
            flags.extend(f for f in d_pla.flags if f not in flags)
        win_span.add_delta(d_win)
        pla_span.add_delta(d_pla)
        combo_span.add(t2, restart="field_changed" in flags)
        if d_win is not None:
            cum_win = win_span.inflow()
        if d_pla is not None:
            cum_pla = pla_span.inflow()
        if combo_span.used:
            combo_used = True
            pool_combo = combo_span.pool
            cum_combo = combo_span.inflow()
        spans = {"WIN": win_span, "PLA": pla_span, **combo_span.spans}
        raw = {pool: (dict(span.raw), span.pool) for pool, span in spans.items()}
        points.append(
            _CumPoint(
                t=t2.fetched_at,
                dt=parse_fetched_at(t2.fetched_at),
                cum=_combined_cum(
                    cum_win, cum_pla, pla_weight=pla_weight, cum_combo=cum_combo
                ),
                odds=dict(t2.win),
                lifecycle=attribution_lifecycle(t2.lifecycle),
                pool_win=t2.pool_win,
                snap_index=i,
                flags=flags,
                cum_win=dict(cum_win),
                cum_pla=dict(cum_pla),
                pool_pla=t2.pool_pla,
                odds_pla=dict(t2.pla),
                cum_combo=dict(cum_combo),
                pool_combo=pool_combo,
                combo_used=combo_used,
                raw=raw,
            )
        )
    return points


def _span_between(a: _CumPoint, b: _CumPoint, pool: str) -> dict[str, float]:
    """Inflow of one pool from ``a`` to ``b``, allocated once over that span."""
    raw_a, pool_a = a.raw.get(pool, ({}, 0.0))
    raw_b, pool_b = b.raw.get(pool, ({}, 0.0))
    return allocate_interval_from_floor(
        {h: raw_b.get(h, 0.0) - raw_a.get(h, 0.0) for h in set(raw_a) | set(raw_b)},
        pool_b - pool_a,
    )


def span_parts(
    a: _CumPoint, b: _CumPoint
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """WIN, PLA and combo inflow between two points of one series."""
    combo: dict[str, float] = {}
    for pool in (set(a.raw) | set(b.raw)) - {"WIN", "PLA"}:
        for horse, amount in _span_between(a, b, pool).items():
            combo[horse] = combo.get(horse, 0.0) + amount
    return _span_between(a, b, "WIN"), _span_between(a, b, "PLA"), combo


def span_combined(a: _CumPoint, b: _CumPoint) -> dict[str, float]:
    win, pla, combo = span_parts(a, b)
    return _combined_cum(win, pla, cum_combo=combo)


def _interp_raw(a: _CumPoint, b: _CumPoint, w: float):
    out = {}
    for pool in set(a.raw) | set(b.raw):
        raw_a, pool_a = a.raw.get(pool, ({}, 0.0))
        raw_b, pool_b = b.raw.get(pool, ({}, 0.0))
        out[pool] = (_interp_dicts(raw_a, raw_b, w), _lerp(pool_a, pool_b, w))
    return out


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
            cum_combo = _interp_dicts(left.cum_combo, right.cum_combo, w)
            fused = _CumPoint(
                t=target.isoformat(),
                dt=target,
                cum=_combined_cum(cum_win, cum_pla, cum_combo=cum_combo),
                odds=_interp_dicts(left.odds, right.odds, w),
                lifecycle=right.lifecycle if w >= 0.5 else left.lifecycle,
                pool_win=_lerp(left.pool_win, right.pool_win, w),
                snap_index=right.snap_index if w >= 0.5 else left.snap_index,
                flags=list(dict.fromkeys(left.flags + right.flags)),
                cum_win=cum_win,
                cum_pla=cum_pla,
                pool_pla=_lerp(left.pool_pla, right.pool_pla, w),
                odds_pla=_interp_dicts(left.odds_pla, right.odds_pla, w),
                cum_combo=cum_combo,
                pool_combo=_lerp(left.pool_combo, right.pool_combo, w),
                combo_used=left.combo_used or right.combo_used,
                raw=_interp_raw(left, right, w),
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
            cum_combo = _interp_dicts(left.cum_combo, right.cum_combo, w)
            fused = _CumPoint(
                t=target.isoformat(),
                dt=target,
                cum=_combined_cum(cum_win, cum_pla, cum_combo=cum_combo),
                odds=_interp_dicts(left.odds, right.odds, w),
                lifecycle=right.lifecycle if w >= 0.5 else left.lifecycle,
                pool_win=_lerp(left.pool_win, right.pool_win, w),
                snap_index=right.snap_index if w >= 0.5 else left.snap_index,
                flags=list(dict.fromkeys(left.flags + right.flags)),
                cum_win=cum_win,
                cum_pla=cum_pla,
                pool_pla=_lerp(left.pool_pla, right.pool_pla, w),
                odds_pla=_interp_dicts(left.odds_pla, right.odds_pla, w),
                cum_combo=cum_combo,
                pool_combo=_lerp(left.pool_combo, right.pool_combo, w),
                combo_used=left.combo_used or right.combo_used,
                raw=_interp_raw(left, right, w),
            )
            return fused, "interpolate", 0.0, True

    p = points[best_i]
    off = (p.dt - target).total_seconds()
    return p, "nearest", off, abs(off) <= tolerance_sec


def _horse_sort_key(horse: str) -> tuple[int, str]:
    return (int(horse), horse) if horse.isdigit() else (10**9, horse)


def _usable_odds(odds: float | None) -> bool:
    return odds is not None and odds > 0


def usable_horses(sample: _CumPoint) -> list[str]:
    """Every horse with usable WIN or PLA odds at this sample."""
    horses = set(sample.odds) | set(sample.odds_pla)
    out = [
        h
        for h in horses
        if _usable_odds(sample.odds.get(h)) or _usable_odds(sample.odds_pla.get(h))
    ]
    out.sort(key=_horse_sort_key)
    return out


def _horse_from_dict(row: dict[str, Any]) -> CheckpointHorse:
    di = row.get("delta_investment_est")
    if di is None:
        di = 0.0
    return CheckpointHorse(
        rank=int(row["rank"]),
        horse=str(row["horse"]),
        delta_investment_est=float(di),
        share_of_delta_pool=(
            None
            if row.get("share_of_delta_pool") is None
            else float(row["share_of_delta_pool"])
        ),
        odds=None if row.get("odds") is None else float(row["odds"]),
        confidence=str(row.get("confidence") or "ok"),
        odds_t0=None if row.get("odds_t0") is None else float(row["odds_t0"]),
        delta_win=(
            None if row.get("delta_win") is None else float(row["delta_win"])
        ),
        delta_pla=(
            None if row.get("delta_pla") is None else float(row["delta_pla"])
        ),
        delta_combo=(
            None if row.get("delta_combo") is None else float(row["delta_combo"])
        ),
        cum_combined=(
            None
            if row.get("cum_combined") is None
            else float(row["cum_combined"])
        ),
        cum_win=None if row.get("cum_win") is None else float(row["cum_win"]),
        cum_pla=None if row.get("cum_pla") is None else float(row["cum_pla"]),
        cum_combo=(
            None if row.get("cum_combo") is None else float(row["cum_combo"])
        ),
    )


def _rank_rows(
    rows: list[tuple],
    *,
    top_n: int,
) -> list[CheckpointHorse]:
    rows = sorted(rows, key=lambda x: (-x[1], _horse_sort_key(x[0])))
    if top_n and top_n > 0:
        rows = rows[:top_n]
    board: list[CheckpointHorse] = []
    for i, row in enumerate(rows, start=1):
        horse, di, dw, dp, share, sig, odds_now, odds_t0, cum, cw, cp = row[:11]
        dc = row[11] if len(row) > 11 else None
        cc = row[12] if len(row) > 12 else None
        board.append(
            CheckpointHorse(
                rank=i,
                horse=horse,
                delta_investment_est=di,
                share_of_delta_pool=share,
                odds=odds_now,
                confidence=sig.confidence,
                odds_t0=odds_t0,
                delta_win=dw,
                delta_pla=dp,
                delta_combo=dc,
                cum_combined=cum,
                cum_win=cw,
                cum_pla=cp,
                cum_combo=cc,
            )
        )
    return board


def _rank_frame(
    *,
    label: str,
    sample: _CumPoint,
    prev: _CumPoint,
    target_t: str,
    offset_sec: float,
    method: str,
    within: bool,
    tolerance: float,
    start_pool: float,
    start_odds: dict[str, float],
    top_n: int,
    min_abs_delta_i: float,
    start_pool_pla: float = 0.0,
    interval_from: str = INTERVAL_START_LABEL,
) -> CheckpointFrame:
    """Rank THIS interval's money inflow. Cumulative amounts are reference only."""
    interval_pool_win = sample.pool_win - prev.pool_win
    interval_pool_pla = sample.pool_pla - prev.pool_pla
    interval_pool_combo = sample.pool_combo - prev.pool_combo
    combo_used = bool(sample.combo_used or prev.combo_used)
    interval_pool = (
        interval_pool_win + PLA_SCORE_WEIGHT * interval_pool_pla + interval_pool_combo
    )
    cum_pool_win = sample.pool_win - start_pool
    cum_pool_pla = sample.pool_pla - start_pool_pla
    cum_pool = cum_pool_win + PLA_SCORE_WEIGHT * cum_pool_pla + sample.pool_combo
    duration = max(abs(offset_sec), 1.0)
    board_flags = [f for f in sample.flags if f not in {"closed"}]
    interval_scored: list[tuple] = []
    cum_scored: list[tuple] = []
    horses = usable_horses(sample) or usable_horses(prev)
    span_win, span_pla, span_combo = span_parts(prev, sample)
    for horse in horses:
        cw = sample.cum_win.get(horse, 0.0)
        cp = sample.cum_pla.get(horse, 0.0)
        cum = sample.cum.get(horse)
        if cum is None:
            cum = combined_amount(cw, cp, delta_combo=sample.cum_combo.get(horse, 0.0))
        dw = span_win.get(horse, 0.0)
        dp = span_pla.get(horse, 0.0)
        cc = sample.cum_combo.get(horse, 0.0)
        dc = span_combo.get(horse, 0.0)
        di = combined_amount(dw, dp, delta_combo=dc)
        if min_abs_delta_i and abs(di) < min_abs_delta_i:
            # Full-field boards keep every usable-odds horse; a positive
            # threshold only drops noise when a caller asks for it.
            continue
        share = (di / interval_pool) if abs(interval_pool) >= 1e-9 else None
        odds_now = sample.odds.get(horse)
        if odds_now is None:
            odds_now = sample.odds_pla.get(horse)
        odds_t0 = start_odds.get(horse)
        sig = score_horse(
            delta_i=di,
            share=share,
            odds_t1=odds_t0,
            odds_t2=odds_now,
            lifecycle=sample.lifecycle,
            duration_sec=max(duration, 60.0),
            board_flags=board_flags,
        )
        interval_scored.append(
            (
                horse, di, dw, dp, share, sig, odds_now, odds_t0, cum, cw, cp,
                dc if combo_used else None,
                cc if combo_used else None,
            )
        )
        cum_share = (cum / cum_pool) if abs(cum_pool) >= 1e-9 else None
        cum_sig = score_horse(
            delta_i=cum,
            share=cum_share,
            odds_t1=odds_t0,
            odds_t2=odds_now,
            lifecycle=sample.lifecycle,
            duration_sec=max(duration, 60.0),
            board_flags=board_flags,
        )
        cum_scored.append(
            (
                horse, cum, cw, cp, cum_share, cum_sig, odds_now, odds_t0, cum, cw, cp,
                cc if combo_used else None,
                cc if combo_used else None,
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
        delta_pool=interval_pool,
        leaderboard=_rank_rows(interval_scored, top_n=top_n),
        flags=board_flags,
        source_index=sample.snap_index,
        interval_from=interval_from,
        interval_from_t=prev.t,
        cum_delta_pool=cum_pool,
        delta_pool_win=interval_pool_win,
        delta_pool_pla=interval_pool_pla,
        delta_pool_combo=interval_pool_combo if combo_used else None,
        cumulative_leaderboard=_rank_rows(cum_scored, top_n=top_n),
    )


def build_rank_curve(frames: list[CheckpointFrame]) -> dict[str, Any]:
    """x = checkpoint node, y = interval rank (1 at the top), plus interval amount."""
    labels = [f.label for f in frames]
    horses: list[str] = []
    seen: set[str] = set()
    for frame in frames:
        for row in frame.leaderboard:
            if row.horse not in seen:
                seen.add(row.horse)
                horses.append(row.horse)
    horses.sort(key=_horse_sort_key)
    points = []
    for frame in frames:
        by_horse = {row.horse: row for row in frame.leaderboard}
        points.append(
            {
                "label": frame.label,
                "t": frame.t,
                "ranks": {
                    h: by_horse[h].rank for h in horses if h in by_horse
                },
                "amounts": {
                    h: round(by_horse[h].delta_investment_est, 2)
                    for h in horses
                    if h in by_horse
                },
            }
        )
    return {
        "labels": labels,
        "horses": horses,
        "rank_one_at": "top",
        "points": points,
    }


def latest_interval_label(
    frames: list[CheckpointFrame],
    *,
    last_snapshot_t: str,
    sealed: bool,
) -> str | None:
    """Most recently reached checkpoint node; 封盤 when the race is sealed."""
    if not frames:
        return None
    if sealed:
        for frame in frames:
            if frame.label == SEALED_LABEL:
                return SEALED_LABEL
        return frames[-1].label
    last_dt = parse_fetched_at(last_snapshot_t)
    reached: list[str] = []
    for frame in frames:
        if frame.label == SEALED_LABEL:
            continue
        try:
            target = parse_fetched_at(frame.target_t)
        except ValueError:
            target = parse_fetched_at(frame.t)
        if target <= last_dt:
            reached.append(frame.label)
    if reached:
        return reached[-1]
    return frames[0].label


def build_checkpoint_board(
    snapshots: list[OddsSnapshot],
    *,
    post_time: datetime | None = None,
    late_window_sec: float | None = None,
    top_n: int = DEFAULT_TOP_N,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
    offsets_min: tuple[int, ...] = CHECKPOINT_OFFSETS_MIN,
    tolerance_sec: dict[str, float] | None = None,
) -> CheckpointBoard | None:
    """Build T-N + SEALED ranking frames. Always emits a frame per label when data exists."""
    if len(snapshots) < 2:
        return None

    snaps, seal = sealed_view(snapshots)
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

    series = build_cumulative_series(windowed, seal=seal)
    if len(series) < 1:
        return None

    start_pool = series[0].pool_win
    start_pool_pla = series[0].pool_pla
    start_odds = dict(series[0].odds)
    late_start = series[0].t

    frames: list[CheckpointFrame] = []
    prev_sample = series[0]
    prev_label = INTERVAL_START_LABEL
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
                prev=prev_sample,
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
                interval_from=prev_label,
            )
        )
        prev_sample = sample
        prev_label = label

    # 封盤 frame: the 封盤 anchor, else the last point
    sealed_pt = None
    if seal.sealed and seal.anchor_at is not None:
        for p in series:
            if p.t == seal.anchor_at:
                sealed_pt = p
                break
        if sealed_pt is None:
            freeze_dt = parse_fetched_at(seal.anchor_at)
            sealed_pt, _, _, _ = sample_at(
                series, freeze_dt, tolerance_sec=float(tol.get(SEALED_LABEL, 30.0))
            )
    if sealed_pt is None:
        sealed_pt = series[-1]

    s_tol = float(tol.get(SEALED_LABEL, 30.0))
    # Sample at 封盤 actual time (offset vs post_time for quality note)
    sealed_offset = (sealed_pt.dt - post_dt).total_seconds()
    frames.append(
        _rank_frame(
            label=SEALED_LABEL,
            sample=sealed_pt,
            prev=prev_sample,
            target_t=post_iso,
            offset_sec=sealed_offset,
            method="nearest",
            within=abs(sealed_offset) <= s_tol or seal.sealed,
            tolerance=s_tol,
            start_pool=start_pool,
            start_odds=start_odds,
            top_n=top_n,
            min_abs_delta_i=min_abs_delta_i,
            start_pool_pla=start_pool_pla,
            interval_from=prev_label,
        )
    )

    sealed = seal.sealed
    latest = latest_interval_label(
        frames, last_snapshot_t=snaps[-1].fetched_at, sealed=sealed
    )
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
        latest_label=latest,
    )


def frame_by_label(board: CheckpointBoard, label: str) -> CheckpointFrame | None:
    for f in board.frames:
        if f.label == label:
            return f
    return None
