"""Weighted consensus of the six live ranking boards.

Each board contributes rank points only: rank 1 = 6, rank 2 = 5, ... rank 6 = 1,
rank 7 and after = 0. A missing rank, or a zero score on a board that does not
rank zeros, contributes 0. The six weighted totals pick the top 6 horses.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .ranking import horse_sort_key

TOP_N = 6

# Weights sum to 100. Latest interval rank is the primary board.
WEIGHTS: dict[str, int] = {
    "interval": 30,
    "rank_points": 15,
    "shorten": 20,
    "gap": 20,
    "cumulative": 10,
    "sudden": 5,
}

METHOD_LABELS: dict[str, str] = {
    "interval": "區間資金指數",
    "rank_points": "累計名次指數",
    "shorten": "賠率縮短指數",
    "gap": "位置追趕指數",
    "cumulative": "累計資金參考",
    "sudden": "突發流入指數",
}


def rank_points(rank: int | None) -> int:
    """Map a 1-based rank onto 6..1. Ranks outside the top 6 score 0."""
    if rank is None:
        return 0
    value = int(rank)
    if value < 1 or value > TOP_N:
        return 0
    return TOP_N + 1 - value


def _positive_rank(row: Mapping[str, Any], score_key: str | None) -> int | None:
    rank = row.get("rank")
    if rank is None:
        return None
    if score_key is not None:
        raw = row.get(score_key)
        if raw is None or float(raw) <= 0:
            return None
    return int(rank)


def _ranks_from_rows(
    rows: Iterable[Mapping[str, Any]] | None,
    *,
    score_key: str | None = None,
) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows or []:
        horse = row.get("horse")
        if horse is None:
            continue
        rank = _positive_rank(row, score_key)
        if rank is None:
            continue
        out[str(horse)] = rank
    return out


def combine_rankings(boards: Mapping[str, Mapping[str, int]]) -> list[dict[str, Any]]:
    """Return up to 6 horses ordered by weighted rank points, then horse number."""
    horses: set[str] = set()
    for ranks in boards.values():
        horses.update(ranks)
    scored: list[tuple[str, int, dict[str, int]]] = []
    for horse in horses:
        parts: dict[str, int] = {}
        total = 0
        for method, weight in WEIGHTS.items():
            pts = rank_points(boards.get(method, {}).get(horse))
            parts[method] = pts
            total += pts * weight
        if total <= 0:
            continue
        scored.append((horse, total, parts))
    scored.sort(key=lambda item: (-item[1], horse_sort_key(item[0])))
    rows: list[dict[str, Any]] = []
    for index, (horse, total, parts) in enumerate(scored[:TOP_N], start=1):
        ranks = {
            method: boards.get(method, {}).get(horse)
            for method in WEIGHTS
        }
        rows.append(
            {
                "rank": index,
                "horse": horse,
                "score": total,
                "parts": parts,
                "ranks": ranks,
            }
        )
    return rows


def board_ranks(
    *,
    interval_rows: Iterable[Mapping[str, Any]] | None,
    rank_point_rows: Iterable[Mapping[str, Any]] | None,
    shorten_rows: Iterable[Mapping[str, Any]] | None,
    gap_rows: Iterable[Mapping[str, Any]] | None,
    cumulative_rows: Iterable[Mapping[str, Any]] | None,
    sudden_rows: Iterable[Mapping[str, Any]] | None,
) -> dict[str, dict[str, int]]:
    return {
        "interval": _ranks_from_rows(interval_rows),
        "rank_points": _ranks_from_rows(rank_point_rows, score_key="points"),
        "shorten": _ranks_from_rows(shorten_rows, score_key="score"),
        "gap": _ranks_from_rows(gap_rows, score_key="score"),
        "cumulative": _ranks_from_rows(cumulative_rows),
        "sudden": _ranks_from_rows(sudden_rows),
    }


def consensus_from_boards(
    *,
    interval_rows: Iterable[Mapping[str, Any]] | None,
    rank_point_rows: Iterable[Mapping[str, Any]] | None,
    shorten_rows: Iterable[Mapping[str, Any]] | None,
    gap_rows: Iterable[Mapping[str, Any]] | None,
    cumulative_rows: Iterable[Mapping[str, Any]] | None,
    sudden_rows: Iterable[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    boards = board_ranks(
        interval_rows=interval_rows,
        rank_point_rows=rank_point_rows,
        shorten_rows=shorten_rows,
        gap_rows=gap_rows,
        cumulative_rows=cumulative_rows,
        sudden_rows=sudden_rows,
    )
    horses = combine_rankings(boards)
    return {
        "title": "綜合指數",
        "top_n": TOP_N,
        "weights": dict(WEIGHTS),
        "rank_points": {str(rank): rank_points(rank) for rank in range(1, TOP_N + 1)},
        "horses": horses,
        "empty": not horses,
    }


OVERLAP_TOP = 3


def board_overlap(
    boards: Mapping[str, Mapping[str, int]],
    market: list[str],
) -> dict[str, Any]:
    """How many of each board's top 3 are shared with the others and the market."""
    tops = {
        method: [h for h, _ in sorted(ranks.items(), key=lambda kv: kv[1])[:OVERLAP_TOP]]
        for method, ranks in boards.items()
    }
    market_top = list(market[:OVERLAP_TOP])
    rows = []
    for method in WEIGHTS:
        own = tops.get(method) or []
        rows.append({
            "id": method,
            "label_zh": METHOD_LABELS[method],
            "horses": own,
            "market": len(set(own) & set(market_top)),
            "with": {
                other: len(set(own) & set(tops.get(other) or []))
                for other in WEIGHTS if other != method
            },
        })
    return {"top": OVERLAP_TOP, "market": market_top, "rows": rows}
