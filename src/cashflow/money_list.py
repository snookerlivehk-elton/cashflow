"""Combined per-horse money list for the live page.

Each row shows estimated WIN and PLACE money and, when combination odds are
stored, the horse's 連贏 and 位置Q half-share money. Inflow is measured over the latest
burst time bucket and marked with the existing burst threshold. Reference
only: no index reads this list.
"""

from __future__ import annotations

from bisect import bisect_right
from typing import Any, Callable, Mapping

from .anomalies import LARGE_INFLOW_MULTIPLE, bucket_interval
from .attribution import implied_investments, interval_holding_deltas
from .combo_inflow import combo_horse_money
from .index_boards import odds_above_one
from .leaderboard import DISCLAIMER, race_state_for
from .models import OddsSnapshot
from .ranking import horse_sort_key
from .sampling import BASELINE_PENDING_ZH, sample_grid
from .double_pool import attach_double_display
from .seal import effective_lifecycle, sealed_view

HINT_ZH = (
    "顯示每匹馬的獨贏和位置金額、全彩池流入，以及連贏和位置Q 的半份估算金額。金額由彩池總額和賠率估算。"
    "時間窗是最新一個突發時間格，封盤後停在封盤時的數字。"
    "合計全彩池流入是獨贏側＋位置，有組合賠率時包含連贏和位置Q；缺少組合賠率時仍按獨贏側＋位置。"
    "獨贏側是獨贏加孖寶，孖寶按獨贏賠率拆分，不單獨計分。"
    "排名規則：按合計全彩池流入由大到小，相同則獨贏賠率較低的在前。"
    "各彩池持份分開列出：獨贏、位置、連贏、位置Q、孖寶。"
    "有組合賠率時，連贏和位置Q 顯示半份估算金額，全場合計等於該彩池總額；下方是半份估算流入。"
    "連贏和位置Q 沒有真實組合賠率時只顯示彩池總額，不補造每匹馬份額。"
    "孖寶上、孖寶下分開展示，兩邊不要加總。每一欄旁邊保留市場熱門名次。"
    "流入達到突發門檻標「突發」，超過門檻 4 倍標「大額」。"
)


def combo_horse_shares(odds: Mapping[str, Any] | None) -> dict[str, float]:
    weights: dict[str, float] = {}
    for combo, raw in (odds or {}).items():
        value = odds_above_one(raw)
        if value is not None and "_" in combo:
            weights[combo] = 1.0 / value
    total = sum(weights.values())
    if total <= 0:
        return {}
    out: dict[str, float] = {}
    for combo, weight in weights.items():
        for horse in combo.split("_"):
            out[horse] = out.get(horse, 0.0) + weight / total
    return out


def inflow_mark(amount: float | None, threshold: float | None) -> str | None:
    if amount is None or not threshold or amount < threshold:
        return None
    return "large" if amount > threshold * LARGE_INFLOW_MULTIPLE else "burst"


def _combo_at(rows: list[Mapping[str, Any]], times: list[str], at: str) -> Mapping[str, Any] | None:
    i = bisect_right(times, at) - 1
    return rows[i] if i >= 0 else None


def _combo_half_money(row, key: str, pool: str) -> dict[str, float]:
    if row is None:
        return {}
    total = (row.get("pool") or {}).get(pool)
    if total is None or total == "":
        return {}
    return combo_horse_money(row.get(key), float(total))


def _combo_allocated(before, after, key: str, pool: str) -> dict[str, float] | None:
    if before is None or after is None or before is after:
        return None
    p0 = (before.get("pool") or {}).get(pool)
    p1 = (after.get("pool") or {}).get(pool)
    if not p0 or not p1:
        return None
    before_money = _combo_half_money(before, key, pool)
    after_money = _combo_half_money(after, key, pool)
    if not before_money or not after_money:
        return None
    return interval_holding_deltas(before_money, after_money, float(p1) - float(p0))


def _combo_cell(
    before,
    after,
    key: str,
    pool: str,
    horse: str,
    threshold,
    allocated: dict[str, float] | None,
) -> dict[str, Any] | None:
    if after is None:
        return None
    now = after["_shares"][key].get(horse)
    if now is None:
        return None
    cell: dict[str, Any] = {"share": now, "change": None, "inflow": None, "mark": None}
    if before is None or before is after:
        return cell
    prev = before["_shares"][key].get(horse)
    if prev is None:
        return cell
    cell["change"] = now - prev
    if allocated is not None and horse in allocated:
        # The page halves this figure. Store twice the allocated half-share inflow.
        cell["inflow"] = allocated[horse] * 2.0
        cell["mark"] = inflow_mark(cell["inflow"], threshold)
    return cell


