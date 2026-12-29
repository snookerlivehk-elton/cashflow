"""Candidate indices kept for offline evaluation.

Candidates are stored beside the official boards. They never enter
``consensus.WEIGHTS``, ``/api/v1/picks`` or the 模擬投注 pages.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Any, Mapping

from .attribution import implied_investments
from .checkpoints import build_cumulative_series
from .consensus import consensus_from_boards
from .index_boards import full_inflow, late_candidates, score_against_first
from .models import OddsSnapshot, parse_fetched_at
from .ranking import horse_sort_key, present_horses
from .seal import SealState

CANDIDATE_VERSION = 2
INTERVAL_WINDOW_SEC = 300

CANDIDATE_DEFS = (
    {"id": "interval_5m", "label_zh": "5 分鐘區間資金"},
    {"id": "consensus_5m", "label_zh": "綜合指數（5 分鐘區間）"},
    {"id": "pla_catchup_v2", "label_zh": "位置追趕（全彩池資金增加）"},
    {"id": "rank_points_late", "label_zh": "T-30 後累計名次"},
    {"id": "odds_shorten_late", "label_zh": "T-30 起落飛"},
    {"id": "pla_catchup_late", "label_zh": "T-30 起位置追趕"},
)


def _pool_total(snap: OddsSnapshot, other: OddsSnapshot) -> float:
    total = snap.pool_win + snap.pool_pla
    if snap.combo is not None and other.combo is not None:
        total += sum(v for k, v in snap.combo.pools.items() if k in other.combo.pools)
    return total


def _horse_money(snap: OddsSnapshot, other: OddsSnapshot) -> dict[str, float]:
    out: dict[str, float] = {}
    for odds, pool in ((snap.win, snap.pool_win), (snap.pla, snap.pool_pla)):
        for horse, money in implied_investments(odds, pool).items():
            out[horse] = out.get(horse, 0.0) + money
    if snap.combo is not None and other.combo is not None:
        for key, horses in snap.combo.money.items():
            if key in other.combo.money:
                for horse, money in horses.items():
                    out[horse] = out.get(horse, 0.0) + money
    return out


def gap_widen_scores_v2(now: OddsSnapshot, first: OddsSnapshot) -> dict[str, float]:
    """Full inflow for horses whose share of all pools grew."""
    _ratios, _shorten, scores = score_against_first(now, first)
    p0, p1 = _pool_total(first, now), _pool_total(now, first)
    delta_pool = p1 - p0
    if p0 <= 0 or delta_pool <= 0:
        return {horse: 0.0 for horse in scores}
    m0, m1 = _horse_money(first, now), _horse_money(now, first)
    inflow = full_inflow(first, now)
    out: dict[str, float] = {}
    for horse in scores:
        before = m0.get(horse, 0.0) / p0
        after = m1.get(horse, 0.0) / p1
        amount = inflow.get(horse, 0.0)
        out[horse] = amount if amount > 0 and after > before and amount / delta_pool > before else 0.0
    return out


class IntervalWindow:
    """Rolling ΔWIN+ΔPLA over the last few minutes of one race."""

    def __init__(self, snaps: list[OddsSnapshot], seal: SealState, since: datetime) -> None:
        start = since - timedelta(seconds=INTERVAL_WINDOW_SEC + 120)
        windowed = [s for s in snaps if parse_fetched_at(s.fetched_at) >= start] or snaps
        self.series = build_cumulative_series(windowed, seal=seal)
        self.times = [p.dt for p in self.series]

    def scores(self, at: datetime) -> dict[str, float]:
        end = bisect_right(self.times, at) - 1
        if end <= 0:
            return {}
        begin = max(0, bisect_right(self.times, at - timedelta(seconds=INTERVAL_WINDOW_SEC)) - 1)
        a, b = self.series[begin], self.series[end]
        return {
            horse: b.cum.get(horse, 0.0) - a.cum.get(horse, 0.0)
            for horse in b.odds
            if b.odds.get(horse)
        }


def _rows(scores: Mapping[str, float], now: OddsSnapshot, *, positive: bool = True) -> list[dict[str, Any]]:
    present = present_horses(now)
    items = [
        (h, float(s)) for h, s in scores.items()
        if (present is None or h in present) and (s > 0 or not positive)
    ]
    items.sort(key=lambda item: (-item[1], horse_sort_key(item[0])))
    return [
        {"rank": i, "horse": h, "score": round(s, 6), "ranked": True, "odds_win": now.win.get(h)}
        for i, (h, s) in enumerate(items, start=1)
    ]


def build_candidates(
    scope: list[OddsSnapshot],
    *,
    post_dt: datetime | None,
    baseline: OddsSnapshot | None,
    window: IntervalWindow | None,
    late_points: Mapping[str, int],
    rank_rows: list[Mapping[str, Any]],
    shorten_rows: list[Mapping[str, Any]],
    gap_rows: list[Mapping[str, Any]],
    cumulative_rows: list[Mapping[str, Any]],
    sudden_rows: list[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    now = scope[-1]
    out = late_candidates(scope, post_dt)
    interval = _rows(window.scores(parse_fetched_at(now.fetched_at)), now, positive=False) if window else []
    out["interval_5m"] = interval
    if interval:
        consensus = consensus_from_boards(
            interval_rows=interval,
            rank_point_rows=rank_rows,
            shorten_rows=shorten_rows,
            gap_rows=gap_rows,
            cumulative_rows=cumulative_rows,
            sudden_rows=sudden_rows,
        )
        out["consensus_5m"] = [
            {"rank": r["rank"], "horse": r["horse"], "score": r["score"], "ranked": True,
             "odds_win": now.win.get(r["horse"])}
            for r in consensus["horses"]
        ]
    else:
        out["consensus_5m"] = []
    out["pla_catchup_v2"] = _rows(gap_widen_scores_v2(now, baseline), now) if baseline else []
    out["rank_points_late"] = _rows(late_points, now)
    return out


def candidate_ranks(stat_boards: Mapping[str, Any] | None, candidate_id: str) -> list[str]:
    rows = ((stat_boards or {}).get("candidates") or {}).get(candidate_id) or []
    if candidate_id in {"interval_5m", "consensus_5m"}:
        return [str(r["horse"]) for r in rows]
    return [str(r["horse"]) for r in rows if float(r.get("score") or 0) > 0]


def has_candidates(board: Any) -> bool:
    return bool(board and board.frames) and all(
        (f.stat_boards or {}).get("candidate_version") == CANDIDATE_VERSION for f in board.frames
    )

