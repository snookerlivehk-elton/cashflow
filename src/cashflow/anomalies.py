"""Sudden inflow events from fixed time buckets.

Ranks horses by how often one time bucket's ΔWIN+ΔPLA reaches an
absolute money threshold. The threshold follows the nominal poll gap and
scales when the actual gap differs. A large-inflow warning is the same
interval exceeding four times that scaled threshold.

Curves, checkpoints, and the cumulative leaderboard are not inputs.
The trigger is not a ratio of the horse's own recent baseline.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from .attribution import attribute_pla_delta, attribute_win_delta
from .leaderboard import race_state_for
from .lifecycle import (
    cadence_for_minutes_to_post,
    estimate_minutes_from_time_bar,
    should_attribute,
)
from .models import OddsSnapshot, parse_fetched_at
from .ranking import PLA_SCORE_WEIGHT, SHORTEN_EPS, combined_amount
from .sampling import LATE_BUCKET_SEC, SamplePoint, sample_grid
from .seal import attribution_lifecycle, effective_lifecycle, sealed_view, through_seal

DISCLAIMER = (
    "estimated from WIN+PLA pool + odds; not official per-horse investment"
)

# Intervals longer than this are too coarse to call a jump "sudden".
# Far cadence is 5 min; allow slack for throttle and one missed cycle.
MAX_SHORT_INTERVAL_SEC = 12 * 60

# Nominal poll gap (seconds) → absolute ΔWIN+ΔPLA threshold.
NOMINAL_THRESHOLDS: dict[float, float] = {
    300.0: 100_000.0,  # 5 min, before T-120
    120.0: 100_000.0,  # 2 min, T-120 to T-30
    15.0: 20_000.0,  # T-30 to T-15
    10.0: 25_000.0,  # T-15 to T-5
    5.0: 30_000.0,  # T-5 to T-3
    2.0: 45_000.0,  # T-3 until 封盤
}
# Fixed 30-second bucket thresholds that replace the scaled value.
LATE_BUCKET_THRESHOLDS: dict[float, float] = {
    10.0: 40_000.0,  # T-15 to T-5
    5.0: 60_000.0,  # T-5 to T-3
}
LARGE_INFLOW_MULTIPLE = 4.0
# Before T-30, time_bar is often all off. Split 5 min vs 2 min by gap length
# only when the scene has not yet shown the 30-minute flag.
SPARSE_GAP_SPLIT_SEC = 210.0

COUNT_HINT_ZH = (
    "由基準幀到現在（直至封盤），按突發流入指數排名。"
    "突發指一個固定時間格內該馬 ΔWIN+ΔPLA 達到按格子長度縮放後的金額門檻。"
    "同一段金額超過該門檻 4 倍，另記大額流入。"
    "門檻是絕對金額，不是該馬自己基數的比例。此榜不是累積金額排名。"
    "獨贏賠率若為本場當前最短（大熱；並列最短則全部標紅），以紅底標示。"
    "累計資金排名為本場第一幀到現在或封盤的 ΔWIN+ΔPLA 名次；前四名以不同顏色標出。"
)
LIVE_HINT_ZH = (
    "最新一段間隔剛達到突發金額門檻的馬。顯示時間、ΔWIN、ΔPLA、合計，"
    "以及是否大額流入、獨贏賠率有沒有縮短。最新一段不再達標就會下榜。"
)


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
    """Keep frames from the first snapshot through the 封盤 anchor."""
    return through_seal(snapshots)


def scheduled_post_time(snapshots: list[OddsSnapshot]):
    """Estimate post time from the first time_bar 30-minute flag, else None."""
    for snap in snapshots:
        flag = (snap.time_bar or {}).get("30")
        if flag is not None and int(flag) == 1:
            try:
                return parse_fetched_at(snap.fetched_at) + timedelta(minutes=30)
            except (TypeError, ValueError):
                return None
    return None


def nominal_gap_sec(
    snap: OddsSnapshot,
    duration_sec: float,
    *,
    post_dt=None,
) -> float:
    """Nominal poll gap for this frame, in seconds."""
    minutes: float | None = None
    if post_dt is not None:
        try:
            ts = parse_fetched_at(snap.fetched_at)
            if ts.tzinfo is None and post_dt.tzinfo is not None:
                ts = ts.replace(tzinfo=post_dt.tzinfo)
            elif ts.tzinfo is not None and post_dt.tzinfo is None:
                post_dt = post_dt.replace(tzinfo=ts.tzinfo)
            minutes = (post_dt - ts).total_seconds() / 60.0
        except (TypeError, ValueError):
            minutes = None
    if minutes is None:
        minutes = estimate_minutes_from_time_bar(snap.time_bar)
    if minutes is not None:
        gap = float(
            cadence_for_minutes_to_post(
                minutes, lifecycle=attribution_lifecycle(snap.lifecycle), time_bar=snap.time_bar
            )
        )
        if gap in NOMINAL_THRESHOLDS:
            return gap
    life = attribution_lifecycle(snap.lifecycle) or ""
    if life == "AT_POST":
        return 2.0
    if life == "NEAR":
        return 5.0
    if life == "LATE":
        return 10.0
    # OPEN, and T-30 has not been observed yet: 5 min vs 2 min.
    if duration_sec >= SPARSE_GAP_SPLIT_SEC:
        return 300.0
    return 120.0


def scaled_threshold(nominal_sec: float, actual_sec: float) -> float:
    """Scale the nominal money threshold by actual gap / nominal gap."""
    base = NOMINAL_THRESHOLDS.get(float(nominal_sec))
    if base is None:
        # Nearest known cadence, so an unexpected gap still gets a money bar.
        nominal_sec = min(NOMINAL_THRESHOLDS, key=lambda g: abs(g - float(nominal_sec)))
        base = NOMINAL_THRESHOLDS[nominal_sec]
    if nominal_sec <= 0 or actual_sec <= 0:
        return float(base)
    return float(base) * (float(actual_sec) / float(nominal_sec))


def _interval_rows(
    t1: OddsSnapshot, t2: OddsSnapshot
) -> dict[str, Any] | None:
    """Per-horse ΔWIN+ΔPLA for one adjacent raw pair, or None if unusable."""
    life = attribution_lifecycle(t2.lifecycle or t1.lifecycle)
    if not should_attribute(life):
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
        # Same combined amount as interval ranking: signed ΔWIN+ΔPLA.
        inflow = combined_amount(dw, dp)
        field_inflow += max(inflow, 0.0)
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
    return {
        "t1": t1.fetched_at,
        "t2": t2.fetched_at,
        "duration_sec": duration,
        "short": duration <= MAX_SHORT_INTERVAL_SEC,
        "field_inflow": field_inflow,
        "horses": rows,
        "flags": flags,
    }


def bucket_interval(
    snaps: list[OddsSnapshot], start: int, point: SamplePoint, post_dt
) -> dict[str, Any] | None:
    """Inflow across one time bucket with its scaled burst threshold."""
    t1, t2 = snaps[start], snaps[point.index]
    row = _interval_rows(t1, t2)
    if row is None:
        return None
    nominal = nominal_gap_sec(t2, float(point.bucket_sec), post_dt=post_dt)
    row["nominal_gap_sec"] = nominal
    row["bucket_sec"] = point.bucket_sec
    if point.bucket_sec == LATE_BUCKET_SEC and nominal in LATE_BUCKET_THRESHOLDS:
        row["threshold"] = LATE_BUCKET_THRESHOLDS[nominal]
    else:
        row["threshold"] = scaled_threshold(nominal, float(point.bucket_sec))
    return row


def _win_shortened(odds_t1: float | None, odds_t2: float | None) -> bool:
    if odds_t1 is None or odds_t2 is None or odds_t1 <= 0:
        return False
    return odds_t2 < odds_t1 * (1.0 - SHORTEN_EPS)


def _usable_win_odds(odds: float | None) -> bool:
    return odds is not None and odds > 0


def _favorite_win_odds(win: dict[str, float]) -> float | None:
    """Shortest current WIN odds in the scene; ties share the same favorite mark."""
    prices = [float(o) for o in win.values() if _usable_win_odds(o)]
    if not prices:
        return None
    return min(prices)


def _is_favorite_odds(odds: float | None, favorite_odds: float | None) -> bool:
    if not _usable_win_odds(odds) or favorite_odds is None:
        return False
    return abs(float(odds) - float(favorite_odds)) <= 1e-9


def _scene_cumulative_amounts(
    snaps: list[OddsSnapshot],
    *,
    pla_weight: float = PLA_SCORE_WEIGHT,
) -> dict[str, float]:
    """Cumulative ΔWIN+ΔPLA from the first snapshot through now / 封盤.

    ``snaps`` must already end at the 封盤 anchor.
    """
    cum_win: dict[str, float] = {}
    cum_pla: dict[str, float] = {}
    for t1, t2 in zip(snaps, snaps[1:]):
        d_win = attribute_win_delta(t1, t2)
        d_pla = attribute_pla_delta(t1, t2)
        if (
            d_win is not None
            and "field_changed" not in d_win.flags
            and "odds_lag" not in d_win.flags
        ):
            for h in d_win.horses:
                cum_win[h.horse] = cum_win.get(h.horse, 0.0) + h.delta_investment_est
        if (
            d_pla is not None
            and "field_changed" not in d_pla.flags
            and "odds_lag" not in d_pla.flags
        ):
            for h in d_pla.horses:
                cum_pla[h.horse] = cum_pla.get(h.horse, 0.0) + h.delta_investment_est
    horses = set(cum_win) | set(cum_pla)
    if snaps:
        horses |= set(snaps[-1].win)
    return {
        h: combined_amount(
            cum_win.get(h, 0.0), cum_pla.get(h, 0.0), pla_weight=pla_weight
        )
        for h in horses
    }


def _scene_cumulative_ranks(amounts: dict[str, float]) -> dict[str, int]:
    ordered = sorted(
        amounts.items(),
        key=lambda item: (-float(item[1]), _horse_key(str(item[0]))),
    )
    return {horse: i for i, (horse, _amt) in enumerate(ordered, start=1)}


def build_anomaly_boards(
    snapshots: list[OddsSnapshot],
    *,
    date_id: int | None = None,
) -> dict[str, Any]:
    """Count board + live jump board from raw snapshots of one scene."""
    all_snaps, seal = sealed_view(_latest_date_snaps(snapshots, date_id=date_id))
    grid = sample_grid(all_snaps, seal=seal)
    snaps = all_snaps[: grid.end + 1]
    resolved_date = date_id
    if resolved_date is None and snaps:
        resolved_date = snaps[-1].date_id

    life = effective_lifecycle(all_snaps, seal)
    race_state, message = race_state_for(life, all_snaps) if all_snaps else ("unknown", None)
    post_dt = grid.post_dt

    events: dict[str, list[dict[str, Any]]] = {}
    intervals: list[dict[str, Any]] = []

    for start, point in grid.intervals():
        row = bucket_interval(snaps, start, point, post_dt)
        if row is None:
            continue
        t1, t2 = snaps[start], snaps[point.index]
        nominal = row["nominal_gap_sec"]
        threshold = row["threshold"]
        intervals.append(row)
        if not row["short"]:
            # Long collapsed gaps cannot support a sudden-jump count.
            continue
        for horse, cur in row["horses"].items():
            amount = float(cur["inflow"])
            if amount < threshold:
                continue
            large = amount > threshold * LARGE_INFLOW_MULTIPLE
            odds_t1 = t1.win.get(horse)
            odds_t2 = t2.win.get(horse)
            events.setdefault(horse, []).append(
                {
                    "horse": horse,
                    "t": row["t2"],
                    "delta_win": round(cur["delta_win"], 2),
                    "delta_pla": round(cur["delta_pla"], 2),
                    "amount": round(amount, 2),
                    "threshold": round(threshold, 2),
                    "nominal_gap_sec": nominal,
                    "duration_sec": round(float(row["duration_sec"]), 3),
                    "large_inflow": large,
                    "win_odds_shortened": _win_shortened(odds_t1, odds_t2),
                    "odds_win_t1": odds_t1,
                    "odds_win_t2": odds_t2,
                }
            )

    last = snaps[-1] if snaps else None
    favorite_odds = None if last is None else _favorite_win_odds(last.win)
    cum_amounts = _scene_cumulative_amounts(snaps)
    cum_ranks = _scene_cumulative_ranks(cum_amounts)
    ranked = []
    for horse, evs in events.items():
        if not evs:
            continue
        odds_win = None if last is None else last.win.get(horse)
        cum_rank = cum_ranks.get(horse)
        large_evs = [e for e in evs if e["large_inflow"]]
        last_large = large_evs[-1] if large_evs else None
        ranked.append(
            {
                "horse": horse,
                "event_count": len(evs),
                "large_count": len(large_evs),
                "last_large_amount": None if last_large is None else last_large["amount"],
                "max_large_amount": (
                    None
                    if not large_evs
                    else round(max(float(e["amount"]) for e in large_evs), 2)
                ),
                "last_large_at": None if last_large is None else last_large["t"],
                "last_event_at": evs[-1]["t"],
                "odds_win": odds_win,
                "odds_pla": None if last is None else last.pla.get(horse),
                "favorite": _is_favorite_odds(odds_win, favorite_odds),
                "cum_rank": cum_rank,
                "cum_amount": (
                    None if horse not in cum_amounts else round(cum_amounts[horse], 2)
                ),
                "cum_top4": bool(cum_rank is not None and cum_rank <= 4),
            }
        )
    ranked.sort(
        key=lambda r: (
            -int(r["event_count"]),
            -int(r["large_count"]),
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

    large_board = [
        {
            "rank": i,
            "horse": row["horse"],
            "large_count": row["large_count"],
            "event_count": row["event_count"],
            "last_large_amount": row["last_large_amount"],
            "max_large_amount": row["max_large_amount"],
            "last_large_at": row["last_large_at"],
            "odds_win": row["odds_win"],
            "odds_pla": row["odds_pla"],
        }
        for i, row in enumerate(
            sorted(
                (r for r in count_board if int(r["large_count"]) > 0),
                key=lambda r: (
                    -int(r["large_count"]),
                    -int(r["event_count"]),
                    _horse_key(str(r["horse"])),
                ),
            ),
            start=1,
        )
    ]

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
        "threshold_basis": "absolute_delta_win_plus_delta_pla",
        "large_inflow_multiple": LARGE_INFLOW_MULTIPLE,
        "late_bucket_thresholds": {
            str(int(gap)): amount for gap, amount in LATE_BUCKET_THRESHOLDS.items()
        },
        "nominal_thresholds": {
            str(int(gap)): amount for gap, amount in NOMINAL_THRESHOLDS.items()
        },
        "count_hint_zh": COUNT_HINT_ZH,
        "live_hint_zh": LIVE_HINT_ZH,
        "count_board": count_board,
        "favorite_win_odds": favorite_odds,
        "favorite_horses": (
            []
            if last is None or favorite_odds is None
            else [
                horse
                for horse, odds in sorted(
                    last.win.items(), key=lambda kv: _horse_key(str(kv[0]))
                )
                if _is_favorite_odds(odds, favorite_odds)
            ]
        ),
        "cum_top4": [
            horse
            for horse, rank in sorted(cum_ranks.items(), key=lambda kv: kv[1])
            if rank <= 4
        ],
        "large_board": large_board,
        "live_board": live_board,
        "latest_interval": (
            None
            if latest is None
            else {
                "t1": latest["t1"],
                "t2": latest["t2"],
                "duration_sec": round(float(latest["duration_sec"]), 3),
                "short": bool(latest["short"]),
                "nominal_gap_sec": latest.get("nominal_gap_sec"),
                "threshold": (
                    None
                    if latest.get("threshold") is None
                    else round(float(latest["threshold"]), 2)
                ),
            }
        ),
        "disclaimer": DISCLAIMER,
        "sealed_zh": "封盤" if race_state == "sealed" or life == "SEALED" else None,
    }
