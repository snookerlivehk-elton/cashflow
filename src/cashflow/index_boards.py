"""Reference boards: 賠率縮短指數 and 位置追趕指數.

Both boards accumulate from the scene's baseline frame to now, then freeze
at the 封盤 anchor. The baseline is the first frame where both WIN and PLA
pools reach $200,000 and no odds are the 999 placeholder.

Scoring:
- 賠率縮短指數: ratio = now WIN / baseline WIN. Board score = 1 - ratio.
  Only a lower WIN than the baseline earns a positive score. Equal to
  the baseline scores 0 and is not ranked. Higher than the baseline
  keeps a negative score. An intermediate rebound still counts as shortened
  when now is still below the baseline.
- 位置追趕指數: gap = PLA share − WIN share. Score only when the gap from
  the baseline to now has widened. Unchanged or narrowed scores 0, with
  no deduction and no place on the positive board.

These boards are reference only. They do not replace the latest-interval
rank, and they do not change sudden-inflow thresholds, the PLA weight, or
the cumulative rank-point board.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .leaderboard import DISCLAIMER, race_state_for
from .models import OddsSnapshot
from .ranking import field_horses_from_snapshots, horse_sort_key
from .rank_points import first_seal_index
from .sampling import (
    BASELINE_MIN_POOL,
    BASELINE_PENDING_ZH,
    PLACEHOLDER_ODDS,
    late_start_index,
    resolve_baseline,
    sample_grid,
    scene_post_time,
)
from .seal import effective_lifecycle, resolve_seal

SAMPLE_MIN_GAP_SEC = 25.0
TOP_N = 6
ODDS_MIN = 1.0

HIT_RATE_NOTE_ZH = (
    "入圍率要有名次才能算。快照沒有賽果名次，頁面也沒有賽果來源，"
    "所以這裡只統計累計分數和入選正分前 6 的次數。"
)

BASELINE_HINT_ZH = (
    "基準是獨贏池和位置池都達到 $20 萬、且沒有 999 賠率的第一幀。"
    "未達門檻前暫不計分；到 T-30 仍未達到時改用 T-30 那一幀。"
)

SHORTEN_HINT_ZH = (
    "參考用，不取代區間資金指數。"
    + BASELINE_HINT_ZH
    + "從基準累計到當下，封盤後凍結在封盤節點。"
    "比值＝現在獨贏／基準獨贏。只留兩幀獨贏都大於 1 且小於 999 的馬。"
    "分數＝1－比值。現在獨贏低於基準才得正分，縮得越多分越高。"
    "等於基準得 0 分，不入正分榜，可列在表底，不給名次。"
    "高於基準按幅度扣分，分數為負。"
    "中間某一段賠率回升，只要現在仍低於基準，累計仍算縮短。"
    "排名按分數由高到低，同分馬號小的在前。前 6 只標正分馬。"
    "統計的累計分數等於封盤時相對基準的分數，不加總各次抽幀。"
    "正分前 6 次數按固定時間格抽幀計算。0 分馬留在統計表底，不給名次。封盤後凍結。"
    + HIT_RATE_NOTE_ZH
)

GAP_HINT_ZH = (
    "參考用，不取代區間資金指數。"
    + BASELINE_HINT_ZH
    + "從基準累計到當下，封盤後凍結在封盤節點。"
    "兩幀各自用 1／賠率正規化出獨贏占比和位置占比，賠率小於或等於 1 或達到 999 的不進占比。"
    "累計差距＝位置占比－獨贏占比。"
    "分數只在累計差距比基準擴大時給出，等於擴大的幅度。"
    "不變或縮小都是 0 分，不扣分、不入正分榜，可列在表底，不給名次。"
    "排名按分數由高到低，同分馬號小的在前。前 6 只標正分馬。"
    "統計的累計分數等於封盤時相對基準的分數，不加總各次抽幀。"
    "正分前 6 次數按固定時間格抽幀計算。0 分馬留在統計表底，不給名次。封盤後凍結。"
    + HIT_RATE_NOTE_ZH
)


def odds_above_one(value: Any) -> float | None:
    """Return valid odds: strictly above 1 and below the 999 placeholder."""
    if value is None:
        return None
    try:
        odds = float(value)
    except (TypeError, ValueError):
        return None
    if not (ODDS_MIN < odds < PLACEHOLDER_ODDS):
        return None
    return odds


def implied_shares(odds_by_horse: Mapping[str, Any] | None) -> dict[str, float]:
    """Normalize 1/odds across horses whose odds are greater than 1."""
    weights: dict[str, float] = {}
    for horse, raw in (odds_by_horse or {}).items():
        odds = odds_above_one(raw)
        if odds is None:
            continue
        weights[str(horse)] = 1.0 / odds
    total = sum(weights.values())
    if total <= 0:
        return {}
    return {horse: weight / total for horse, weight in weights.items()}


def shorten_ratios(
    now_win: Mapping[str, Any] | None,
    first_win: Mapping[str, Any] | None,
) -> dict[str, float]:
    """ratio = now win odds / first-frame win odds, both > 1."""
    out: dict[str, float] = {}
    now_map = now_win or {}
    first_map = first_win or {}
    horses = set(str(h) for h in now_map) | set(str(h) for h in first_map)
    for horse in horses:
        now = odds_above_one(now_map.get(horse))
        first = odds_above_one(first_map.get(horse))
        if now is None or first is None:
            continue
        out[horse] = now / first
    return out


def shorten_scores(ratios: Mapping[str, float]) -> dict[str, float]:
    """Board score = 1 - ratio. Shortening is positive; unchanged is 0."""
    return {horse: 1.0 - float(ratio) for horse, ratio in ratios.items()}


def gap_values(
    win_odds: Mapping[str, Any] | None,
    pla_odds: Mapping[str, Any] | None,
) -> dict[str, float]:
    """PLA share − WIN share for horses that have both shares."""
    win_share = implied_shares(win_odds)
    pla_share = implied_shares(pla_odds)
    out: dict[str, float] = {}
    for horse, place_share in pla_share.items():
        win = win_share.get(horse)
        if win is None:
            continue
        out[horse] = place_share - win
    return out


def gap_widen_scores(
    now_win: Mapping[str, Any] | None,
    now_pla: Mapping[str, Any] | None,
    first_win: Mapping[str, Any] | None,
    first_pla: Mapping[str, Any] | None,
) -> dict[str, float]:
    """Positive only when the cumulative gap widened versus the first frame.

    Unchanged or narrowed gaps score 0. There is no deduction.
    """
    now_gap = gap_values(now_win, now_pla)
    first_gap = gap_values(first_win, first_pla)
    out: dict[str, float] = {}
    for horse, gap_now in now_gap.items():
        gap_first = first_gap.get(horse)
        if gap_first is None:
            continue
        delta = gap_now - gap_first
        out[horse] = delta if delta > 0 else 0.0
    return out


def is_zero_score(score: float) -> bool:
    return float(score) == 0.0


def rank_by_score(scores: Mapping[str, float]) -> list[tuple[str, float]]:
    """Non-zero scores high to low, then 0-score horses by horse number."""
    ranked = [
        (horse, float(score))
        for horse, score in scores.items()
        if not is_zero_score(score)
    ]
    zeros = [
        (horse, 0.0)
        for horse, score in scores.items()
        if is_zero_score(score)
    ]
    ranked.sort(key=lambda item: (-item[1], horse_sort_key(item[0])))
    zeros.sort(key=lambda item: horse_sort_key(item[0]))
    return ranked + zeros


def positive_top6(ranked: list[tuple[str, float]]) -> list[str]:
    """Top 6 among horses with a positive score only."""
    return [horse for horse, score in ranked if score > 0][:TOP_N]


def _sorted_snaps(snapshots: Iterable[OddsSnapshot]) -> list[OddsSnapshot]:
    return sorted(snapshots, key=lambda s: s.fetched_at)


def scoring_snaps(snapshots: list[OddsSnapshot]) -> list[OddsSnapshot]:
    """Snapshots from the first frame through the 封盤 anchor."""
    snaps = _sorted_snaps(snapshots)
    if not snaps:
        return []
    sealed_at = first_seal_index(snaps)
    if sealed_at is None:
        return snaps
    return snaps[: sealed_at + 1]


def baseline_snapshot(snaps: list[OddsSnapshot]) -> OddsSnapshot | None:
    """Baseline frame for both boards, or None while pools are below threshold."""
    snaps = _sorted_snaps(snaps)
    seal = resolve_seal(snaps)
    scope = snaps if seal.anchor_index is None else snaps[: seal.anchor_index + 1]
    found = resolve_baseline(scope, post_dt=scene_post_time(snaps), seal=seal)
    return None if found is None else scope[found.index]


def sample_indexes(snaps: list[OddsSnapshot], *, grid=None) -> list[int]:
    """Baseline frame followed by each fixed time-bucket sample."""
    if not snaps:
        return []
    grid = sample_grid(snaps) if grid is None else grid
    if grid.start is None:
        return []
    return [grid.start, *(point.index for point in grid.points)]


def _rank_rows(
    ranked: list[tuple[str, float]],
    *,
    extras: Mapping[str, Mapping[str, Any]] | None,
    now: OddsSnapshot | None,
    first: OddsSnapshot | None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rank_n = 0
    top6 = set(positive_top6(ranked))
    extra_maps = extras or {}
    for horse, score in ranked:
        zero = is_zero_score(score)
        if not zero:
            rank_n += 1
        row: dict[str, Any] = {
            "rank": None if zero else rank_n,
            "horse": horse,
            "score": score,
            "ranked": not zero,
            "in_top6": horse in top6,
            "odds_win": None if now is None else now.win.get(horse),
            "odds_pla": None if now is None else now.pla.get(horse),
        }
        extra = extra_maps.get(horse)
        if extra:
            row.update(extra)
        if first is not None:
            row["first_odds_win"] = first.win.get(horse)
            row["first_odds_pla"] = first.pla.get(horse)
        rows.append(row)
    return rows


def _empty_board(
    *,
    kind: str,
    hint: str,
    now: OddsSnapshot | None,
    reason: str,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "now_at": None if now is None else now.fetched_at,
        "first_at": None,
        "empty": True,
        "empty_reason": reason,
        "leaderboard": [],
        "top6": [],
        "stats": [],
        "sampled_frames": 0,
        "scored_frames": 0,
        "scoring_snapshot_count": 0,
        "hint_zh": hint,
    }


def _stats_rows(
    counts: dict[str, int],
    frozen_scores: Mapping[str, float],
    field: list[str],
) -> list[dict[str, Any]]:
    horses = set(field) | set(counts) | set(frozen_scores)
    rows: list[dict[str, Any]] = []
    for horse in horses:
        rows.append(
            {
                "horse": horse,
                "pick_count": int(counts.get(horse, 0)),
                "cum_score": float(frozen_scores.get(horse, 0.0)),
            }
        )
    scored_rows = [row for row in rows if not is_zero_score(row["cum_score"])]
    zero_rows = [row for row in rows if is_zero_score(row["cum_score"])]
    scored_rows.sort(
        key=lambda row: (
            -float(row["cum_score"]),
            -int(row["pick_count"]),
            horse_sort_key(row["horse"]),
        )
    )
    for i, row in enumerate(scored_rows, start=1):
        row["rank"] = i
    zero_rows.sort(key=lambda row: horse_sort_key(row["horse"]))
    for row in zero_rows:
        row["rank"] = None
    return scored_rows + zero_rows


def _score_against_first(
    now: OddsSnapshot, first: OddsSnapshot
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    ratios = shorten_ratios(now.win, first.win)
    shorten = shorten_scores(ratios)
    gap = gap_widen_scores(now.win, now.pla, first.win, first.pla)
    return ratios, shorten, gap


def _count_positive_top6(
    scores: Mapping[str, float],
    counts: dict[str, int],
) -> None:
    for horse in positive_top6(rank_by_score(scores)):
        counts[horse] = counts.get(horse, 0) + 1


def late_candidates(snaps: list[OddsSnapshot], post_dt) -> dict[str, Any]:
    """Late-window versions of both boards, measured from the T-30 frame."""
    start = late_start_index(snaps, post_dt)
    if start is None:
        return {"odds_shorten_late": [], "pla_catchup_late": []}
    first, now = snaps[start], snaps[-1]
    _ratios, shorten, gap = _score_against_first(now, first)

    def rows(scores: dict[str, float]) -> list[dict[str, Any]]:
        return [
            {k: row[k] for k in ("rank", "horse", "score", "ranked", "odds_win")}
            for row in _rank_rows(rank_by_score(scores), extras=None, now=now, first=first)
        ]

    return {"odds_shorten_late": rows(shorten), "pla_catchup_late": rows(gap)}


def build_index_boards(snapshots: list[OddsSnapshot]) -> dict[str, Any]:
    """Build both first-frame cumulative boards and 封盤-frozen stats."""
    all_snaps = _sorted_snaps(snapshots)
    seal = resolve_seal(all_snaps)
    sealed_at = seal.anchor_index
    snaps = all_snaps if sealed_at is None else all_snaps[: sealed_at + 1]
    scene_num = all_snaps[-1].scene_num if all_snaps else None
    date_id = all_snaps[-1].date_id if all_snaps else None
    life = effective_lifecycle(all_snaps, seal)
    state, message = race_state_for(life, all_snaps) if all_snaps else ("open", None)
    frozen = sealed_at is not None
    grid = sample_grid(all_snaps, seal=seal)
    first = None if grid.start is None else snaps[grid.start]
    now = snaps[-1] if snaps else None

    if now is None or first is None:
        reason = "尚無快照" if now is None else BASELINE_PENDING_ZH
        shorten_board = _empty_board(
            kind="shorten",
            hint=SHORTEN_HINT_ZH,
            now=now,
            reason=reason,
        )
        gap_board = _empty_board(
            kind="gap_widen",
            hint=GAP_HINT_ZH,
            now=now,
            reason=reason,
        )
        shorten_scores_now: dict[str, float] = {}
        gap_scores_now: dict[str, float] = {}
    else:
        ratios, shorten_scores_now, gap_scores_now = _score_against_first(now, first)
        shorten_ranked = rank_by_score(shorten_scores_now)
        gap_ranked = rank_by_score(gap_scores_now)
        shorten_board = {
            "kind": "shorten",
            "now_at": now.fetched_at,
            "first_at": first.fetched_at,
            "empty": not shorten_ranked,
            "empty_reason": None if shorten_ranked else "基準與當下沒有同時有效的獨贏",
            "leaderboard": _rank_rows(
                shorten_ranked,
                extras={horse: {"ratio": ratio} for horse, ratio in ratios.items()},
                now=now,
                first=first,
            ),
            "top6": positive_top6(shorten_ranked),
            "stats": [],
            "sampled_frames": 0,
            "scored_frames": 0,
            "scoring_snapshot_count": 0,
            "hint_zh": SHORTEN_HINT_ZH,
        }
        gap_board = {
            "kind": "gap_widen",
            "now_at": now.fetched_at,
            "first_at": first.fetched_at,
            "empty": not gap_ranked,
            "empty_reason": None if gap_ranked else "基準與當下沒有同時有效的獨贏與位置占比",
            "leaderboard": _rank_rows(
                gap_ranked,
                extras=None,
                now=now,
                first=first,
            ),
            "top6": positive_top6(gap_ranked),
            "stats": [],
            "sampled_frames": 0,
            "scored_frames": 0,
            "scoring_snapshot_count": 0,
            "hint_zh": GAP_HINT_ZH,
        }

    sampled = sample_indexes(snaps, grid=grid)
    shorten_counts: dict[str, int] = {}
    gap_counts: dict[str, int] = {}
    shorten_scored = 0
    gap_scored = 0
    if first is not None:
        for idx in sampled:
            _ratios, shorten_scores_i, gap_scores_i = _score_against_first(
                snaps[idx], first
            )
            if shorten_scores_i:
                shorten_scored += 1
                _count_positive_top6(shorten_scores_i, shorten_counts)
            if gap_scores_i:
                gap_scored += 1
                _count_positive_top6(gap_scores_i, gap_counts)

    field = field_horses_from_snapshots(snaps if snaps else all_snaps) if first is not None else []
    shorten_board["stats"] = _stats_rows(shorten_counts, shorten_scores_now, field)
    shorten_board["sampled_frames"] = len(sampled)
    shorten_board["scored_frames"] = shorten_scored
    shorten_board["scoring_snapshot_count"] = len(snaps)
    gap_board["stats"] = _stats_rows(gap_counts, gap_scores_now, field)
    gap_board["sampled_frames"] = len(sampled)
    gap_board["scored_frames"] = gap_scored
    gap_board["scoring_snapshot_count"] = len(snaps)

    return {
        "scene_num": scene_num,
        "date_id": date_id,
        "lifecycle": life,
        "race_state": state,
        "message": message,
        "is_reference": True,
        "replaces_latest_interval_rank": False,
        "frozen": frozen,
        "sealed_zh": "封盤" if frozen or state == "sealed" else None,
        "first_seal_at": all_snaps[sealed_at].fetched_at if sealed_at is not None else None,
        "snapshot_count": len(all_snaps),
        "scoring_snapshot_count": len(snaps),
        "sample_min_gap_sec": SAMPLE_MIN_GAP_SEC,
        "now_at": None if now is None else now.fetched_at,
        "first_at": None if first is None else first.fetched_at,
        "baseline": "pool_threshold",
        "baseline_min_pool": BASELINE_MIN_POOL,
        "baseline_fallback": bool(grid.fallback),
        "candidates": late_candidates(snaps, grid.post_dt),
        "hit_rate_available": False,
        "hit_rate_note_zh": HIT_RATE_NOTE_ZH,
        "shorten": shorten_board,
        "gap_widen": gap_board,
        "disclaimer": DISCLAIMER,
    }
