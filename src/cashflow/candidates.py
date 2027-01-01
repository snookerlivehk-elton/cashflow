"""Candidate indices kept for offline evaluation.

Candidates are stored beside the official boards. They never enter
``consensus.WEIGHTS``, ``/api/v1/picks`` or the 模擬投注 pages.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Any, Mapping

from .attribution import implied_investments, priced_interval_deltas
from .checkpoints import build_cumulative_series
from .consensus import consensus_from_boards
from .index_boards import gap_widen_scores, implied_shares, late_candidates
from .models import OddsSnapshot, parse_fetched_at
from .ranking import horse_sort_key, present_horses
from .seal import SealState

CANDIDATE_VERSION = 1
INTERVAL_WINDOW_SEC = 300

CANDIDATE_DEFS = (
    {"id": "interval_5m", "label_zh": "5 分鐘區間資金"},
    {"id": "consensus_5m", "label_zh": "綜合指數（5 分鐘區間）"},
    {"id": "pla_catchup_v2", "label_zh": "位置追趕（位置資金增加）"},
    {"id": "rank_points_late", "label_zh": "T-30 後累計名次"},
    {"id": "odds_shorten_late", "label_zh": "T-30 起落飛"},
    {"id": "pla_catchup_late", "label_zh": "T-30 起位置追趕"},
)


def gap_widen_scores_v2(now: OddsSnapshot, first: OddsSnapshot) -> dict[str, float]:
    """位置追趕 that also needs the horse's own PLA money to grow."""
    scores = gap_widen_scores(now.win, now.pla, first.win, first.pla)
    delta_pool = now.pool_pla - first.pool_pla
    if delta_pool <= 0:
        return {horse: 0.0 for horse in scores}
    share0, share1 = implied_shares(first.pla), implied_shares(now.pla)
    inv0 = implied_investments(first.pla, first.pool_pla)
    inv1 = implied_investments(now.pla, now.pool_pla)
    allocated = priced_interval_deltas(inv0, inv1, delta_pool)
    out: dict[str, float] = {}
    for horse, score in scores.items():
        before, after = share0.get(horse), share1.get(horse)
        if before is None or after is None or horse not in allocated:
            out[horse] = 0.0
            continue
        inflow = allocated[horse] / delta_pool
        out[horse] = score if score > 0 and after > before and inflow > before else 0.0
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

