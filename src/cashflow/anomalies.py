"""Sudden inflow events from raw adjacent snapshots.

Ranks horses by how often a short interval jumped versus that horse's own
recent baseline and its share of the field — not by cumulative amount.
Curves, checkpoints, and the cumulative leaderboard are not inputs.
"""

from __future__ import annotations

from statistics import median
from typing import Any

from .attribution import attribute_pla_delta, attribute_win_delta
from .leaderboard import looks_sealed, race_state_for
from .lifecycle import should_attribute
from .models import OddsSnapshot, parse_fetched_at
from .ranking import SHORTEN_EPS

DISCLAIMER = (
    "estimated from WIN+PLA pool + odds; not official per-horse investment"
)

# Intervals longer than this are too coarse to call a jump "sudden".
# Far cadence is 5 min; allow slack for throttle and one missed cycle.
MAX_SHORT_INTERVAL_SEC = 12 * 60
BASELINE_LOOKBACK = 4
MIN_BASELINE = 2
SELF_RATE_RATIO = 2.0
SHARE_RATIO = 2.0
SHARE_LIFT = 0.03

COUNT_HINT_ZH = (
    "顯示每匹馬被判定為突發流入的次數，以及最新獨贏／位置賠率。"
    "時間窗由本場第一幀到現在，直至封盤。"
    "排名按突發次數由多到少，次數相同則較近一次突發在前；不是累積金額。"
    "突發指短間隔內該馬 ΔWIN+ΔPLA 相對自身近期基線、且佔全場流入份額跳升。"
    "門檻是相對的，不是固定金額。"
)
LIVE_HINT_ZH = (
    "顯示最新一段短間隔剛出現突發跳升的馬，並列出時間、ΔWIN、ΔPLA，"
    "以及獨贏賠率有沒有縮短。時間窗只看最新一段間隔。"
    "這不是金額排名：依馬號列出；最新一段不再是跳升就會下榜。"
)


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    return float(median(values))


def _horse_key(horse: str) -> tuple[int, str]:
    return (int(horse), horse) if horse.isdigit() else (10**9, horse)


def _duration_sec(t1: str, t2: str) -> float:
    try:
        return max(
            0.0,
            (parse_fetched_at(t2) - parse_fetched_at(t1)).total_seconds(),
        )
    except (TypeError, ValueError):
        return 0.0


def _latest_date_snaps(
    snapshots: list[OddsSnapshot], *, date_id: int | None
) -> list[OddsSnapshot]:
    snaps = list(snapshots)
    if date_id is not None:
        snaps = [s for s in snaps if s.date_id == date_id]
    elif snaps:
        ids = [s.date_id for s in snaps if s.date_id is not None]
        if ids:
            latest = max(ids)
            snaps = [s for s in snaps if s.date_id == latest]
    snaps.sort(key=lambda s: s.fetched_at)
    return snaps


def _through_seal(snapshots: list[OddsSnapshot]) -> list[OddsSnapshot]:
    """Keep frames from the first snapshot through the 封盤 frame."""
    if not snapshots:
        return []
    out: list[OddsSnapshot] = []
    for snap in snapshots:
        out.append(snap)
        if snap.lifecycle in {"SEALED", "CLOSED"}:
            break
        if looks_sealed(out) and snap.lifecycle not in {"CLOSED"}:
            break
    return out


def _interval_rows(
    t1: OddsSnapshot, t2: OddsSnapshot
) -> dict[str, Any] | None:
    """Per-horse ΔWIN+ΔPLA for one adjacent raw pair, or None if unusable."""
    life = t2.lifecycle or t1.lifecycle
    if life in {"SEALED", "CLOSED"} or not should_attribute(life):
        return None
    win_d = attribute_win_delta(t1, t2, skip_unchanged=False)
    pla_d = attribute_pla_delta(t1, t2, skip_unchanged=False)
    if win_d is None and pla_d is None:
        return None
    flags = []
    for delta in (win_d, pla_d):
        if delta is None:
            continue
        for flag in delta.flags:
            if flag not in flags:
                flags.append(flag)
    if "field_changed" in flags or "odds_lag" in flags or "sealed" in flags:
        return None

    win_by = {h.horse: h for h in (win_d.horses if win_d else [])}
    pla_by = {h.horse: h for h in (pla_d.horses if pla_d else [])}
    horses = sorted(set(win_by) | set(pla_by), key=_horse_key)
    duration = _duration_sec(t1.fetched_at, t2.fetched_at)
    rows: dict[str, dict[str, float]] = {}
    field_inflow = 0.0
    for horse in horses:
        dw = win_by[horse].delta_investment_est if horse in win_by else 0.0
        dp = pla_by[horse].delta_investment_est if horse in pla_by else 0.0
        inflow = max(dw, 0.0) + max(dp, 0.0)
        field_inflow += inflow
        odds_t1 = t1.win.get(horse)
        odds_t2 = t2.win.get(horse)
        rows[horse] = {
            "delta_win": dw,
            "delta_pla": dp,
            "inflow": inflow,
            "odds_win_t1": odds_t1 if odds_t1 is not None else 0.0,
            "odds_win_t2": odds_t2 if odds_t2 is not None else 0.0,
        }
    if field_inflow <= 0:
        return None
    for horse, row in rows.items():
        row["share"] = row["inflow"] / field_inflow
        row["rate"] = row["inflow"] / max(duration, 1.0)
    return {
        "t1": t1.fetched_at,
        "t2": t2.fetched_at,
        "duration_sec": duration,
        "short": duration <= MAX_SHORT_INTERVAL_SEC,
        "field_inflow": field_inflow,
        "horses": rows,
        "flags": flags,
    }


