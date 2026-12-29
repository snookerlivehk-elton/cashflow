"""Hit rates of 模擬投注 boards against the shortest-WIN-odds baseline."""

from __future__ import annotations

from itertools import combinations
from typing import Any, Iterable, Mapping

from .hkjc_results import combo_key
from .ranking import horse_sort_key
from .sampling import PLACEHOLDER_ODDS

BASELINE_ID = "odds_baseline"
BASELINE_ZH = "最熱獨贏賠率基準"
INCOMPLETE_ZH = "資料不完整"
ODDS_MATCH_EPS = 0.05

HIT_METRICS: dict[str, dict[str, str]] = {
    "WIN": {"id": "win_top2", "label_zh": "獨贏頭2命中率", "unit_zh": "場"},
    "PLACE": {"id": "place_top3_each", "label_zh": "頭3逐匹入位率", "unit_zh": "匹"},
    "QUINELLA": {"id": "quinella_top3", "label_zh": "連贏頭3命中率", "unit_zh": "場"},
    "QUINELLA PLACE": {"id": "qpl_top3", "label_zh": "位置Q頭3命中率", "unit_zh": "場"},
}


def clean_odds(odds: Mapping[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for horse, raw in (odds or {}).items():
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if 1.0 < value < PLACEHOLDER_ODDS:
            out[str(horse)] = value
    return out


def odds_baseline_ranks(odds: Mapping[str, Any] | None) -> list[str]:
    valid = clean_odds(odds)
    return sorted(valid, key=lambda h: (valid[h], horse_sort_key(h)))


def withdrawn_of(race: Mapping[str, Any] | None) -> set[str]:
    return {str(h) for h in (race or {}).get("withdrawn") or []}


def incomplete_odds(seal_odds: Mapping[str, Any] | None, race: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Compare 封盤 WIN odds with official final odds. None when unknown."""
    official = {
        str(r.get("horse")): r.get("odds_win")
        for r in (race or {}).get("runners") or []
        if r.get("odds_win") is not None
    }
    if not official or not seal_odds:
        return None
    mismatched = []
    for horse, value in official.items():
        seen = seal_odds.get(horse)
        try:
            same = seen is not None and abs(float(seen) - float(value)) < ODDS_MATCH_EPS
        except (TypeError, ValueError):
            same = False
        if not same:
            mismatched.append(horse)
    return {
        "incomplete": bool(mismatched),
        "mismatched": sorted(mismatched, key=horse_sort_key),
        "checked": len(official),
    }


def _winners(race: Mapping[str, Any], pool: str) -> set[str] | None:
    rows = (race.get("payouts") or {}).get(pool) or []
    keys = {combo_key(str(r.get("combo") or "")) for r in rows}
    keys.discard(None)
    return keys or None  # type: ignore[return-value]


def hit_counts(ranked: Iterable[str], pool: str, race: Mapping[str, Any]) -> tuple[int, int] | None:
    """(hits, sample) for one board in one race, or None when not countable."""
    picks = [str(h) for h in ranked]
    winners = _winners(race, pool)
    if not picks or winners is None:
        return None
    gone = withdrawn_of(race)
    if pool == "WIN":
        live = [h for h in picks[:2] if h not in gone]
        return (int(any(h in winners for h in live)), 1) if live else None
    if pool == "PLACE":
        live = [h for h in picks[:3] if h not in gone]
        return (sum(h in winners for h in live), len(live)) if live else None
    pairs = [
        combo_key(",".join(pair))
        for pair in combinations(picks[:3], 2)
        if not gone.intersection(pair)
    ]
    if not pairs:
        return None
    return int(any(p in winners for p in pairs)), 1


def empty_hits() -> dict[str, int]:
    return {"hits": 0, "sample": 0, "paired_hits": 0, "paired_sample": 0,
            "base_hits": 0, "base_sample": 0}


def add_hits(acc: dict[str, int], ranked: list[str], baseline: list[str], pool: str, race: Mapping[str, Any]) -> None:
    own = hit_counts(ranked, pool, race)
    if own is None:
        return
    acc["hits"] += own[0]
    acc["sample"] += own[1]
    base = hit_counts(baseline, pool, race)
    if base is None:
        return
    acc["paired_hits"] += own[0]
    acc["paired_sample"] += own[1]
    acc["base_hits"] += base[0]
    acc["base_sample"] += base[1]


def _rate(hits: int, sample: int) -> float | None:
    return hits / sample if sample else None


def finalize_hits(acc: Mapping[str, int]) -> dict[str, Any]:
    base = _rate(acc["base_hits"], acc["base_sample"])
    paired = _rate(acc["paired_hits"], acc["paired_sample"])
    return {
        "hit_count": acc["hits"],
        "hit_sample": acc["sample"],
        "hit_rate": _rate(acc["hits"], acc["sample"]),
        "baseline_hit_rate": base,
        "baseline_sample": acc["base_sample"],
        "vs_baseline": None if base is None or paired is None else paired - base,
    }
