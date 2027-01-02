"""Display-only funds table: one horse per row, category amounts as scores.

Scores are estimated category holdings converted at 1萬 = 0.1分
(score = amount / 100,000). Official indices, burst thresholds and
scoring_version are not used as inputs for ranking and are not changed.

連贏 and 位置Q appear per horse only when that frame has stored combination
odds. Missing combo odds leave those cells empty. 孖寶上 and 孖寶下 stay empty
until each node has combination odds. 熱錢 does not add 孖寶.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .anomalies import (
    LATE_BUCKET_THRESHOLDS,
    MAX_SHORT_INTERVAL_SEC,
    nominal_gap_sec,
    scaled_threshold,
)
from .attribution import (
    attribute_pla_delta,
    attribute_win_delta,
    implied_investments,
    interval_holding_deltas,
)
from .checkpoints import SEALED_LABEL, resolve_post_time
from .consensus import METHOD_LABELS, consensus_from_boards
from .curves import DEFAULT_LATE_WINDOW_SEC
from .index_boards import odds_above_one
from .index_cache import (
    cached,
    cached_anomaly_boards,
    cached_checkpoint_board,
    cached_index_boards,
    cached_rank_points,
)
from .leaderboard import DISCLAIMER, build_live_leaderboard, race_state_for
from .lifecycle import estimate_minutes_from_time_bar
from .models import OddsSnapshot, parse_fetched_at
from .money_list import inflow_mark
from .parse import HKT
from .ranking import horse_sort_key
from .result_store import ResultStore, default_results_dir
from .sampling import (
    BASELINE_PENDING_ZH,
    FAR_BUCKET_SEC,
    LATE_BUCKET_SEC,
    resolve_baseline,
    sample_grid,
    scene_post_time,
    snapshot_time,
)
from .seal import effective_lifecycle, sealed_view

# 1萬 = 0.1分 → 10萬 = 1分.
SCORE_DIVISOR = 100_000.0

HINT_ZH = (
    "展示用資金表，每匹馬一行。分數由該分類估算持份換算：1萬＝0.1分。"
    "個位數顯示一位小數，兩位數或以上四捨五入為整數。"
    "上方是該場獨贏、位置、連贏、位置Q 累計投注額。"
    "熱錢是該馬獨贏、位置、連贏、位置Q、孖寶的估算投注額直接加總，再按 1萬＝0.1分 顯示。"
    "孖寶還沒有每個節點組合賠率，加總先不加孖寶。"
    "連贏和位置Q 沒有組合賠率時不顯示每匹馬拆分，這兩類也不加入熱錢。"
    "列表只多顯示獨贏賠率3' 和熱錢3'。"
    "開跑前 5 分鐘以前，對照取不晚於 3 分鐘前的最後一幀已存快照；"
    "開跑前 5 分鐘起，對照取不晚於 30 秒前的最後一幀。"
    "臨場和歷史時間軸用同一套快照時間。沒有可對照幀時顯示「—」。"
    "獨贏、位置賠率以對照幀比較：落飛用上三角，回飛用下三角，持平用「-」。"
    "位置用同一對照規則，但不顯示位置賠率3'。"
    "熱錢和各資金類別以這一段對照判斷。持平或下降不標。"
    "3 分鐘窗：升幅至少 20% 且增加金額達到該時段現行絕對門檻，標異常；升幅至少 80% 且金額達標，標非常異常。"
    "30 秒窗：升幅至少 30% 且金額達標標異常；升幅至少 80% 且金額達標標非常異常。"
    "金額門檻沿用現行各時段絕對門檻。對照間隔超過 12 分鐘不標。"
    "其他資金類別用同一規則對照各自前值，但不展示前值。"
    "正式突發流入指數和突發次數仍用現行絕對金額。"
    "對照欄那一幀在它自己的時刻已有警示時，賠率3' 和熱錢3' 保留那一刻的警示。"
    "落飛指數、位置追趕指數和突發流入指數只在上方指數區；突發流入指數前 6 補上次數。"
    "孖寶上、孖寶下欄先留空，未有每個節點組合賠率前不顯示、不估算。"
    "表上方可用指數選擇看綜合指數、落飛指數及其他指數前 6，按下總覽列出各類前 6，不計入分類分數。"
    "時間軸可選 T30、T15、T10、T5、T3、T2、T1、封盤，左右箭頭每次移動一幀有變化的快照，"
    "顯示該刻已累計的投注額和分數。對照欄和標記跟著該時刻更新。"
    "此表不進入正式綜合指數，也不改突發正式計分。"
)

# Display comparison windows. Official burst buckets stay unchanged.
REF_EARLY_SEC = 180.0
REF_LATE_SEC = 30.0
REF_LATE_FROM_MIN = 5.0
RISE_EARLY_ANOM = 0.20
RISE_LATE_ANOM = 0.30
RISE_SEVERE = 0.80

CATEGORY_KEYS = ("win", "pla", "qin", "qpl")

# Main nodes on the funds-table timeline. Official checkpoints keep T-4.
TIMELINE_OFFSETS_MIN = (30, 15, 10, 5, 3, 2, 1)


def money_to_score(amount: float | None) -> float | None:
    if amount is None:
        return None
    return float(amount) / SCORE_DIVISOR


def format_fund_score(score: float | None) -> str:
    """個位數一位小數；兩位數或以上不顯示小數。四捨五入。"""
    if score is None:
        return "—"
    value = float(score)
    sign = "-" if value < 0 else ""
    magnitude = abs(value)
    one = float(
        Decimal(str(magnitude)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    )
    if one < 10:
        return sign + f"{one:.1f}"
    whole = Decimal(str(magnitude)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return sign + str(int(whole))


def _pool_amount(snap: OddsSnapshot, key: str) -> float | None:
    raw = (snap.pool or {}).get(key)
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value


def _holdings(snap: OddsSnapshot) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {
        "win": implied_investments(snap.win, snap.pool_win),
        "pla": implied_investments(snap.pla, snap.pool_pla),
        "qin": {},
        "qpl": {},
    }
    combo = snap.combo
    if combo is None:
        return out
    qin = combo.money.get("QIN") or {}
    qpl = combo.money.get("QPL") or {}
    out["qin"] = {str(h): float(v) for h, v in qin.items()}
    out["qpl"] = {str(h): float(v) for h, v in qpl.items()}
    return out


def _has_combo_split(snap: OddsSnapshot) -> bool:
    combo = snap.combo
    if combo is None:
        return False
    return bool(combo.money.get("QIN") or combo.money.get("QPL"))


def _inflows(before: OddsSnapshot, after: OddsSnapshot) -> dict[str, dict[str, float]]:
    win_d = attribute_win_delta(before, after, skip_unchanged=False)
    pla_d = attribute_pla_delta(before, after, skip_unchanged=False)
    win = {
        h.horse: h.delta_investment_est
        for h in (win_d.horses if win_d else [])
    }
    pla = {
        h.horse: h.delta_investment_est
        for h in (pla_d.horses if pla_d else [])
    }
    qin: dict[str, float] = {}
    qpl: dict[str, float] = {}
    if before.combo is not None and after.combo is not None:
        for key, pool in (("qin", "QIN"), ("qpl", "QPL")):
            prev = before.combo.money.get(pool) or {}
            now = after.combo.money.get(pool) or {}
            pool_delta = float(after.combo.pools.get(pool, 0.0)) - float(
                before.combo.pools.get(pool, 0.0)
            )
            dest = qin if key == "qin" else qpl
            dest.update(interval_holding_deltas(prev, now, pool_delta))
    return {"win": win, "pla": pla, "qin": qin, "qpl": qpl}


def rise_mark(
    now_money: float | None,
    ref_money: float | None,
    threshold: float | None,
    lookback_sec: float | None,
) -> str | None:
    """Display alert from holding rise. Flat or down stays unmarked."""
    if threshold is None or now_money is None or ref_money is None:
        return None
    increase = float(now_money) - float(ref_money)
    if increase <= 0 or increase < float(threshold):
        return None
    if float(ref_money) <= 0:
        pct = float("inf")
    else:
        pct = increase / float(ref_money)
    need = RISE_LATE_ANOM if lookback_sec is not None and float(lookback_sec) <= REF_LATE_SEC else RISE_EARLY_ANOM
    if pct + 1e-12 < need:
        return None
    return "large" if pct + 1e-12 >= RISE_SEVERE else "burst"


_MARK_UNSET = object()


def _cell(
    money: float | None,
    *,
    inflow: float | None,
    threshold: float | None,
    mark: Any = _MARK_UNSET,
) -> dict[str, Any] | None:
    if money is None:
        return None
    score = money_to_score(money)
    return {
        "money": money,
        "score": score,
        "score_text": format_fund_score(score),
        "inflow": inflow,
        "mark": inflow_mark(inflow, threshold) if mark is _MARK_UNSET else mark,
    }


def _category_money(holdings: dict[str, dict[str, float]], key: str, horse: str, split: bool) -> float | None:
    if key in {"qin", "qpl"} and not split:
        return None
    table = holdings.get(key) or {}
    if horse not in table:
        return None if key in {"qin", "qpl"} else 0.0
    return float(table[horse])


def _sum_cells(
    cells: list[dict[str, Any] | None],
    *,
    threshold: float | None = None,
    mark_from_inflow: bool = False,
) -> dict[str, Any] | None:
    present = [cell for cell in cells if cell is not None]
    if not present:
        return None
    money = sum(float(cell["money"]) for cell in present)
    score = money_to_score(money)
    inflows = [cell.get("inflow") for cell in present if cell.get("inflow") is not None]
    inflow = sum(float(v) for v in inflows) if inflows else None
    if mark_from_inflow:
        mark = inflow_mark(inflow, threshold)
    else:
        marks = [cell.get("mark") for cell in present]
        mark = "large" if "large" in marks else ("burst" if "burst" in marks else None)
    return {
        "money": money,
        "score": score,
        "score_text": format_fund_score(score),
        "inflow": inflow,
        "mark": mark,
    }


def _empty_payload(
    snaps: list[OddsSnapshot],
    *,
    reason: str,
) -> dict[str, Any]:
    life = effective_lifecycle(snaps) if snaps else None
    state, message = race_state_for(life, snaps) if snaps else ("open", None)
    now = snaps[-1] if snaps else None
    return {
        "scene_num": None if now is None else now.scene_num,
        "date_id": None if now is None else now.date_id,
        "race_state": state,
        "message": message,
        "sealed": False,
        "sealed_zh": None,
        "pools": {} if now is None else {
            "WIN": now.pool_win,
            "PLA": now.pool_pla,
            "QIN": _pool_amount(now, "QIN"),
            "QPL": _pool_amount(now, "QPL"),
        },
        "rows": [],
        "window": None,
        "threshold": None,
        "large_threshold": None,
        "has_combos": bool(now and _has_combo_split(now)),
        "empty_reason": reason,
        "hint_zh": HINT_ZH,
        "disclaimer": DISCLAIMER,
        "score_rule_zh": "1萬＝0.1分",
    }


def _minute_key(fetched_at: str) -> str:
    ts = parse_fetched_at(fetched_at)
    return ts.replace(second=0, microsecond=0).isoformat()


def minute_snapshots(snapshots: list[OddsSnapshot]) -> list[dict[str, str]]:
    """Last stored snapshot of each clock minute, through 封盤. Display only."""
    snaps, seal = sealed_view(snapshots)
    if not snaps:
        return []
    end = seal.anchor_index if seal.sealed and seal.anchor_index is not None else len(snaps) - 1
    chosen: dict[str, OddsSnapshot] = {}
    order: list[str] = []
    for snap in snaps[: end + 1]:
        key = _minute_key(snap.fetched_at)
        if key not in chosen:
            order.append(key)
        chosen[key] = snap
    return [
        {
            "minute": key,
            "fetched_at": chosen[key].fetched_at,
            "label": chosen[key].fetched_at[11:16],
        }
        for key in order
    ]


def _frame_content(snap: OddsSnapshot) -> tuple:
    return (
        snap.win,
        snap.pla,
        snap.pool_win,
        snap.pool_pla,
        _pool_amount(snap, "QIN"),
        _pool_amount(snap, "QPL"),
        snap.combo,
    )


def _timeline_start(snaps: list[OddsSnapshot], grid) -> int:
    """First frame whose truncated series already has a baseline."""
    if not grid.fallback:
        return grid.start
    for i in range(grid.start, grid.end + 1):
        if resolve_baseline(snaps[: i + 1], post_dt=grid.post_dt) is not None:
            return i
    return grid.end


def fund_timeline(snapshots: list[OddsSnapshot]) -> dict[str, Any]:
    """Steppable frames and main nodes for the funds-table timeline.

    A frame is a stored snapshot whose odds or pools differ from the one
    before. Nodes count back from 封盤 like the checkpoints; before 封盤 they
    count back from the scheduled post time. Each node shows the last frame
    at or before its time.
    """
    empty = {"anchor": None, "anchor_at": None, "frames": [], "nodes": []}
    snaps, seal = sealed_view(snapshots)
    if not snaps:
        return empty
    grid = sample_grid(snaps, seal=seal)
    if grid.start is None:
        return empty
    start = _timeline_start(snaps, grid)
    frames: list[str] = []
    times: list[float] = []
    prev = None
    for i in range(start, grid.end + 1):
        ts = snapshot_time(snaps[i])
        if ts is None:
            continue
        content = _frame_content(snaps[i])
        if prev is not None and content == prev:
            if i != grid.end:
                continue
            if len(frames) > 1:
                frames.pop()
                times.pop()
        prev = content
        frames.append(snaps[i].fetched_at)
        times.append(ts.timestamp())
    if not frames:
        return empty

    if seal.sealed:
        post, post_iso, anchor = resolve_post_time(snaps)
        post = post if post.tzinfo is not None else post.replace(tzinfo=HKT)
    else:
        post = grid.post_dt if grid.post_dt is not None else scene_post_time(snaps)
        post_iso = None if post is None else post.isoformat()
        anchor = None if post is None else "scheduled"

    nodes: list[dict[str, Any]] = []
    for minutes in TIMELINE_OFFSETS_MIN:
        node = {
            "key": f"T-{minutes}",
            "label": f"T{minutes}",
            "target_at": None,
            "fetched_at": None,
            "status": "pending" if not seal.sealed else "missing",
        }
        if post is not None:
            target = post - timedelta(minutes=minutes)
            node["target_at"] = target.isoformat()
            epoch = target.timestamp()
            if epoch <= times[-1]:
                i = bisect_right(times, epoch) - 1
                if i >= 0:
                    node["fetched_at"] = frames[i]
                    node["status"] = "ready"
                else:
                    node["status"] = "missing"
        nodes.append(node)
    nodes.append({
        "key": SEALED_LABEL,
        "label": "封盤",
        "target_at": post_iso if seal.sealed else None,
        "fetched_at": frames[-1] if seal.sealed else None,
        "status": "ready" if seal.sealed else "pending",
    })
    return {"anchor": anchor, "anchor_at": post_iso, "frames": frames, "nodes": nodes}


def snapshots_through(snapshots: list[OddsSnapshot], at: str | None) -> list[OddsSnapshot]:
    """Snapshots at or before ``at``. Missing ``at`` keeps the full series."""
    if not at:
        return list(snapshots)
    return [snap for snap in snapshots if snap.fetched_at <= at]


def _duration_sec(t1: str, t2: str) -> float:
    try:
        return max(0.0, (parse_fetched_at(t2) - parse_fetched_at(t1)).total_seconds())
    except (TypeError, ValueError):
        return 0.0


def _minutes_to_post(now: OddsSnapshot, post_dt) -> float | None:
    now_ts = snapshot_time(now)
    if post_dt is not None and now_ts is not None:
        post = post_dt if getattr(post_dt, "tzinfo", None) is not None else post_dt.replace(tzinfo=now_ts.tzinfo)
        if now_ts.tzinfo is None:
            now_ts = now_ts.replace(tzinfo=post.tzinfo)
        return (post - now_ts).total_seconds() / 60.0
    return estimate_minutes_from_time_bar(now.time_bar)


def comparison_lookback_sec(now: OddsSnapshot, snaps: list[OddsSnapshot], post_dt=None) -> float:
    """3 minutes before T-5; 30 seconds from T-5 onward. Display only."""
    if post_dt is None:
        post_dt = scene_post_time(snaps)
    minutes = _minutes_to_post(now, post_dt)
    if minutes is not None and minutes <= REF_LATE_FROM_MIN:
        return REF_LATE_SEC
    return REF_EARLY_SEC


def reference_snapshot(
    scope: list[OddsSnapshot],
    now: OddsSnapshot,
    lookback_sec: float,
) -> OddsSnapshot | None:
    """Last stored snapshot at or before ``now`` minus the lookback."""
    now_ts = snapshot_time(now)
    if now_ts is None:
        return None
    target = now_ts - timedelta(seconds=float(lookback_sec))
    chosen = None
    for snap in scope:
        if snap.fetched_at >= now.fetched_at:
            break
        ts = snapshot_time(snap)
        if ts is None:
            continue
        if ts <= target:
            chosen = snap
        else:
            break
    return chosen


def odds_move(now_odds: Any, ref_odds: Any) -> str | None:
    """落飛 fly, 回飛 back, 持平 flat. Missing usable odds stay unmarked."""
    current = odds_above_one(now_odds)
    previous = odds_above_one(ref_odds)
    if current is None or previous is None:
        return None
    if current < previous:
        return "fly"
    if current > previous:
        return "back"
    return "flat"


def _period_threshold(now: OddsSnapshot, grid) -> float | None:
    """Current absolute fund-board threshold. Amount unchanged; window is separate.

    Uses the published period amounts. The 30-second board does not fall back
    to the unscaled $20,000 nominal.
    """
    minutes = _minutes_to_post(now, grid.post_dt)
    if minutes is None:
        minutes = None
    if minutes is not None:
        if minutes > 120:
            return 100_000.0
        if minutes > 30:
            return 100_000.0
        if minutes > 5:
            return 40_000.0
        if minutes > 3:
            return 60_000.0
        return 675_000.0
    bucket_sec = float(grid.points[-1].bucket_sec) if grid.points else float(FAR_BUCKET_SEC)
    nominal = nominal_gap_sec(now, bucket_sec, post_dt=grid.post_dt)
    if bucket_sec == LATE_BUCKET_SEC and nominal in LATE_BUCKET_THRESHOLDS:
        return float(LATE_BUCKET_THRESHOLDS[nominal])
    if bucket_sec == LATE_BUCKET_SEC:
        # 30-second display window: scale the nominal up to 30 seconds, never leave $20,000.
        return float(scaled_threshold(nominal, LATE_BUCKET_SEC))
    return float(scaled_threshold(nominal, bucket_sec))


def _plain_combined(snap: OddsSnapshot, horse: str) -> dict[str, Any] | None:
    hold = _holdings(snap)
    split = _has_combo_split(snap)
    parts = []
    for key in CATEGORY_KEYS:
        money = _category_money(hold, key, horse, split)
        cell = _cell(money, inflow=None, threshold=None)
        if cell is not None and (key in {"win", "pla"} or split):
            parts.append(cell)
    return _sum_cells(parts)


def _replay_meta(
    payload: dict[str, Any],
    minutes: list[dict[str, str]],
    at: str | None,
    timeline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload["minutes"] = minutes
    if timeline is not None:
        payload["timeline"] = timeline
    payload["replay"] = bool(at)
    payload["replay_at"] = at or payload.get("as_of")
    payload["snapshot_zh"] = "該刻累計快照，不重算區間"
    return payload


def _frame_rows(
    snaps: list[OddsSnapshot],
    seal,
    *,
    attach_ref_columns: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rows and comparison meta for the latest frame in ``snaps``."""
    grid = sample_grid(snaps, seal=seal)
    scope = snaps[: grid.end + 1]
    now = scope[grid.end]
    post_dt = grid.post_dt if grid.post_dt is not None else scene_post_time(snaps)
    lookback = comparison_lookback_sec(now, snaps, post_dt)
    ref = reference_snapshot(scope, now, lookback)
    duration = 0.0 if ref is None else _duration_sec(ref.fetched_at, now.fetched_at)
    period = _period_threshold(now, grid)
    if ref is None or duration <= 0 or duration > MAX_SHORT_INTERVAL_SEC:
        threshold = None
    else:
        threshold = period

    now_hold = _holdings(now)
    split_now = _has_combo_split(now)
    flows = _inflows(ref, now) if ref is not None else {k: {} for k in CATEGORY_KEYS}
    ref_hold = _holdings(ref) if ref is not None else None
    ref_split = _has_combo_split(ref) if ref is not None else False

    past_by_horse: dict[str, dict[str, Any]] = {}
    if attach_ref_columns and ref is not None:
        past_snaps = [snap for snap in snaps if snap.fetched_at <= ref.fetched_at]
        past_view, past_seal = sealed_view(past_snaps)
        if past_view and sample_grid(past_view, seal=past_seal).start is not None:
            past_rows, _past_meta = _frame_rows(
                past_view, past_seal, attach_ref_columns=False
            )
            past_by_horse = {str(row["horse"]): row for row in past_rows}

    rows: list[dict[str, Any]] = []
    for horse in now.win:
        if odds_above_one(now.win.get(horse)) is None:
            continue
        cells: dict[str, dict[str, Any] | None] = {}
        for key in CATEGORY_KEYS:
            money = _category_money(now_hold, key, horse, split_now)
            ref_money = None if ref_hold is None else _category_money(ref_hold, key, horse, ref_split)
            cells[key] = _cell(
                money,
                inflow=(flows.get(key) or {}).get(horse),
                threshold=threshold,
                mark=rise_mark(money, ref_money, threshold, lookback),
            )
        combined_parts = [cells["win"], cells["pla"]]
        if split_now:
            combined_parts.extend([cells["qin"], cells["qpl"]])
        combined = _sum_cells(
            combined_parts, threshold=threshold, mark_from_inflow=True
        )
        if combined is not None:
            ref_combined = None if ref is None else _plain_combined(ref, horse)
            combined["mark"] = rise_mark(
                combined.get("money"),
                None if ref_combined is None else ref_combined.get("money"),
                threshold,
                lookback,
            )
        ref_win = None if ref is None else ref.win.get(horse)
        ref_pla = None if ref is None else ref.pla.get(horse)
        win_move = None if ref is None else odds_move(now.win.get(horse), ref_win)
        pla_move = None if ref is None else odds_move(now.pla.get(horse), ref_pla)
        combined_ref = None
        odds_win_ref_move = None
        if attach_ref_columns and ref is not None and odds_above_one(ref_win) is not None:
            combined_ref = _plain_combined(ref, horse)
            past = past_by_horse.get(horse) or {}
            if combined_ref is not None:
                past_combined = past.get("combined") or {}
                combined_ref = {
                    **combined_ref,
                    "mark": past_combined.get("mark"),
                }
            odds_win_ref_move = past.get("win_move")
        rows.append({
            "horse": horse,
            "odds_win": now.win.get(horse),
            "odds_pla": now.pla.get(horse),
            "odds_win_ref": None if ref is None or odds_above_one(ref_win) is None else ref_win,
            "odds_win_ref_move": odds_win_ref_move,
            "win_move": win_move,
            "pla_move": pla_move,
            "win": cells["win"],
            "pla": cells["pla"],
            "qin": cells["qin"],
            "qpl": cells["qpl"],
            "combined": combined,
            "combined_ref": combined_ref if attach_ref_columns else None,
            "dbl_up": None,
            "dbl_down": None,
            "burst_count": 0,
        })
    rows.sort(key=lambda row: horse_sort_key(row["horse"]))
    first = scope[grid.start]
    meta = {
        "now": now,
        "ref": ref,
        "lookback": lookback,
        "duration": duration,
        "threshold": threshold,
        "split_now": split_now,
        "baseline_at": first.fetched_at,
        "window": None if ref is None else {
            "t1": ref.fetched_at,
            "t2": now.fetched_at,
            "bucket_sec": duration,
            "lookback_sec": lookback,
        },
    }
    return rows, meta


