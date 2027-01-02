"""Read-only T-5 入圍率 for the index cards above the funds table."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .hit_rate import PLACE_RATE_METRICS, place_rate_counts
from .hypothetical_returns import race_is_stored_settled
from .result_store import ResultStore
from .return_store import ReturnStore
from .scoring_version import SCORING_VERSION, record_scoring_version

INDEX_RATE_CHECKPOINT = "T-5"

# Funds-table card key -> stored 模擬投注 board. 累計資金參考 has no stored board.
CARD_BOARDS = {
    "consensus": "consensus",
    "interval": "latest_interval",
    "rank_points": "rank_points",
    "shorten": "odds_shorten",
    "gap": "pla_catchup",
    "sudden": "burst_count",
}

SHORT_LABELS = {
    "win_top2": ("獨贏", "頭 2 名有馬勝出"),
    "place_top2_each": ("位置", "頭 2 名逐匹取得位置派彩"),
    "quinella_top3": ("連贏", "頭 3 名組合中連贏"),
    "qpl_top3": ("QP", "頭 3 名組合中位置Q"),
    "top5_cover_top3": ("5包3", "頭 5 名包住全部 3 甲"),
    "top6_cover_top4": ("6包4", "頭 6 名包住全部 4 甲"),
}


def build_index_rates(results: ResultStore, checkpoint_returns: ReturnStore) -> dict[str, Any]:
    """Sum every settled race at T-5, whatever its scoring version. Never writes."""
    tally = {key: {m["id"]: [0, 0] for m in PLACE_RATE_METRICS} for key in CARD_BOARDS}
    versions: Counter[int] = Counter()
    days = 0
    for did in checkpoint_returns.list_date_ids():
        stored = (checkpoint_returns.load(did) or {}).get("checkpoints") or {}
        races = (stored.get(INDEX_RATE_CHECKPOINT) or {}).get("races") or {}
        if not races:
            continue
        official = (results.load(did) or {}).get("races") or {}
        counted = 0
        for scene, record in races.items():
            if not race_is_stored_settled(record):
                continue
            race = official.get(str(int(record.get("scene_num") or scene))) or {}
            counted += 1
            versions[record_scoring_version(record)] += 1
            for key, board in CARD_BOARDS.items():
                ranked = list((record["boards"].get(board) or {}).get("ranked") or [])
                for metric in PLACE_RATE_METRICS:
                    got = place_rate_counts(ranked, metric, race)
                    if got is not None:
                        cell = tally[key][metric["id"]]
                        cell[0] += got[0]
                        cell[1] += got[1]
        days += 1 if counted else 0

    boards = {}
    for key, cells in tally.items():
        if any(sample for _, sample in cells.values()):
            boards[key] = {
                mid: {"hits": hits, "sample": sample, "rate": hits / sample if sample else None}
                for mid, (hits, sample) in cells.items()
            }
    return {
        "checkpoint": INDEX_RATE_CHECKPOINT,
        "n_races": sum(versions.values()),
        "n_days": days,
        "scoring_versions": [{"version": v, "n_races": n} for v, n in sorted(versions.items())],
        "current_scoring_version": SCORING_VERSION,
        "metrics": [
            {
                "id": m["id"],
                "short_zh": SHORT_LABELS[m["id"]][0],
                "label_zh": m["label_zh"],
                "rule_zh": SHORT_LABELS[m["id"]][1],
                "unit_zh": m["unit_zh"],
            }
            for m in PLACE_RATE_METRICS
        ],
        "boards": boards,
    }