def _is_jump(
    current: dict[str, float],
    history: list[dict[str, float]],
) -> bool:
    if current["inflow"] <= 0 or len(history) < MIN_BASELINE:
        return False
    recent = history[-BASELINE_LOOKBACK:]
    share_base = _median([h["share"] for h in recent])
    rate_base = _median([h["rate"] for h in recent])
    share = current["share"]
    rate = current["rate"]
    # Share versus the horse's own recent share stops a smooth favorite, and a
    # field-wide pool tick, from counting. Rate versus the horse's own baseline
    # catches a short burst even when the absolute amount stays smaller than
    # the favorite's ordinary inflow.
    share_jump = share >= max(share_base * SHARE_RATIO, share_base + SHARE_LIFT)
    if rate_base <= 0:
        rate_jump = current["inflow"] > 0
    else:
        rate_jump = rate >= rate_base * SELF_RATE_RATIO
    return bool(share_jump and rate_jump)


def _win_shortened(odds_t1: float | None, odds_t2: float | None) -> bool:
    if odds_t1 is None or odds_t2 is None or odds_t1 <= 0:
        return False
    return odds_t2 < odds_t1 * (1.0 - SHORTEN_EPS)


def build_anomaly_boards(
    snapshots: list[OddsSnapshot],
    *,
    date_id: int | None = None,
) -> dict[str, Any]:
    """Count board + live jump board from raw snapshots of one scene."""
    snaps = _through_seal(_latest_date_snaps(snapshots, date_id=date_id))
    resolved_date = date_id
    if resolved_date is None and snaps:
        resolved_date = snaps[-1].date_id

    life = snaps[-1].lifecycle if snaps else "SKIP"
    if snaps and looks_sealed(snaps) and life != "CLOSED":
        life = "SEALED"
    race_state, message = race_state_for(life, snaps) if snaps else ("unknown", None)

    # Quiet intervals only: prior bursts must not raise the baseline and hide
    # the next sudden jump on the same horse.
    quiet: dict[str, list[dict[str, float]]] = {}
    seen: dict[str, int] = {}
    events: dict[str, list[dict[str, Any]]] = {}
    intervals: list[dict[str, Any]] = []

    for t1, t2 in zip(snaps, snaps[1:]):
        row = _interval_rows(t1, t2)
        if row is None:
            continue
        intervals.append(row)
        if not row["short"]:
            # Long collapsed gaps cannot support a sudden-jump count.
            for horse, cur in row["horses"].items():
                quiet.setdefault(horse, []).append(cur)
                seen[horse] = seen.get(horse, 0) + 1
            continue
        for horse, cur in row["horses"].items():
            prior = quiet.setdefault(horse, [])
            seen[horse] = seen.get(horse, 0) + 1
            # Need MIN_BASELINE earlier intervals before a jump can be judged.
            ready = seen[horse] > MIN_BASELINE and len(prior) >= MIN_BASELINE
            if ready and _is_jump(cur, prior):
                odds_t1 = t1.win.get(horse)
                odds_t2 = t2.win.get(horse)
                events.setdefault(horse, []).append(
                    {
                        "horse": horse,
                        "t": row["t2"],
                        "delta_win": round(cur["delta_win"], 2),
                        "delta_pla": round(cur["delta_pla"], 2),
                        "win_odds_shortened": _win_shortened(odds_t1, odds_t2),
                        "odds_win_t1": odds_t1,
                        "odds_win_t2": odds_t2,
                    }
                )
            else:
                prior.append(cur)

    last = snaps[-1] if snaps else None
    ranked = []
    for horse, evs in events.items():
        if not evs:
            continue
        ranked.append(
            {
                "horse": horse,
                "event_count": len(evs),
                "last_event_at": evs[-1]["t"],
                "odds_win": None if last is None else last.win.get(horse),
                "odds_pla": None if last is None else last.pla.get(horse),
            }
        )
    ranked.sort(
        key=lambda r: (
            -int(r["event_count"]),
            -(
                parse_fetched_at(r["last_event_at"]).timestamp()
                if r["last_event_at"]
                else 0.0
            ),
            _horse_key(str(r["horse"])),
        )
    )
    count_board = []
    for i, row in enumerate(ranked, start=1):
        count_board.append({"rank": i, **row})

    live_board: list[dict[str, Any]] = []
    latest = intervals[-1] if intervals else None
    if latest is not None and latest["short"]:
        latest_t = latest["t2"]
        for horse, evs in events.items():
            if evs and evs[-1]["t"] == latest_t:
                live_board.append(evs[-1])
        live_board.sort(key=lambda r: _horse_key(str(r["horse"])))

    return {
        "scene_num": snaps[-1].scene_num if snaps else None,
        "date_id": resolved_date,
        "lifecycle": life,
        "race_state": race_state,
        "message": message,
        "snapshot_count": len(snaps),
        "interval_count": len(intervals),
        "rank_basis": "sudden_inflow_event_count",
        "cumulative_amount_ranked": False,
        "count_hint_zh": COUNT_HINT_ZH,
        "live_hint_zh": LIVE_HINT_ZH,
        "count_board": count_board,
        "live_board": live_board,
        "latest_interval": (
            None
            if latest is None
            else {
                "t1": latest["t1"],
                "t2": latest["t2"],
                "duration_sec": round(float(latest["duration_sec"]), 3),
                "short": bool(latest["short"]),
            }
        ),
        "disclaimer": DISCLAIMER,
        "sealed_zh": "封盤" if race_state == "sealed" or life == "SEALED" else None,
    }