def build_fund_board(
    snapshots: list[OddsSnapshot],
    *,
    at: str | None = None,
    with_timeline: bool = True,
) -> dict[str, Any]:
    minutes = minute_snapshots(snapshots)
    timeline = (
        cached("fund_timeline", snapshots, lambda: fund_timeline(snapshots))
        if with_timeline else None
    )
    race_sealed = bool(sealed_view(snapshots)[1].sealed)
    if at:
        snapshots = snapshots_through(snapshots, at)
    snaps, seal = sealed_view(snapshots)
    if not snaps:
        payload = _empty_payload([], reason="尚無快照")
        payload["sealed"] = race_sealed
        payload["sealed_zh"] = "封盤" if race_sealed else None
        return _replay_meta(payload, minutes, at, timeline)
    grid = sample_grid(snaps, seal=seal)
    if grid.start is None:
        payload = _empty_payload(snaps, reason=BASELINE_PENDING_ZH)
        payload["sealed"] = race_sealed or seal.sealed
        payload["sealed_zh"] = "封盤" if payload["sealed"] else None
        return _replay_meta(payload, minutes, at, timeline)

    rows, meta = _frame_rows(snaps, seal, attach_ref_columns=True)
    now = meta["now"]
    split_now = meta["split_now"]
    threshold = meta["threshold"]

    life = effective_lifecycle(snaps, seal)
    state, message = race_state_for(life, snaps)
    payload = {
        "scene_num": now.scene_num,
        "date_id": now.date_id,
        "race_state": state,
        "message": message,
        "sealed": race_sealed or seal.sealed,
        "sealed_zh": "封盤" if (race_sealed or seal.sealed) else None,
        "pools": {
            "WIN": now.pool_win,
            "PLA": now.pool_pla,
            "QIN": _pool_amount(now, "QIN"),
            "QPL": _pool_amount(now, "QPL"),
        },
        "rows": rows,
        "window": meta["window"],
        "threshold": threshold,
        "large_threshold": None if threshold is None else threshold,
        "rise_rule_zh": (
            "30 秒窗升幅至少 30% 標異常，至少 80% 標非常異常"
            if meta["lookback"] == REF_LATE_SEC
            else "3 分鐘窗升幅至少 20% 標異常，至少 80% 標非常異常"
        ),
        "has_combos": split_now,
        "empty_reason": None,
        "hint_zh": HINT_ZH,
        "disclaimer": DISCLAIMER,
        "score_rule_zh": "1萬＝0.1分",
        "combined_rule_zh": "熱錢＝獨贏＋位置＋連贏＋位置Q 的估算投注額加總後換算。孖寶先不加。沒有組合賠率的連贏、位置Q 不加。",
        "baseline_at": meta["baseline_at"],
        "as_of": now.fetched_at,
        "ref_at": None if meta["ref"] is None else meta["ref"].fetched_at,
        "ref_lookback_sec": meta["lookback"],
        "ref_rule_zh": (
            "開跑前 5 分鐘起對照 30 秒前"
            if meta["lookback"] == REF_LATE_SEC
            else "開跑前 5 分鐘以前對照 3 分鐘前"
        ),
    }
    return _replay_meta(payload, minutes, at, timeline)


