"""Display-only funds table: one horse per row, category amounts as scores.

Scores are estimated category holdings converted at 1萬 = 0.1分
(score = amount / 100,000). Official indices, burst thresholds and
scoring_version are not used as inputs for ranking and are not changed.

連贏 and 位置Q appear per horse only when that frame has stored combination
odds. Missing combo odds leave those cells empty. 孖寶上 and 孖寶下 stay empty
until each node has combination odds. 熱錢 does not add 孖寶.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .anomalies import (
    LARGE_INFLOW_MULTIPLE,
    LATE_BUCKET_THRESHOLDS,
    MAX_SHORT_INTERVAL_SEC,
    bucket_interval,
    build_anomaly_boards,
    nominal_gap_sec,
    scaled_threshold,
)
from .attribution import attribute_pla_delta, attribute_win_delta, implied_investments
from .checkpoints import build_checkpoint_board
from .consensus import METHOD_LABELS, consensus_from_boards
from .curves import DEFAULT_LATE_WINDOW_SEC
from .index_boards import (
    baseline_snapshot,
    build_index_boards,
    gap_widen_scores,
    odds_above_one,
    shorten_ratios,
    shorten_scores,
)
from .leaderboard import DISCLAIMER, build_live_leaderboard, race_state_for
from .models import OddsSnapshot, parse_fetched_at
from .money_list import inflow_mark
from .rank_points import build_interval_rank_points
from .ranking import horse_sort_key
from .result_store import ResultStore, default_results_dir
from .sampling import BASELINE_PENDING_ZH, LATE_BUCKET_SEC, sample_grid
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
    "落飛標在獨贏賠率，位置追趕標在位置賠率。"
    "分類流入達到現行突發門檻標突發；展示上同時以綠色標異常，超過門檻 4 倍以棕色標非常異常。"
    "分數較上一分鐘或上一區間上升畫向上箭頭。"
    "孖寶上、孖寶下欄先留空，未有每個節點組合賠率前不顯示、不估算。"
    "馬號旁的突是合計突發次數，0 次不顯示，不塗進分類分數格。"
    "表上方可用指數選擇看綜合指數、落飛指數及其他指數前 6，按下總覽列出各類前 6，不計入分類分數。"
    "回放以 1 分鐘快照顯示該刻已累計的投注額和分數，不重算區間。"
    "此表不進入正式綜合指數，也不改突發正式計分。"
)

CATEGORY_KEYS = ("win", "pla", "qin", "qpl")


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
            prev = (before.combo.money.get(pool) or {})
            now = (after.combo.money.get(pool) or {})
            horses = set(prev) | set(now)
            dest = qin if key == "qin" else qpl
            for horse in horses:
                dest[str(horse)] = float(now.get(horse, 0.0)) - float(prev.get(horse, 0.0))
    return {"win": win, "pla": pla, "qin": qin, "qpl": qpl}


def _cell(
    money: float | None,
    *,
    prev_score: float | None,
    inflow: float | None,
    threshold: float | None,
) -> dict[str, Any] | None:
    if money is None:
        return None
    score = money_to_score(money)
    rise = (
        score is not None
        and prev_score is not None
        and score > prev_score + 1e-12
    )
    return {
        "money": money,
        "score": score,
        "score_text": format_fund_score(score),
        "inflow": inflow,
        "mark": inflow_mark(inflow, threshold),
        "rise": rise,
    }


def _category_money(holdings: dict[str, dict[str, float]], key: str, horse: str, split: bool) -> float | None:
    if key in {"qin", "qpl"} and not split:
        return None
    table = holdings.get(key) or {}
    if horse not in table:
        return None if key in {"qin", "qpl"} else 0.0
    return float(table[horse])


def _sum_cells(cells: list[dict[str, Any] | None]) -> dict[str, Any] | None:
    present = [cell for cell in cells if cell is not None]
    if not present:
        return None
    money = sum(float(cell["money"]) for cell in present)
    score = money_to_score(money)
    inflows = [cell.get("inflow") for cell in present if cell.get("inflow") is not None]
    inflow = sum(float(v) for v in inflows) if inflows else None
    marks = [cell.get("mark") for cell in present]
    mark = "large" if "large" in marks else ("burst" if "burst" in marks else None)
    rise = any(bool(cell.get("rise")) for cell in present)
    return {
        "money": money,
        "score": score,
        "score_text": format_fund_score(score),
        "inflow": inflow,
        "mark": mark,
        "rise": rise,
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


def _previous_index(grid) -> int:
    """Last finished sample before the current frame, else the baseline."""
    for point in reversed(grid.points):
        if point.index < grid.end:
            return point.index
    return grid.start


def _live_threshold(before: OddsSnapshot, now: OddsSnapshot, grid) -> tuple[float | None, float]:
    duration = _duration_sec(before.fetched_at, now.fetched_at)
    short = duration <= MAX_SHORT_INTERVAL_SEC
    if not short or duration <= 0:
        return None, duration
    bucket_sec = float(grid.points[-1].bucket_sec) if grid.points else duration
    nominal = nominal_gap_sec(now, bucket_sec, post_dt=grid.post_dt)
    if bucket_sec == LATE_BUCKET_SEC and nominal in LATE_BUCKET_THRESHOLDS:
        return float(LATE_BUCKET_THRESHOLDS[nominal]), duration
    # Scale by the sample bucket, matching finished-bucket burst marks.
    return float(scaled_threshold(nominal, bucket_sec)), duration


def _latest_bucket(snaps: list[OddsSnapshot], grid) -> tuple[OddsSnapshot, OddsSnapshot, dict[str, Any]] | None:
    scope = snaps[: grid.end + 1]
    bucket = None
    for start, point in reversed(grid.intervals()):
        row = bucket_interval(scope, start, point, grid.post_dt)
        if row is not None:
            bucket = (scope[start], scope[point.index], row)
            break
    return bucket


def _replay_meta(payload: dict[str, Any], minutes: list[dict[str, str]], at: str | None) -> dict[str, Any]:
    payload["minutes"] = minutes
    payload["replay"] = bool(at)
    payload["replay_at"] = at or payload.get("as_of")
    payload["snapshot_zh"] = "該刻累計快照，不重算區間"
    return payload


def build_fund_board(
    snapshots: list[OddsSnapshot],
    *,
    at: str | None = None,
) -> dict[str, Any]:
    minutes = minute_snapshots(snapshots)
    race_sealed = bool(sealed_view(snapshots)[1].sealed)
    if at:
        snapshots = snapshots_through(snapshots, at)
    snaps, seal = sealed_view(snapshots)
    if not snaps:
        payload = _empty_payload([], reason="尚無快照")
        payload["sealed"] = race_sealed
        payload["sealed_zh"] = "封盤" if race_sealed else None
        return _replay_meta(payload, minutes, at)
    grid = sample_grid(snaps, seal=seal)
    if grid.start is None:
        payload = _empty_payload(snaps, reason=BASELINE_PENDING_ZH)
        payload["sealed"] = race_sealed or seal.sealed
        payload["sealed_zh"] = "封盤" if payload["sealed"] else None
        return _replay_meta(payload, minutes, at)

    scope = snaps[: grid.end + 1]
    now = scope[grid.end]
    prev_idx = _previous_index(grid)
    before = scope[prev_idx] if prev_idx != grid.end else None
    threshold, duration = (None, 0.0) if before is None else _live_threshold(before, now, grid)
    prev_frame = before
    if at:
        earlier = [item for item in minutes if item["fetched_at"] < now.fetched_at]
        if earlier:
            prev_at = earlier[-1]["fetched_at"]
            prev_match = next((snap for snap in scope if snap.fetched_at == prev_at), None)
            if prev_match is not None:
                prev_frame = prev_match
    bucket = _latest_bucket(snaps, grid)
    if bucket and before is not None and bucket[1].fetched_at == now.fetched_at:
        threshold = float(bucket[2]["threshold"]) if bucket[2].get("short") else None

    now_hold = _holdings(now)
    prev_hold = _holdings(prev_frame) if prev_frame is not None else None
    split_now = _has_combo_split(now)
    split_prev = bool(prev_frame and _has_combo_split(prev_frame))
    flows = _inflows(before, now) if before is not None else {k: {} for k in CATEGORY_KEYS}

    first = baseline_snapshot(snaps) or scope[grid.start]
    fly_scores = shorten_scores(shorten_ratios(now.win, first.win))
    chase_scores = gap_widen_scores(now.win, now.pla, first.win, first.pla)

    rows: list[dict[str, Any]] = []
    for horse in now.win:
        if odds_above_one(now.win.get(horse)) is None:
            continue
        cells: dict[str, dict[str, Any] | None] = {}
        for key in CATEGORY_KEYS:
            money = _category_money(now_hold, key, horse, split_now)
            prev_money = (
                None
                if prev_hold is None
                else _category_money(prev_hold, key, horse, split_prev)
            )
            cells[key] = _cell(
                money,
                prev_score=money_to_score(prev_money),
                inflow=(flows.get(key) or {}).get(horse),
                threshold=threshold,
            )
        combined_parts = [cells["win"], cells["pla"]]
        if split_now:
            combined_parts.extend([cells["qin"], cells["qpl"]])
        combined = _sum_cells(combined_parts)
        if combined is not None and prev_hold is not None:
            prev_parts = []
            for key in CATEGORY_KEYS:
                if key in {"qin", "qpl"} and not split_prev:
                    continue
                prev_money = _category_money(prev_hold, key, horse, split_prev)
                if prev_money is None:
                    continue
                prev_parts.append(prev_money)
            if prev_parts:
                prev_combined = money_to_score(sum(prev_parts))
                combined["rise"] = combined["score"] > (prev_combined or 0) + 1e-12
        rows.append({
            "horse": horse,
            "odds_win": now.win.get(horse),
            "odds_pla": now.pla.get(horse),
            "fly": float(fly_scores.get(horse) or 0.0) > 0,
            "chase": float(chase_scores.get(horse) or 0.0) > 0,
            "win": cells["win"],
            "pla": cells["pla"],
            "qin": cells["qin"],
            "qpl": cells["qpl"],
            "combined": combined,
            "dbl_up": None,
            "dbl_down": None,
            "burst_count": 0,
        })
    rows.sort(key=lambda row: horse_sort_key(row["horse"]))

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
        "window": None if before is None else {
            "t1": before.fetched_at,
            "t2": now.fetched_at,
            "bucket_sec": duration,
        },
        "threshold": threshold,
        "large_threshold": None if threshold is None else threshold * LARGE_INFLOW_MULTIPLE,
        "has_combos": split_now,
        "empty_reason": None,
        "hint_zh": HINT_ZH,
        "disclaimer": DISCLAIMER,
        "score_rule_zh": "1萬＝0.1分",
        "combined_rule_zh": "熱錢＝獨贏＋位置＋連贏＋位置Q 的估算投注額加總後換算。孖寶先不加。沒有組合賠率的連贏、位置Q 不加。",
        "baseline_at": first.fetched_at,
        "as_of": now.fetched_at,
    }
    return _replay_meta(payload, minutes, at)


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
    board = build_fund_board(snapshots, at=at)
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
        frames = [snap for snap in snaps[: grid.end + 1] if snap.fetched_at in wanted]
        out["hint_zh"] = "回放列出該馬每分鐘快照的累計分類分數、原始估算金額和賠率。不重算區間。"
    else:
        frames = _interval_frames(snaps, grid)
    prev_scores: dict[str, float | None] = {key: None for key in CATEGORY_KEYS}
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
                prev_score=prev_scores[key],
                inflow=None,
                threshold=None,
            )
            row[key] = cell
            if cell is not None:
                prev_scores[key] = cell["score"]
                if key in {"win", "pla"} or split:
                    parts.append(cell)
            elif key in {"qin", "qpl"}:
                prev_scores[key] = None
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
    board = build_checkpoint_board(snaps, late_window_sec=DEFAULT_LATE_WINDOW_SEC)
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


def _pick_rows(horses: list[str], places: dict[str, int]) -> list[dict[str, Any]]:
    return [
        {"horse": str(horse), "finish_place": places.get(str(horse))}
        for horse in horses
    ]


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
) -> dict[str, Any]:
    """Attach read-only summary, burst counts and finish places. Does not rescore."""
    scoped = snapshots_through(snapshots, at) if at else list(snapshots)
    places = _finish_places(store_path, date_id, scene)
    counts: dict[str, int] = {}
    if scoped:
        anomalies = build_anomaly_boards(scoped, date_id=date_id)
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
    if scoped:
        indexes = build_index_boards(scoped)
        points = build_interval_rank_points(scoped)
        anomalies = build_anomaly_boards(scoped, date_id=date_id)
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

    boards = [
        {"key": "consensus", "title": "綜合指數", "picks": _pick_rows(consensus_horses, places)},
    ]
    for key, title in METHOD_LABELS.items():
        boards.append({
            "key": key,
            "title": title,
            "picks": _pick_rows(board_horses.get(key) or [], places),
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
