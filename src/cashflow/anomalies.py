"""Sudden inflow events from fixed time buckets.

Ranks horses by how often one time bucket's money inflow reaches an
absolute money threshold. Inflow is ΔWIN+ΔPLA, plus 連贏 and 位置Q when
both frames have stored combination odds. The threshold follows the
nominal poll gap and scales when the actual gap differs. A large-inflow
warning is the same interval exceeding four times that scaled threshold.

Curves, checkpoints, and the cumulative leaderboard are not inputs.
The trigger is not a ratio of the horse's own recent baseline.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from .attribution import attribute_pla_delta, attribute_win_delta
from .combo_inflow import combo_delta, combo_ready
from .index_cache import interval_cached
from .leaderboard import race_state_for
from .lifecycle import (
    estimate_minutes_from_time_bar,
    should_attribute,
)
from .models import OddsSnapshot, parse_fetched_at
from .ranking import SHORTEN_EPS, combined_amount, present_horses
from .sampling import LATE_BUCKET_SEC, SamplePoint, sample_grid
from .seal import attribution_lifecycle, effective_lifecycle, sealed_view, through_seal

DISCLAIMER = (
    "estimated from WIN+PLA (+QIN+QPL when stored) pool + odds; "
    "not official per-horse investment"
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

BURST_THRESHOLDS_ZH = (
    "每格門檻：T-120 前每 5 分鐘 $100,000；T-120 至 T-30 每 2 分鐘 $100,000；"
    "T-30 至 T-5 每 30 秒 $40,000；T-5 至 T-3 每 30 秒 $60,000；T-3 至封盤每 30 秒 $675,000。"
)
COUNT_HINT_ZH = (
    "顯示每匹馬的突發流入指數、大額流入次數、大額金額，以及最新獨贏／位置賠率。"
    "時間窗由基準幀到現在，直至封盤。缺少組合賠率時按獨贏＋位置。"
    "排名按突發次數由多到少，次數相同則大額次數較多者在前，再比最近一次；不是累積金額。"
    "突發指一個固定時間格內該馬全彩池流入（獨贏＋位置，有組合賠率時加連贏和位置Q）達到該時段的金額門檻。孖寶獨立，不計入。"
    + BURST_THRESHOLDS_ZH
    + "同一段金額超過該門檻 4 倍，另記大額流入。"
    "門檻是絕對金額，不是該馬自己基數的比例。"
)
LIVE_HINT_ZH = (
    "顯示最新一個固定時間格剛達到突發金額門檻的馬，並列出時間、ΔWIN、ΔPLA、連贏和位置Q、合計，"
    "以及是否大額流入、獨贏賠率有沒有落飛。時間窗只看最新一個時間格，直至封盤。缺少組合賠率時合計仍是獨贏＋位置。孖寶獨立，不計入。"
    "排名規則：按該格合計金額由大至小，金額相同時再按馬號。最新一段不再達標就會下榜。"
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


# Minutes to post -> nominal gap used to pick a threshold. Kept apart from the
# polling schedule so that changing how often data is fetched leaves scoring alone.
_NOMINAL_GAPS = ((120, 300.0), (30, 120.0), (15, 15.0), (5, 10.0), (3, 5.0))


def _nominal_gap_for(minutes: float) -> float:
    for limit, gap in _NOMINAL_GAPS:
        if minutes > limit:
            return gap
    return 2.0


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
        return _nominal_gap_for(minutes)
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
    """Per-horse inflow for one adjacent raw pair, or None if unusable."""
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

    combo_by, _ = combo_delta(t1, t2)
    combo_used = combo_ready(t1, t2)
    win_by = {h.horse: h for h in (win_d.horses if win_d else [])}
    pla_by = {h.horse: h for h in (pla_d.horses if pla_d else [])}
    horses = sorted(set(win_by) | set(pla_by) | set(combo_by), key=_horse_key)
    duration = _duration_sec(t1.fetched_at, t2.fetched_at)
    rows: dict[str, dict[str, float]] = {}
    field_inflow = 0.0
    for horse in horses:
        dw = win_by[horse].delta_investment_est if horse in win_by else 0.0
        dp = pla_by[horse].delta_investment_est if horse in pla_by else 0.0
        dc = combo_by.get(horse, 0.0) if combo_used else 0.0
        # Same combined amount as interval ranking.
        inflow = combined_amount(dw, dp, delta_combo=dc)
        field_inflow += max(inflow, 0.0)
        odds_t1 = t1.win.get(horse)
        odds_t2 = t2.win.get(horse)
        row = {
            "delta_win": dw,
            "delta_pla": dp,
            "inflow": inflow,
            "odds_win_t1": odds_t1 if odds_t1 is not None else 0.0,
            "odds_win_t2": odds_t2 if odds_t2 is not None else 0.0,
        }
        if combo_used:
            row["delta_combo"] = dc
        rows[horse] = row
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


def _event_log(events: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Burst and large-inflow records, newest first. Display only."""
    rows: list[dict[str, Any]] = []
    for evs in events.values():
        rows.extend(evs)
    rows.sort(
        key=lambda row: (str(row.get("t") or ""), _horse_key(str(row.get("horse") or ""))),
        reverse=True,
    )
    return rows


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
        row = interval_cached(
            "burst_bucket", snaps[start], snaps[point.index],
            lambda: bucket_interval(snaps, start, point, post_dt),
            (point.bucket_sec, post_dt),
        )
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
                    **(
                        {}
                        if "delta_combo" not in cur
                        else {"delta_combo": round(cur["delta_combo"], 2)}
                    ),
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
    ranked = []
    present = present_horses(last)
    for horse, evs in events.items():
        if not evs or (present is not None and horse not in present):
            continue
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
                "odds_win": None if last is None else last.win.get(horse),
                "odds_pla": None if last is None else last.pla.get(horse),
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
        live_board.sort(
            key=lambda r: (
                -float(r["amount"]),
                _horse_key(str(r["horse"])),
            )
        )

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
        "large_board": large_board,
        "live_board": live_board,
        "events": _event_log(events),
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