def build_money_list(
    snapshots: list[OddsSnapshot],
    combos: list[Mapping[str, Any]] | Callable[[str], list[Mapping[str, Any]]] | None = None,
    *,
    previous_snapshots: list[OddsSnapshot] | None = None,
    last_scene: int | None = None,
) -> dict[str, Any]:
    snaps, seal = sealed_view(snapshots)
    life = effective_lifecycle(snaps, seal)
    state, message = race_state_for(life, snaps) if snaps else ("open", None)
    out: dict[str, Any] = {
        "scene_num": snaps[-1].scene_num if snaps else None,
        "date_id": snaps[-1].date_id if snaps else None,
        "race_state": state,
        "message": message,
        "sealed": seal.sealed,
        "sealed_zh": "封盤" if seal.sealed else None,
        "rows": [],
        "window": None,
        "threshold": None,
        "large_threshold": None,
        "has_combos": False,
        "empty_reason": None,
        "hint_zh": HINT_ZH,
        "disclaimer": DISCLAIMER,
        "double": None,
    }
    if not snaps:
        out["empty_reason"] = "尚無快照"
        return attach_double_display(
            out, snaps, previous_snaps=previous_snapshots, last_scene=last_scene
        )
    grid = sample_grid(snaps, seal=seal)
    if grid.start is None:
        out["empty_reason"] = BASELINE_PENDING_ZH
        return attach_double_display(
            out, snaps, previous_snaps=previous_snapshots, last_scene=last_scene
        )
    scope = snaps[: grid.end + 1]

    bucket = None
    for start, point in reversed(grid.intervals()):
        row = bucket_interval(scope, start, point, grid.post_dt)
        if row is not None:
            bucket = (scope[start], scope[point.index], row)
            break
    now = bucket[1] if bucket else scope[-1]
    threshold = float(bucket[2]["threshold"]) if bucket and bucket[2]["short"] else None
    if bucket:
        out["window"] = {"t1": bucket[0].fetched_at, "t2": now.fetched_at,
                         "bucket_sec": bucket[2]["bucket_sec"]}
    if threshold:
        out["threshold"] = threshold
        out["large_threshold"] = threshold * LARGE_INFLOW_MULTIPLE

    win_now = implied_investments(now.win, now.pool_win)
    pla_now = implied_investments(now.pla, now.pool_pla)
    out["pools"] = {
        "WIN": now.pool_win,
        "PLA": now.pool_pla,
        "QIN": now.pool.get("QIN"),
        "QPL": now.pool.get("QPL"),
        "DBL": now.pool_dbl or None,
    }

    if callable(combos):
        combos = combos(bucket[0].fetched_at if bucket else now.fetched_at)
    combo_rows = sorted(combos or [], key=lambda r: str(r.get("fetched_at")))
    times = [str(r.get("fetched_at")) for r in combo_rows]
    after = _combo_at(combo_rows, times, now.fetched_at)
    before = _combo_at(combo_rows, times, bucket[0].fetched_at) if bucket else None

    def with_shares(row):
        if row is None:
            return None
        return {**row, "_shares": {k: combo_horse_shares(row.get(k)) for k in ("qin", "qpl")}}

    if before is after:
        before = None
    after, before = with_shares(after), with_shares(before)
    out["has_combos"] = bool(after and (after["_shares"]["qin"] or after["_shares"]["qpl"]))

    flows = bucket[2]["horses"] if bucket else {}
    qin_flows = _combo_allocated(before, after, "qin", "QIN")
    qpl_flows = _combo_allocated(before, after, "qpl", "QPL")
    rows = []
    for horse in now.win:
        if odds_above_one(now.win.get(horse)) is None:
            continue
        flow = flows.get(horse) or {}
        dw, dp = flow.get("delta_win"), flow.get("delta_pla")
        total = flow.get("inflow")
        rows.append({
            "horse": horse,
            "odds_win": now.win.get(horse),
            "odds_pla": now.pla.get(horse),
            "win": {"money": win_now.get(horse), "inflow": dw, "mark": inflow_mark(dw, threshold)},
            "pla": {"money": pla_now.get(horse), "inflow": dp, "mark": inflow_mark(dp, threshold)},
            "total": {"inflow": total, "mark": inflow_mark(total, threshold)},
            "qin": _combo_cell(before, after, "qin", "QIN", horse, threshold, qin_flows),
            "qpl": _combo_cell(before, after, "qpl", "QPL", horse, threshold, qpl_flows),
        })
    ranked = sorted(
        rows,
        key=lambda r: (
            float(r["odds_win"]) if r.get("odds_win") is not None else 999.0,
            horse_sort_key(r["horse"]),
        ),
    )
    for index, row in enumerate(ranked, start=1):
        row["market_rank"] = index
    rows.sort(key=lambda r: (-(r["total"]["inflow"] or 0.0), r["odds_win"], horse_sort_key(r["horse"])))
    out["rows"] = rows
    before = bucket[0] if bucket else None
    return attach_double_display(
        out,
        scope,
        previous_snaps=previous_snapshots,
        last_scene=last_scene,
        before=before,
        now=now,
    )