def _interval_frames(snaps: list[OddsSnapshot], grid) -> list[OddsSnapshot]:
    scope = snaps[: grid.end + 1]
    frames = [scope[grid.start]]
    for point in grid.points:
        snap = scope[point.index]
        if snap.fetched_at != frames[-1].fetched_at:
            frames.append(snap)
    last = scope[grid.end]
    if last.fetched_at != frames[-1].fetched_at:
        frames.append(last)
    return frames


def build_fund_horse(
    snapshots: list[OddsSnapshot],
    horse: str,
    *,
    at: str | None = None,
) -> dict[str, Any]:
    """Interval category scores, raw amounts and odds for one horse."""
    horse = str(horse)
    minutes = minute_snapshots(snapshots)
    if at:
        snapshots = snapshots_through(snapshots, at)
    board = build_fund_board(snapshots, at=at, with_timeline=False)
    snaps, seal = sealed_view(snapshots)
    out: dict[str, Any] = {
        "horse": horse,
        "scene_num": board.get("scene_num"),
        "date_id": board.get("date_id"),
        "sealed": board.get("sealed"),
        "has_combos": board.get("has_combos"),
        "score_rule_zh": board.get("score_rule_zh"),
        "hint_zh": "列出該馬各區間的分類分數、原始估算金額和賠率。原始金額只放在此詳細介面。",
        "intervals": [],
        "empty_reason": board.get("empty_reason"),
        "replay": bool(at),
        "minutes": minutes,
    }
    if not snaps or board.get("empty_reason"):
        return out
    grid = sample_grid(snaps, seal=seal)
    if grid.start is None:
        out["empty_reason"] = BASELINE_PENDING_ZH
        return out
    if at:
        wanted = {item["fetched_at"] for item in minutes if item["fetched_at"] <= (board.get("as_of") or at)}
        wanted.add(board.get("as_of") or at)
        frames = [snap for snap in snaps[: grid.end + 1] if snap.fetched_at in wanted]
        out["hint_zh"] = "回放列出該馬每分鐘快照的累計分類分數、原始估算金額和賠率。不重算區間。"
    else:
        frames = _interval_frames(snaps, grid)
    intervals = []
    for snap in frames:
        hold = _holdings(snap)
        split = _has_combo_split(snap)
        row: dict[str, Any] = {
            "fetched_at": snap.fetched_at,
            "odds_win": snap.win.get(horse),
            "odds_pla": snap.pla.get(horse),
        }
        parts = []
        for key in CATEGORY_KEYS:
            money = _category_money(hold, key, horse, split)
            cell = _cell(
                money,
                inflow=None,
                threshold=None,
            )
            row[key] = cell
            if cell is not None and (key in {"win", "pla"} or split):
                parts.append(cell)
        row["combined"] = _sum_cells(parts)
        intervals.append(row)
    out["intervals"] = intervals
    out["empty_reason"] = None if intervals else "尚無區間"
    # Confirm the horse exists on the latest board when possible.
    if horse not in {str(r["horse"]) for r in board.get("rows") or []} and intervals:
        latest = intervals[-1]
        if latest.get("odds_win") is None and latest.get("odds_pla") is None:
            out["empty_reason"] = "沒有這匹馬"
            out["intervals"] = []
    return out


