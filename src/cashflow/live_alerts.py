"""Display-only 異動提醒 of one race, from the scheduled T-30 to 封盤.

Every alert depends only on data known when it fires, so a live race and its
replay produce the same list. Nothing here is stored or feeds 綜合指數.
"""

from __future__ import annotations

from bisect import bisect_left
from typing import Any

from .anomalies import LARGE_INFLOW_MULTIPLE, bucket_interval
from .flow_trend import ANCHOR_MIN, COMBO_MARKS, COMBO_RISE, GREEN_MIN, PICK_TREND, FlowTrend, picks_at, race_trend
from .index_cache import IndexCache
from .models import OddsSnapshot, parse_fetched_at
from .parse import HKT
from .ranking import horse_sort_key
from .sampling import sample_grid
from .seal import sealed_view

SAMPLE_SEC = 10.0
BIG_MIN, BIG_MAX_SEC, BIG_DROP, BIG_COOL = 300_000.0, 90.0, 0.05, 180.0
JUMP_WIN, JUMP_MIN_WIN, JUMP_RISE, JUMP_GAIN, JUMP_GROWTH, JUMP_COOL = 120.0, 60.0, 20.0, 0.15, 0.2, 300.0
GREEN_HOLD, COMBO_HOLD, FAV_HOLD, COLD_ODDS = 20.0, 30.0, 30.0, 20.0
MERGE_SEC, GROUP_SEC, RATE_MAX, RATE_WIN = 60.0, 10.0, 4, 60.0

# kind: (priority, short label, label for several horses)
KINDS = {
    "withdrawn": (0, "退出", ""),
    "big": (1, "大筆資金湧入", ""),
    "jump": (1, "資金趨向急升", "資金趨向急升"),
    "picks": (1, "T10 前 6 名", ""),
    "outsider": (1, "榜外轉綠", "榜外馬匹轉綠"),
    "green": (2, "轉綠", "轉綠"),
    "combo": (2, "連贏、位置Q 同步受捧", "連贏、位置Q 同步受捧"),
    "favourite": (2, "大熱門易手", ""),
}
SOLO = ("withdrawn", "picks")


def _epoch(stamp: str) -> float:
    ts = parse_fetched_at(stamp)
    return (ts if ts.tzinfo else ts.replace(tzinfo=HKT)).timestamp()


def _odds(v: float) -> str:
    return f"{v:g}"


def _move(a: float, b: float) -> str:
    return f"獨贏 {_odds(a)}→{_odds(b)}"


def _signal(kind: str, t: float, at: str, horse: str | None, title: str, text: str, brief: str = "") -> dict[str, Any]:
    return {"kind": kind, "priority": KINDS[kind][0], "t": t, "at": at, "horse": horse,
            "title": title, "text": text, "brief": brief or text}


def big_inflows(snapshots: list[OddsSnapshot], since: float) -> list[dict[str, Any]]:
    """Large-inflow buckets from ``since``, each stamped when its bucket is known to be over."""
    snaps, seal = sealed_view(snapshots)
    grid = sample_grid(snaps, seal=seal)
    out = []
    for start, point in grid.intervals():
        t2 = snaps[point.index]
        t = _epoch(t2.fetched_at)
        if t < since or t - _epoch(snaps[start].fetched_at) > BIG_MAX_SEC:
            continue
        row = bucket_interval(snaps, start, point, grid.post_dt)
        if row is None:
            continue
        known = snaps[min(point.index + 1, grid.end)].fetched_at
        for horse, cur in row["horses"].items():
            if cur["inflow"] > row["threshold"] * LARGE_INFLOW_MULTIPLE:
                out.append({"horse": horse, "t": t, "known": known, "amount": cur["inflow"],
                            "sec": row["duration_sec"], "o1": snaps[start].win.get(horse), "o2": t2.win.get(horse)})
    return out


