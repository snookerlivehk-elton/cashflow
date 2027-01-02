"""Display-only 資金趨向指數: a 0-100 score per horse.

Base points come from the horse's share of 獨贏 and 位置 on a log scale.
Trend points come from how far that share has risen since 30 minutes before
the off, net of odds rounding noise. Nothing here feeds 綜合指數.

Frames are dicts ``{"t", "win", "pla", "pool_win", "pool_pla", "combo"}`` in
time order, cut at 封盤.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from typing import Any

from .index_cache import IndexCache
from .models import OddsSnapshot
from .ranking import horse_sort_key
from .sampling import sample_grid, scene_post_time, snapshot_time
from .seal import sealed_view

WEIGHTS = (("win", 0.6), ("pla", 0.4))
ANCHOR_MIN = 30
BASE_FLOOR, BASE_CAP, BASE_OFFSET, BASE_SPAN = 5.0, 70.0, 10.0, 60.0
SHARE_LOW, SHARE_HIGH = 0.01, 0.25
TREND_MAX, TREND_SCALE, NOISE_SIGMAS = 50.0, 0.4, 2.0
SEGMENTS, PERSISTENCE_FLOOR, FULL_GROWTH = 4, 0.5, 0.2
INDEX_CAP = 100.0
GREEN_MIN = 20.0
CIRCLES = (("red", 2), ("white", 5))  # red wins
CIRCLE_MIN = 5.0
COMBO_MARKS = (("Q", "QIN"), ("QP", "QPL"))
COMBO_RISE = 0.25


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

    def __init__(self, frames: list[dict[str, Any]], ref_epoch: float | None, *, live: bool = False) -> None:
        self.frames = [f for f in frames if f["pool_win"] > 0 and f["pool_pla"] > 0 and _field(f)]
        self.ref = ref_epoch
        self.live = live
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
        self._scores: dict[tuple[int, int], dict[str, dict[str, float]]] = {}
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

    def score(self, a: int, b: int) -> dict[str, dict[str, float]]:
        hit = self._scores.get((a, b))
        if hit is not None:
            return hit
        horses = self.fields[b]
        now = dict.fromkeys(horses, 0.0)
        for (_, w), s in zip(WEIGHTS, self._share(b)):
            for h in horses:
                now[h] += w * s[h]
        gain = self._gain(a, b)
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
            excess = max(gain[h] - NOISE_SIGMAS * math.sqrt(var), 0.0)
            keep = ups[h] / SEGMENTS
            trend = (TREND_MAX * (1 - math.exp(-excess / TREND_SCALE))
                     * (PERSISTENCE_FLOOR + (1 - PERSISTENCE_FLOOR) * keep) * conf)
            value = min(base + trend, INDEX_CAP)
            out[h] = {"index": value, "base": base, "trend": value - base, "gain": gain[h], "persistence": keep}
        self._scores[(a, b)] = out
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
        now = self.score(a, b)

        rises = []
        for color, minutes in CIRCLES:
            i = self.index_at(circle_ref - minutes * 60)
            if b > i and t > circle_ref - minutes * 60:
                i = max(i, run)
                if b > i:
                    rises.append((color, self.score(min(a, i), i)))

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
        return {"start": self.times[a], "end": t, "rows": rows, "delayed": delayed,
                "field_changed": a > wanted, "early": t <= ref - ANCHOR_MIN * 60,
                "starting": a == b and a == self.index_at(ref - ANCHOR_MIN * 60)
                and self.times[a] > ref - (ANCHOR_MIN + 10) * 60}


def race_trend(snapshots: list[OddsSnapshot], post=None) -> tuple[FlowTrend, list[str]]:
    """Prepared index of a race and the timestamp of each of its frames.

    Sealed races count back from 封盤, open ones from the scheduled post.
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
    if seal.sealed:
        ref = frames[-1]["t"] if frames else None
    else:
        post = post or (grid.post_dt if grid.post_dt is not None else scene_post_time(snaps))
        ref = None if post is None else post.timestamp()
    trend = FlowTrend(frames, ref, live=not seal.sealed)
    return trend, [f["at"] for f in trend.frames]


def pack_trend(trend: FlowTrend, stamps: list[str], at: str | None = None) -> list[Any] | None:
    """``[start, end, flags, rows]``; flags: d delayed, w field changed, e before T-30, s at T-30.

    A row is ``[horse, odds, odds_start, base, trend, flags, rise, index]`` with
    flags g green, r red circle, w white circle, q Q, p QP.
    """
    if not stamps:
        return None
    b = len(stamps) - 1 if at is None else bisect_right(stamps, at) - 1
    if b < 0:
        return None
    out = trend.build(b)
    flags = ("d" if out["delayed"] else "") + ("w" if out["field_changed"] else "") + ("s" if out["starting"] else "e" if out["early"] else "")
    rows = []
    for r in out["rows"]:
        c = r["circle"]
        f = ("g" if r["green"] else "") + (c["color"][0] if c else "")
        f += ("q" if "Q" in r["marks"] else "") + ("p" if "QP" in r["marks"] else "")
        rows.append([r["horse"], r["odds"], r["odds_start"], round(r["base"], 1), round(r["trend"], 1),
                     f, round(c["rise"], 2) if c else None, round(r["index"], 2)])
    return [stamps[trend.index_at(out["start"])], stamps[b], flags, rows]


def trend_frames(snapshots: list[OddsSnapshot], times: list[str]) -> list[Any]:
    """Packed index for every timeline frame of a sealed race."""
    trend, stamps = race_trend(snapshots)
    return [pack_trend(trend, stamps, None if i == len(times) - 1 else at) for i, at in enumerate(times)]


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
        # Count back from 封盤, as the precomputed frames do.
        return _CACHE.get("trend", snaps, lambda: pack_trend(*race_trend(snaps), at), at)
    post = scene_post_time(snaps)
    scope = [s for s in snaps if s.fetched_at <= at]
    return _CACHE.get("trend", scope, lambda: pack_trend(*race_trend(scope, post)), post)