def finish_place(place_zh: Any) -> int | None:
    """Official finishing place. Non-numeric results are not a place."""
    text = str(place_zh or "").strip()
    if text.isdigit():
        value = int(text)
        return value if value > 0 else None
    return None


def _finish_places(store_path: str, date_id: int | None, scene: int) -> dict[str, int]:
    if date_id is None:
        return {}
    meeting = ResultStore(default_results_dir(store_path)).load(int(date_id)) or {}
    race = (meeting.get("races") or {}).get(str(int(scene))) or {}
    runners = race.get("runners") or race.get("finish") or []
    out: dict[str, int] = {}
    for row in runners:
        horse = str(row.get("horse") or "").strip()
        place = finish_place(row.get("place_zh") or row.get("place"))
        if horse and place is not None:
            out[horse] = place
    return out


def _interval_rows(snaps: list[OddsSnapshot]) -> list[dict[str, Any]]:
    board = build_live_leaderboard(snaps)
    if board is None:
        return []
    return list(board.to_dict().get("leaderboard") or [])


def _cumulative_rows(snaps: list[OddsSnapshot], *, at: str | None) -> list[dict[str, Any]]:
    board = cached_checkpoint_board(snaps, late_window_sec=DEFAULT_LATE_WINDOW_SEC)
    if board is None or not board.frames:
        return []
    chosen = None
    if at:
        for frame in board.frames:
            if frame.t <= at:
                chosen = frame
    elif board.sealed:
        chosen = next((frame for frame in board.frames if frame.label == "SEALED"), None)
    if chosen is None and board.latest_label:
        chosen = next((frame for frame in board.frames if frame.label == board.latest_label), None)
    if chosen is None:
        chosen = board.frames[-1]
    return [horse.to_dict() for horse in chosen.cumulative_leaderboard]