def _big_signals(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[float, list[dict[str, Any]]] = {}
    for e in events:
        if (e["amount"] >= BIG_MIN and e["sec"] <= BIG_MAX_SEC and e["o1"] and e["o2"]
                and e["o2"] <= e["o1"] * (1 - BIG_DROP) + 1e-9):
            buckets.setdefault(e["t"], []).append(e)
    out, last = [], {}
    for t in sorted(buckets):
        ready = sorted((e for e in buckets[t] if t - last.get(e["horse"], -1e18) >= BIG_COOL),
                       key=lambda e: (-e["amount"], horse_sort_key(e["horse"])))
        if not ready:
            continue
        e = ready[0]
        last[e["horse"]] = t
        text = f"{e['sec']:.0f} 秒約 {e['amount'] / 1e4:.0f} 萬，{_move(e['o1'], e['o2'])}"
        if len(ready) > 1:
            text += f"（另有 {len(ready) - 1} 匹）"
        out.append(_signal("big", _epoch(e["known"]), e["known"], e["horse"], f"{e['horse']} 號大筆資金湧入", text))
    return out


def _trend_signals(m: FlowTrend, stamps: list[str], picks: dict[str, Any] | None) -> list[dict[str, Any]]:
    T = m.times
    begin = m.ref - ANCHOR_MIN * 60
    if T[-1] < begin:
        return []
    s0 = m.index_at(begin)
    out: list[dict[str, Any]] = []

    chosen: set[str] = set()
    lock = float("inf")
    if picks and picks.get("status") == "ready" and picks.get("picks"):
        target = _epoch(picks["target"])
        k = bisect_left(T, target)
        if k < len(T):
            lock = T[k]
            names = [str(p[0]) for p in picks["picks"]]
            chosen = set(names)
            text = "、".join(names)
            if picks.get("stale"):
                text += f"（採用 {str(picks.get('at') or '')[11:19]} 的較早資料）"
            out.append(_signal("picks", lock, stamps[k], None, "T10 前 6 名已鎖定", text))

    since: dict[tuple[str, str], float] = {}
    done: set[tuple[str, str]] = set()
    cool: dict[str, float] = {}
    fav = pend = None
    last = -1e18
    run = s0
    for i in range(s0, len(T)):
        t, at = T[i], stamps[i]
        if m.run[i] > run:
            run = m.run[i]
            gone = sorted(set(m.fields[i - 1]) - set(m.fields[i]), key=horse_sort_key)
            if gone:
                out.append(_signal("withdrawn", t, at, None, "、".join(gone) + " 號退出", "資金趨向由現在重新計算"))
            since.clear()
            fav = pend = None
        if t - last < SAMPLE_SEC:
            continue
        last = t
        f, field = m.frames[i], m.fields[i]

        order = sorted(field, key=lambda h: (f["win"][h], horse_sort_key(h)))
        if len(order) > 1 and f["win"][order[1]] > f["win"][order[0]]:
            lead = order[0]
            if fav is None:
                fav = lead
            elif lead == fav:
                pend = None
            elif not pend or pend[0] != lead:
                pend = (lead, t)
            elif t - pend[1] >= FAV_HOLD:
                out.append(_signal("favourite", t, at, lead, f"大熱門易手：{lead} 號",
                                   f"取代 {fav} 號，獨贏 {_odds(f['win'][lead])}"))
                fav, pend = lead, None

        a = max(s0, m.run[i])
        if i == a:
            continue
        scale = m.scale(a, i)
        now = m.score(a, i, scale)
        j = max(m.index_at(t - JUMP_WIN), a)
        then = None
        if t - T[j] >= JUMP_MIN_WIN and m.totals[j] / m.totals[a] >= 1 + JUMP_GROWTH:
            then = m.score(a, j, scale)
        shares = [(m._combo_share(a, pool, m.run[i]), m._combo_share(i, pool, m.run[i])) for _, pool in COMBO_MARKS]

        def held(kind: str, h: str, ok: bool, sec: float) -> bool:
            key = (kind, h)
            if key in done:
                return False
            if not ok:
                since.pop(key, None)
                return False
            if t - since.setdefault(key, t) < sec:
                return False
            done.add(key)
            return True

        for h in order:
            r = now[h]
            o0, o1 = m.frames[a]["win"][h], f["win"][h]
            if then is not None:
                rise = r["index"] - then[h]["index"]
                if (rise >= JUMP_RISE and r["gain"] - then[h]["gain"] >= JUMP_GAIN
                        and t - cool.get(h, -1e18) >= JUMP_COOL):
                    cool[h] = t
                    span = f"{(t - T[j]) / 60:.0f} 分鐘" if t - T[j] >= 90 else f"{t - T[j]:.0f} 秒"
                    before = m.frames[j]
                    move = _move(before["win"][h], o1)
                    if o1 >= before["win"][h] and f["pla"][h] < before["pla"][h]:
                        move = f"位置 {_odds(before['pla'][h])}→{_odds(f['pla'][h])}"
                    out.append(_signal("jump", t, at, h, f"{h} 號資金趨向急升",
                                       f"{span} +{rise:.0f} 至 {r['index']:.0f}，{move}", f"{h} 號 +{rise:.0f}"))
            if held("green", h, r["trend"] >= GREEN_MIN, GREEN_HOLD):
                notes = [n for n, on in (("冷門", o0 >= COLD_ODDS), ("位置主導", r.get("by_place"))) if on]
                note = f"（{'、'.join(notes)}）" if notes else ""
                move = f"位置 {_odds(m.frames[a]['pla'][h])}→{_odds(f['pla'][h])}" if r.get("by_place") else _move(o0, o1)
                text = f"指數 {r['index']:.0f}，{move}"
                brief = f"{h} 號 {r['index']:.0f}"
                if t >= lock and h not in chosen:
                    out.append(_signal("outsider", t, at, h, f"榜外 {h} 號轉綠{note}", text, brief))
                else:
                    out.append(_signal("green", t, at, h, f"{h} 號轉綠{note}", text, brief))
            both = all(c0 and c1 and c0.get(h) and c1.get(h, 0) / c0[h] >= 1 + COMBO_RISE for c0, c1 in shares)
            if held("combo", h, both, COMBO_HOLD):
                text = _move(o0, o1)
                if r["trend"] < PICK_TREND:
                    text += "，資金趨向未見明顯上升"
                out.append(_signal("combo", t, at, h, f"{h} 號連贏、位置Q 同步受捧", text, f"{h} 號 {_odds(o0)}→{_odds(o1)}"))
    return out


def merge_signals(signals: list[dict[str, Any]], race: str = "") -> list[dict[str, Any]]:
    """Fold repeats into one alert and mark which ones may pop up.

    ``pop`` is false for alerts over the rate limit. A later, higher-priority
    signal of the same horse carries ``upgrade`` so the page can show it.
    """
    out: list[dict[str, Any]] = []
    by_horse: dict[str, dict[str, Any]] = {}
    by_kind: dict[str, dict[str, Any]] = {}
    shown: list[float] = []

    def allow(s: dict[str, Any]) -> bool:
        if s["kind"] not in SOLO and sum(s["t"] - x < RATE_WIN for x in shown) >= RATE_MAX:
            return False
        shown.append(s["t"])
        return True

    for s in sorted(signals, key=lambda s: (s["t"], s["priority"])):
        h, kind, t = s["horse"], s["kind"], s["t"]
        host = by_horse.get(h) if h else None
        if host is not None and t - host["t"] < MERGE_SEC:
            up = s["priority"] < host["priority"]
            extra = {"at": s["at"], "t": t, "kind": kind, "horse": h, "title": s["title"], "text": s["text"],
                     "priority": s["priority"], "upgrade": up and (host["pop"] or allow(s))}
            host["extras"].append(extra)
            if up:
                host["priority"] = s["priority"]
            continue
        group = by_kind.get(kind) if KINDS[kind][2] else None
        if group is not None and t - group["t"] <= GROUP_SEC:
            group["horses"].append(h)
            group["extras"].append({"at": s["at"], "t": t, "kind": kind, "horse": h, "title": s["title"],
                                    "text": s["text"], "brief": s["brief"], "priority": s["priority"],
                                    "upgrade": False, "join": True})
            by_horse[h] = group
            continue
        alert = {"id": f"{race}:{kind}:{h or ''}:{s['at']}", "kind": kind, "priority": s["priority"],
                 "first_priority": s["priority"], "t": t, "at": s["at"], "horses": [h] if h else [],
                 "title": s["title"], "text": s["text"], "brief": s["brief"], "group": KINDS[kind][2],
                 "pop": allow(s), "extras": []}
        out.append(alert)
        if h:
            by_horse[h] = alert
        by_kind[kind] = alert
    return out


def build_alerts(snapshots: list[OddsSnapshot], picks: dict[str, Any] | None = None) -> dict[str, Any]:
    m, stamps = race_trend(snapshots)
    if not stamps or m.ref is None:
        return {"alerts": [], "sealed": m.sealed, "as_of": stamps[-1] if stamps else None}
    if picks is None:
        picks = picks_at(m, stamps, sealed=m.sealed)
    signals = _trend_signals(m, stamps, picks) + _big_signals(big_inflows(snapshots, m.ref - ANCHOR_MIN * 60))
    last = snapshots[-1]
    return {"alerts": merge_signals(signals, f"{last.date_id}-{last.scene_num}"), "sealed": m.sealed, "as_of": stamps[-1]}


def alerts_until(alerts: list[dict[str, Any]], at: str) -> list[dict[str, Any]]:
    cut = _epoch(at)
    out = []
    for a in alerts:
        if a["t"] > cut:
            break
        extras = [e for e in a["extras"] if e["t"] <= cut]
        horses = a["horses"][:1] + [e["horse"] for e in extras if e.get("join")]
        out.append({**a, "extras": extras, "horses": horses,
                    "priority": min([a["first_priority"]] + [e["priority"] for e in extras])})
    return out


_CACHE = IndexCache(64)


def cached_alerts(snapshots: list[OddsSnapshot], picks: dict[str, Any] | None = None) -> dict[str, Any]:
    key = repr(picks) if picks else None
    return _CACHE.get("alerts", snapshots, lambda: build_alerts(snapshots, picks), key)
