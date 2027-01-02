"""Display-only 資金趨向指數: a 0-100 score per horse.

Base points come from the horse's share of 獨贏 and 位置, weighted equally, on a log scale.
Trend points come from how far that share has risen since 30 minutes before
the scheduled off, net of odds rounding noise and scaled for the time of day. Nothing here feeds 綜合指數.

Frames are dicts ``{"t", "win", "pla", "pool_win", "pool_pla", "combo"}`` in
time order, cut at 封盤.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from datetime import datetime
from typing import Any

from .index_cache import IndexCache
from .models import OddsSnapshot
from .parse import HKT
from .ranking import horse_sort_key
from .sampling import sample_grid, scene_post_time, snapshot_time
from .seal import sealed_view

# The two pools hold about the same money.
WIN_WEIGHT, PLA_WEIGHT = 0.5, 0.5
WEIGHTS = (("win", WIN_WEIGHT), ("pla", PLA_WEIGHT))
ANCHOR_MIN = 30
BASE_FLOOR, BASE_CAP, BASE_OFFSET, BASE_SPAN = 5.0, 70.0, 10.0, 60.0
SHARE_LOW, SHARE_HIGH = 0.01, 0.25
TREND_MAX, TREND_SCALE, NOISE_SIGMAS = 50.0, 0.4, 2.0
SEGMENTS, PERSISTENCE_FLOOR, FULL_GROWTH = 4, 0.5, 0.2
# (minutes before the scheduled off, scale), fitted on 51 races for about 1.5
# green bars a race. Smaller scales enlarge the same rise.
NODE_SCALES = ((30, 0.11), (15, 0.11), (10, 0.12), (5, 0.12), (3, 0.11), (2, 0.12), (1, 0.12), (0, 0.15))
# After the scheduled off the scale follows how far the field has spread.
LATE_SPREAD, LATE_RAMP_SEC = 0.9, 60.0
MIN_EXCESS = 0.03  # rise ignored on top of the noise
PICK_MIN, PICK_COUNT, PICK_TREND, PICK_STALE_SEC = 10, 6, 5.0, 60.0
INDEX_CAP = 100.0
GREEN_MIN = 20.0
CIRCLES = (("red", 2), ("white", 5))  # red wins
CIRCLE_MIN = 5.0
COMBO_MARKS = (("Q", "QIN"), ("QP", "QPL"))
COMBO_RISE = 0.25


def node_scale(minutes: float) -> float:
    """Scale at ``minutes`` before the off, linear between nodes."""
    if minutes >= NODE_SCALES[0][0]:
        return NODE_SCALES[0][1]
    for (m0, s0), (m1, s1) in zip(NODE_SCALES, NODE_SCALES[1:]):
        if minutes >= m1:
            return s0 + (s1 - s0) * (m0 - minutes) / (m0 - m1)
    return NODE_SCALES[-1][1]


def _step(odds: float) -> float:
    return 0.1 if odds < 10.0 else 1.0


def _shares(odds: dict[str, float], horses: tuple[str, ...]) -> dict[str, float]:
    """Shares at the middle of each truncated odds step."""
    w = {h: 1.0 / (odds[h] + _step(odds[h]) / 2) for h in horses}
    total = sum(w.values())
    return {h: v / total for h, v in w.items()}


def _field(frame: dict[str, Any]) -> tuple[str, ...]:
    return tuple(sorted(
        (h for h, o in frame["win"].items() if o and o > 0 and (frame["pla"].get(h) or 0) > 0),
        key=horse_sort_key,
    ))


class FlowTrend:
    """One race, prepared once so every frame can be scored cheaply."""

    def __init__(self, frames: list[dict[str, Any]], ref_epoch: float | None, *, live: bool = False,
                 scaled: bool = False) -> None:
        self.frames = [f for f in frames if f["pool_win"] > 0 and f["pool_pla"] > 0 and _field(f)]
        self.ref = ref_epoch
        self.live = live
        self.scaled = scaled
        self.scheduled = False
        self.sealed = False
        self.times = [f["t"] for f in self.frames]
        self.totals = [f["pool_win"] + f["pool_pla"] for f in self.frames]
        self.fields: list[tuple[str, ...]] = []
        self.run: list[int] = []  # first frame of the unchanged field
        self.combo: dict[str, list[int | None]] = {pool: [] for _, pool in COMBO_MARKS}
        for i, f in enumerate(self.frames):
            field = _field(f)
            self.run.append(self.run[-1] if i and field == self.fields[-1] else i)
            self.fields.append(field)
            for pool, last in self.combo.items():
                money = (f.get("combo") or {}).get(pool)
                last.append(i if money and sum(money.values()) > 0 else (last[-1] if last else None))
        self._shares: dict[int, list[dict[str, float]]] = {}
        self._scores: dict[tuple[int, int, float], dict[str, dict[str, float]]] = {}
        self._combo: dict[tuple[int, str], dict[str, float]] = {}

    def index_at(self, epoch: float) -> int:
        return max(0, bisect_right(self.times, epoch) - 1)

    def _share(self, i: int) -> list[dict[str, float]]:
        hit = self._shares.get(i)
        if hit is None:
            hit = self._shares[i] = [_shares(self.frames[i][k], self.fields[i]) for k, _ in WEIGHTS]
        return hit

    def _gain(self, a: int, b: int) -> dict[str, float]:
        gain = dict.fromkeys(self.fields[b], 0.0)
        for (_, w), s0, s1 in zip(WEIGHTS, self._share(a), self._share(b)):
            for h in gain:
                gain[h] += w * math.log(s1[h] / s0[h])
        return gain

    def scale(self, a: int, b: int) -> float:
        if not self.scaled:
            return TREND_SCALE
        late = self.times[b] - (self.times[b] if self.ref is None else self.ref)
        base = node_scale(-late / 60)
        if late <= 0:
            return base
        gains = list(self._gain(a, b).values())
        mean = sum(gains) / len(gains)
        spread = math.sqrt(sum((g - mean) ** 2 for g in gains) / len(gains))
        target = min(max(LATE_SPREAD * spread, base), TREND_SCALE)
        return base + (target - base) * min(late / LATE_RAMP_SEC, 1.0)

    def score(self, a: int, b: int, scale: float | None = None) -> dict[str, dict[str, float]]:
        if scale is None:
            scale = self.scale(a, b)
        hit = self._scores.get((a, b, scale))
        if hit is not None:
            return hit
        horses = self.fields[b]
        now = dict.fromkeys(horses, 0.0)
        for (_, w), s in zip(WEIGHTS, self._share(b)):
            for h in horses:
                now[h] += w * s[h]
        gain = self._gain(a, b)
        (w0, p0), (w1, p1) = self._share(a), self._share(b)
        f0, f1 = self.frames[a], self.frames[b]
        floor = MIN_EXCESS if self.scaled else 0.0
        t0, t1 = self.totals[a], self.totals[b]
        cuts = [a]
        for q in range(1, SEGMENTS):
            target = t0 + (t1 - t0) * q / SEGMENTS
            cuts.append(next((i for i in range(a, b) if self.totals[i] >= target), b))
        cuts.append(b)
        ups = dict.fromkeys(horses, 0)
        for x, y in zip(cuts, cuts[1:]):
            if x != y:
                for h, g in self._gain(x, y).items():
                    ups[h] += g > 0
        conf = min(max((t1 / t0 - 1) / FULL_GROWTH, 0.0), 1.0)
        out = {}
        for h in horses:
            var = 0.0
            for key, w in WEIGHTS:
                for i in (a, b):
                    o = self.frames[i][key][h]
                    var += w * w * (_step(o) / o) ** 2 / 12
            base = BASE_OFFSET + BASE_SPAN * math.log(now[h] / SHARE_LOW) / math.log(SHARE_HIGH / SHARE_LOW)
            base = min(max(base, BASE_FLOOR), BASE_CAP)
            excess = max(gain[h] - NOISE_SIGMAS * math.sqrt(var) - floor, 0.0)
            keep = ups[h] / SEGMENTS
            trend = (TREND_MAX * (1 - math.exp(-excess / scale))
                     * (PERSISTENCE_FLOOR + (1 - PERSISTENCE_FLOOR) * keep) * conf)
            value = min(base + trend, INDEX_CAP)
            out[h] = {"index": value, "base": base, "trend": value - base, "gain": gain[h], "persistence": keep}
            if self.scaled:
                held = w0[h] * f0["pool_win"] + p0[h] * f0["pool_pla"]
                inflow = w1[h] * f1["pool_win"] + p1[h] * f1["pool_pla"] - held
                out[h].update(
                    share0=WIN_WEIGHT * w0[h] + PLA_WEIGHT * p0[h], share1=now[h], inflow=inflow,
                    times=(inflow / (t1 - t0)) / (held / t0) if t1 > t0 else None,
                    by_place=value - base >= PICK_TREND and PLA_WEIGHT * math.log(p1[h] / p0[h]) > WIN_WEIGHT * math.log(w1[h] / w0[h]),
                )
        self._scores[(a, b, scale)] = out
        return out

    def _combo_share(self, i: int, pool: str, run: int) -> dict[str, float] | None:
        j = self.combo[pool][i]
        # Shares from before a withdrawal are not comparable.
        if j is None or (run > 0 and j < run):
            return None
        hit = self._combo.get((j, pool))
        if hit is None:
            money = self.frames[j]["combo"][pool]
            total = sum(money.values())
            hit = self._combo[(j, pool)] = {h: v / total for h, v in money.items()}
        return hit

    def build(self, at: int | None = None) -> dict[str, Any] | None:
        if not self.frames:
            return None
        b = len(self.frames) - 1 if at is None else at
        t = self.times[b]
        horses, run = self.fields[b], self.run[b]
        ref = t if self.ref is None else self.ref
        delayed = self.live and self.ref is not None and t > self.ref
        circle_ref = t if delayed else ref
        wanted = min(self.index_at(ref - ANCHOR_MIN * 60), b)
        a = max(wanted, run)
        scale = self.scale(a, b)
        now = self.score(a, b, scale)

        rises = []
        for color, minutes in CIRCLES:
            i = self.index_at(circle_ref - minutes * 60)
            if b > i and t > circle_ref - minutes * 60:
                i = max(i, run)
                if b > i:
                    rises.append((color, self.score(min(a, i), i, scale)))

        marks: dict[str, list[str]] = {h: [] for h in horses}
        for label, pool in COMBO_MARKS:
            s0, s1 = self._combo_share(a, pool, run), self._combo_share(b, pool, run)
            if s0 and s1:
                for h in horses:
                    if s0.get(h) and s1.get(h, 0) / s0[h] >= 1 + COMBO_RISE:
                        marks[h].append(label)

        end, start = self.frames[b], self.frames[a]
        rows = []
        for h in sorted(horses, key=lambda h: (end["win"][h], horse_sort_key(h))):
            circle = None
            for color, then in rises:
                rise = now[h]["index"] - then[h]["index"]
                if rise >= CIRCLE_MIN:
                    circle = {"color": color, "rise": rise}
                    break
            rows.append({"horse": h, "odds": end["win"][h], "odds_start": start["win"][h], **now[h],
                         "green": now[h]["trend"] >= GREEN_MIN, "circle": circle, "marks": marks[h]})
        return {"start": self.times[a], "end": t, "rows": rows, "delayed": delayed, "scale": scale,
                "field_changed": a > wanted, "early": t <= ref - ANCHOR_MIN * 60,
                "starting": a == b and a == self.index_at(ref - ANCHOR_MIN * 60)
                and self.times[a] > ref - (ANCHOR_MIN + 10) * 60}


def top_picks(rows: list[dict[str, Any]]) -> list[list[Any]]:
    """``[horse, index, trend, filled]``: trend of 5 or more first, then by index."""
    lead = sorted((r for r in rows if r["trend"] >= PICK_TREND),
                  key=lambda r: (-r["trend"], -r["index"], horse_sort_key(r["horse"])))[:PICK_COUNT]
    taken = {r["horse"] for r in lead}
    rest = sorted((r for r in rows if r["horse"] not in taken),
                  key=lambda r: (-r["index"], horse_sort_key(r["horse"])))[: PICK_COUNT - len(lead)]
    return [[r["horse"], round(r["index"], 1), round(r["trend"], 1), r["horse"] not in taken] for r in lead + rest]


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, HKT).isoformat(timespec="seconds")


def picks_at(trend: FlowTrend, stamps: list[str], *, sealed: bool) -> dict[str, Any] | None:
    """Top six at the scheduled T-10, from the last frame at or before it."""
    if not stamps or not trend.scheduled:
        return None
    target = trend.ref - PICK_MIN * 60
    out: dict[str, Any] = {"target": _iso(target), "at": None, "stale": False, "picks": [], "status": "pending"}
    if trend.times[-1] < target:
        if sealed:
            out["status"] = "missing"
        return out
    if trend.times[0] > target:
        out["status"] = "missing"
        return out
    i = trend.index_at(target)
    out.update(at=stamps[i], stale=target - trend.times[i] > PICK_STALE_SEC,
               picks=top_picks(trend.build(i)["rows"]), status="ready")
    return out


def race_trend(snapshots: list[OddsSnapshot], post=None) -> tuple[FlowTrend, list[str]]:
    """Prepared index of a race and the timestamp of each of its frames.

    Live and replay both count from the scheduled post, so a frame scores the
    same either way. Only a sealed race without a post time counts from 封盤.
    """
    snaps, seal = sealed_view(snapshots)
    if not snaps:
        return FlowTrend([], None), []
    grid = sample_grid(snaps, seal=seal)
    frames = []
    for s in snaps[: grid.end + 1]:
        ts = snapshot_time(s)
        if ts is None:
            continue
        frames.append({"t": ts.timestamp(), "at": s.fetched_at, "win": s.win, "pla": s.pla,
                       "pool_win": s.pool_win or 0.0, "pool_pla": s.pool_pla or 0.0,
                       "combo": None if s.combo is None else s.combo.money})
    post = post or (grid.post_dt if grid.post_dt is not None else scene_post_time(snaps))
    if post is not None:
        trend = FlowTrend(frames, post.timestamp(), live=True, scaled=True)
        trend.scheduled = True
    else:
        ref = frames[-1]["t"] if frames and seal.sealed else None
        trend = FlowTrend(frames, ref, live=not seal.sealed, scaled=True)
    trend.sealed = bool(seal.sealed)
    return trend, [f["at"] for f in trend.frames]


def pack_trend(trend: FlowTrend, stamps: list[str], at: str | None = None) -> list[Any] | None:
    """``[start, end, flags, rows]``; flags: d delayed, w field changed, e before T-30, s at T-30, a enlarged.

    A row is ``[horse, odds, odds_start, base, trend, flags, rise, index]`` with
    flags g green, r red circle, w white circle, q Q, p QP, l led by 位置.
    A ninth item is ``[share0 %, share1 %, inflow, times]``.
    """
    if not stamps:
        return None
    b = len(stamps) - 1 if at is None else bisect_right(stamps, at) - 1
    if b < 0:
        return None
    out = trend.build(b)
    flags = ("d" if out["delayed"] else "") + ("w" if out["field_changed"] else "") + ("s" if out["starting"] else "e" if out["early"] else "")
    if out["scale"] < TREND_SCALE - 1e-9 and "s" not in flags and "e" not in flags:
        flags += "a"
    rows = []
    for r in out["rows"]:
        c = r["circle"]
        f = ("g" if r["green"] else "") + (c["color"][0] if c else "")
        f += ("q" if "Q" in r["marks"] else "") + ("p" if "QP" in r["marks"] else "")
        f += "l" if r.get("by_place") else ""
        row = [r["horse"], r["odds"], r["odds_start"], round(r["base"], 1), round(r["trend"], 1),
               f, round(c["rise"], 2) if c else None, round(r["index"], 2)]
        if "share0" in r:
            row.append([round(r["share0"] * 100, 2), round(r["share1"] * 100, 2), round(r["inflow"]),
                        None if r["times"] is None else round(r["times"], 2)])
        rows.append(row)
    return [stamps[trend.index_at(out["start"])], stamps[b], flags, rows]


def trend_frames(snapshots: list[OddsSnapshot], times: list[str]) -> list[Any]:
    """Packed index for every timeline frame of a sealed race."""
    trend, stamps = race_trend(snapshots)
    return [pack_trend(trend, stamps, None if i == len(times) - 1 else at) for i, at in enumerate(times)]


def race_picks(snapshots: list[OddsSnapshot]) -> dict[str, Any] | None:
    if not snapshots:
        return None
    trend, stamps = race_trend(snapshots)
    return picks_at(trend, stamps, sealed=trend.sealed)


# Kept apart so stepping through frames cannot empty the shared index cache.
_CACHE = IndexCache(64)


def trend_at(snapshots: list[OddsSnapshot], at: str | None = None) -> list[Any] | None:
    """Packed index of one frame, for open races or before frames are built."""
    if not snapshots:
        return None
    snaps, seal = sealed_view(snapshots)
    if not at:
        return _CACHE.get("trend", snaps, lambda: pack_trend(*race_trend(snaps)))
    if seal.sealed:
        # Same model as the precomputed frames.
        return _CACHE.get("trend", snaps, lambda: pack_trend(*race_trend(snaps), at), at)
    post = scene_post_time(snaps)
    scope = [s for s in snaps if s.fetched_at <= at]
    return _CACHE.get("trend", scope, lambda: pack_trend(*race_trend(scope, post)), post)


def cached_picks(snapshots: list[OddsSnapshot]) -> dict[str, Any] | None:
    return _CACHE.get("picks", snapshots, lambda: race_picks(snapshots)) if snapshots else None