def _pick_rows(
    horses: list[str],
    places: dict[str, int],
    counts: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    for horse in horses:
        item: dict[str, Any] = {
            "horse": str(horse),
            "finish_place": places.get(str(horse)),
        }
        if counts is not None:
            item["event_count"] = int(counts.get(str(horse), 0))
        rows.append(item)
    return rows


def _ranked_horses(
    rows: list[dict[str, Any]] | None,
    *,
    limit: int = 6,
    score_key: str | None = None,
    positive_only: bool = False,
) -> list[str]:
    out: list[str] = []
    for row in rows or []:
        horse = str(row.get("horse") or "").strip()
        if not horse:
            continue
        if positive_only and score_key:
            try:
                if float(row.get(score_key) or 0) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
        out.append(horse)
        if len(out) >= limit:
            break
    return out


def attach_fund_display(
    payload: dict[str, Any],
    snapshots: list[OddsSnapshot],
    *,
    store_path: str,
    scene: int,
    date_id: int | None,
    at: str | None = None,
    places: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Attach read-only summary, burst counts and finish places. Does not rescore."""
    scoped = snapshots_through(snapshots, at) if at else list(snapshots)
    if places is None:
        places = _finish_places(store_path, date_id, scene)
    counts: dict[str, int] = {}
    if scoped:
        anomalies = cached_anomaly_boards(scoped, date_id=date_id)
        for row in anomalies.get("count_board") or []:
            counts[str(row.get("horse"))] = int(row.get("event_count") or 0)
    for row in payload.get("rows") or []:
        horse = str(row.get("horse"))
        row["burst_count"] = counts.get(horse, 0)
        row["dbl_up"] = None
        row["dbl_down"] = None
        row["finish_place"] = places.get(horse)

    consensus_horses: list[str] = []
    shorten_horses: list[str] = []
    board_horses: dict[str, list[str]] = {key: [] for key in METHOD_LABELS}
    sudden_counts: dict[str, int] = {}
    if scoped:
        indexes = cached_index_boards(scoped)
        points = cached_rank_points(scoped)
        anomalies = cached_anomaly_boards(scoped, date_id=date_id)
        shorten_board = indexes.get("shorten") or {}
        gap_board = indexes.get("gap") or indexes.get("gap_widen") or {}
        interval_rows = _interval_rows(scoped)
        rank_rows = points.get("leaderboard") or []
        gap_rows = gap_board.get("leaderboard") or []
        cumulative_rows = _cumulative_rows(scoped, at=at or payload.get("as_of"))
        sudden_rows = anomalies.get("count_board") or []
        consensus = consensus_from_boards(
            interval_rows=interval_rows,
            rank_point_rows=rank_rows,
            shorten_rows=shorten_board.get("leaderboard") or [],
            gap_rows=gap_rows,
            cumulative_rows=cumulative_rows,
            sudden_rows=sudden_rows,
        )
        consensus_horses = [str(row["horse"]) for row in consensus.get("horses") or []]
        shorten_horses = [str(horse) for horse in (shorten_board.get("top6") or [])]
        board_horses = {
            "interval": _ranked_horses(interval_rows),
            "rank_points": _ranked_horses(rank_rows, score_key="points", positive_only=True),
            "shorten": shorten_horses,
            "gap": [str(horse) for horse in (gap_board.get("top6") or [])],
            "cumulative": _ranked_horses(cumulative_rows),
            "sudden": _ranked_horses(sudden_rows, score_key="event_count", positive_only=True),
        }
        sudden_counts = {
            str(row.get("horse")): int(row.get("event_count") or 0)
            for row in sudden_rows
        }

    boards = [
        {"key": "consensus", "title": "綜合指數", "picks": _pick_rows(consensus_horses, places)},
    ]
    for key, title in METHOD_LABELS.items():
        picks = _pick_rows(
            board_horses.get(key) or [],
            places,
            counts=sudden_counts if key == "sudden" else None,
        )
        boards.append({
            "key": key,
            "title": title,
            "picks": picks,
        })

    payload["index_summary"] = {
        "consensus_zh": "綜合指數前 6",
        "shorten_zh": "落飛指數",
        "consensus": _pick_rows(consensus_horses, places),
        "shorten": _pick_rows(shorten_horses, places),
        "boards": boards,
        "has_results": bool(places),
    }
    payload["dbl_rule_zh"] = "孖寶上、孖寶下未有每個節點組合賠率，不顯示、不估算。熱錢不加孖寶。"
    return payload
