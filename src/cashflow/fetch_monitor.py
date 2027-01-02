"""Fetch monitoring: a per-race-day log of every upstream fetch and its report.

``MonitoredPoller`` wraps the poller without changing what it fetches. Each
fetch (with its retries) is one line in ``data/fetch_log/{date_id}.jsonl``.
Logging errors are swallowed so polling carries on.
"""

from __future__ import annotations

import json
import logging
import re
import statistics
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .client import RateLimited
from .hit_rate import incomplete_odds
from .hypothetical_returns import seal_win_odds
from .lifecycle import cadence_for_minutes_to_post
from .models import Lifecycle, OddsSnapshot
from .parse import HKT
from .poller import Poller
from .sampling import scene_post_time, snapshot_time
from .seal import sealed_view

log = logging.getLogger(__name__)

KEEP_DAYS = 15
MAX_DAY_BYTES = 30 * 1024 * 1024
MAX_TOTAL_BYTES = 150 * 1024 * 1024
GAP_FACTOR = 3.0
GAP_MIN_SEC = 30.0
PHASES = (("far", "T-120 前"), ("mid", "T-120 至 T-30"), ("late", "T-30 至 T-5"), ("final", "T-5 後"))
_FILE_RE = re.compile(r"^(\d+)\.jsonl$")


def default_log_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "fetch_log"


def gap_limit(interval: float) -> float:
    """Seconds without data before it counts as a gap or a delay."""
    return max(GAP_MIN_SEC, GAP_FACTOR * float(interval))


def _iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, tz=HKT).isoformat(timespec="seconds")


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 1) if values else None


def _phase(minutes: float | None) -> str:
    if minutes is None:
        return "far"
    if minutes > 120:
        return "far"
    if minutes > 30:
        return "mid"
    return "late" if minutes > 5 else "final"


def reason_of(exc: BaseException) -> str:
    text = str(exc)
    if isinstance(exc, RateLimited):
        return "HTTP 429"
    found = re.search(r"HTTP (\d{3})", text)
    if found:
        return f"HTTP {found.group(1)}"
    low = text.lower()
    if isinstance(exc, TimeoutError) or "timed out" in low or "timeout" in low:
        return "逾時"
    if "refused" in low:
        return "拒絕連線"
    if "non-json" in low or isinstance(exc, (ValueError, AttributeError, TypeError, KeyError)):
        return "格式錯誤"
    if isinstance(exc, OSError) or "network error" in low or "disconnect" in low:
        return "連線中斷"
    return "其他錯誤"


class FetchLog:
    def __init__(self, directory: str | Path, *, keep_days: int = KEEP_DAYS,
                 max_day_bytes: int = MAX_DAY_BYTES, max_total_bytes: int = MAX_TOTAL_BYTES) -> None:
        self.directory = Path(directory)
        self.keep_days = keep_days
        self.max_day_bytes = max_day_bytes
        self.max_total_bytes = max_total_bytes
        self._lock = threading.Lock()
        self._day: int | None = None
        self._size = 0

    def path_for(self, date_id: int) -> Path:
        return self.directory / f"{int(date_id)}.jsonl"

    def days(self) -> list[int]:
        if not self.directory.is_dir():
            return []
        return sorted(int(m.group(1)) for p in self.directory.iterdir() if (m := _FILE_RE.match(p.name)))

    def prune(self, keep: int) -> None:
        days = [d for d in self.days() if d != keep]
        while len(days) >= self.keep_days:
            self.path_for(days.pop(0)).unlink(missing_ok=True)
        sizes = {d: self.path_for(d).stat().st_size for d in days}
        # Leave room for the current day to grow to its cap.
        while days and sum(sizes[d] for d in days) + self.max_day_bytes > self.max_total_bytes:
            self.path_for(days.pop(0)).unlink(missing_ok=True)

    def write(self, date_id: int, row: dict[str, Any]) -> None:
        try:
            line = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            with self._lock:
                path = self.path_for(date_id)
                if self._day != date_id:
                    self.directory.mkdir(parents=True, exist_ok=True)
                    self.prune(int(date_id))
                    self._size = path.stat().st_size if path.exists() else 0
                    self._day = date_id
                if self._size + len(line) > self.max_day_bytes:
                    return
                with path.open("ab") as fh:
                    fh.write(line)
                self._size += len(line)
        except Exception as exc:  # noqa: BLE001
            log.warning("fetch log write failed: %s", exc)

    def read(self, date_id: int) -> list[dict[str, Any]]:
        rows = []
        try:
            with self.path_for(date_id).open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            return []
        return rows


def _content(api: str, value: Any) -> Any:
    if api == "odds":
        snap = value[1]
        return (snap.win, snap.pla, snap.pool)
    if api == "rank":
        raw = value[0]
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        return (data.get("scene_status"), data.get("qin_list"), data.get("qpl_list"))
    return {k: v for k, v in value.items() if k != "timely_time"}


class MonitoredPoller(Poller):
    """Poller that logs each fetch. Fetching itself is unchanged."""

    def __init__(self, client, store, config=None, **kwargs) -> None:
        super().__init__(client, store, config, **kwargs)
        self.fetch_log = FetchLog(default_log_dir(store.path))
        self._seen: dict[tuple[Any, ...], Any] = {}
        self._mon = threading.local()

    def _read_rank(self, scene_num: int):
        self._mon.api = ("rank", scene_num)
        return super()._read_rank(scene_num)

    def _read_odds(self, scene_num: int):
        self._mon.api = ("odds", scene_num)
        return super()._read_odds(scene_num)

    def _fetch(self, call: Callable[[], Any]) -> Any:
        tries: list[str] = []
        self._mon.api = ("timely", None)

        def attempt():
            try:
                value = call()
            except Exception as exc:
                tries.append(reason_of(exc))
                raise
            tries.append("")
            return value

        began, wall = time.monotonic(), time.time()
        try:
            value = super()._fetch(attempt)
        except Exception as exc:
            self._log(wall, began, tries, None, exc)
            raise
        self._log(wall, began, tries, value, None)
        return value

    def _log(self, wall, began, tries, value, exc) -> None:
        try:
            api, scene = self._mon.api
            day = self.date_id
            if api == "timely" and exc is None and value.get("date_id") is not None:
                day = int(value["date_id"])
            if day is None:
                day = self.store.latest_date_id()
            if day is None or self.config.dry_run:
                return
            budget = getattr(self._local, "budget", None)
            row: dict[str, Any] = {
                "t": round(wall, 3), "s": scene, "api": api,
                "ms": round((time.monotonic() - began) * 1000),
                "ok": exc is None, "r": max(0, len(tries) - 1),
                "iv": None if budget is None else budget.interval,
            }
            errors = [t for t in tries if t]
            if exc is not None:
                row["err"] = errors[-1] if errors else "限流暫停"
            elif errors:
                row["err"] = errors[-1]
            if exc is None:
                key = (day, api, scene)
                now = _content(api, value)
                row["chg"] = key not in self._seen or self._seen[key] != now
                if len(self._seen) > 100:
                    self._seen.clear()
                self._seen[key] = now
            self.fetch_log.write(int(day), row)
        except Exception as err:  # noqa: BLE001
            log.warning("fetch log skipped: %s", err)

    def delay_status(self, scene: int, last: OddsSnapshot | None) -> dict[str, Any]:
        """Whether the live data of one scene is overdue."""
        out: dict[str, Any] = {"scene_num": scene, "delayed": False, "age_sec": None, "last_at": None}
        rt = self.runtime.get(int(scene))
        if rt is None or last is None or not self.meeting_active:
            return out
        try:
            life = Lifecycle(rt.lifecycle)
        except ValueError:
            return out
        if life in (Lifecycle.SEALED, Lifecycle.CLOSED, Lifecycle.SKIP) or last.lifecycle in ("SEALED", "CLOSED"):
            return out
        ts = snapshot_time(last)
        if ts is None:
            return out
        limit = gap_limit(self._scene_cadence(int(scene), life))
        age = max(0.0, (self._wall_now() - ts).total_seconds())
        return {**out, "delayed": age > limit, "age_sec": round(age), "limit_sec": round(limit),
                "last_at": last.fetched_at}


def _fetch_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in rows if r.get("ok")]
    fails = [r for r in rows if not r.get("ok")]
    return {
        "fetches": len(rows),
        "failed": len(fails),
        "success_rate": round(len(ok) / len(rows), 4) if rows else None,
        "retries": sum(int(r.get("r") or 0) for r in rows),
        "recovered": sum(1 for r in ok if r.get("r")),
        "median_ms": _median([r["ms"] for r in ok if r.get("ms") is not None]),
        "reasons": dict(Counter(r.get("err") or "其他錯誤" for r in fails).most_common()),
    }


def _combo_matches(seen: Any, payout: Any) -> bool:
    try:
        seen, paid = float(seen), float(payout) / 10.0
    except (TypeError, ValueError):
        return False
    if seen >= 999:
        return paid >= 999
    step = 1.0 if seen >= 10 else 0.1
    return -0.001 <= paid - seen < step + 0.001


def final_check(snaps: list[OddsSnapshot], combo_rows: list[dict[str, Any]], race: dict[str, Any] | None) -> dict[str, Any]:
    """Whether payouts are stored and the last stored odds agree with them."""
    race = race or {}
    payouts = race.get("payouts") or {}
    need = ["WIN", "PLACE", "QUINELLA"] + (["QUINELLA PLACE"] if len(snaps[-1].win) >= 7 else [])
    missing = [p for p in need if not payouts.get(p)]
    win = incomplete_odds(seal_win_odds(snaps), race)
    combo_bad, combo_seen = [], 0
    last = combo_rows[-1] if combo_rows else {}
    for pool, key, name in (("QUINELLA", "qin", "連贏"), ("QUINELLA PLACE", "qpl", "位置Q")):
        table = last.get(key) or {}
        if not table:
            continue
        for row in payouts.get(pool) or []:
            parts = str(row.get("combo") or "").replace(" ", "").split(",")
            if len(parts) != 2 or not all(p.isdigit() for p in parts):
                continue
            pair = "_".join(sorted(parts, key=int))
            combo_seen += 1
            if not _combo_matches(table.get(pair), row.get("amount")):
                paid = (row.get("amount") or 0) / 10
                combo_bad.append(f"{name} {pair.replace('_', '-')} 存 {table.get(pair, '—')}／派彩 {paid:g}")
    return {
        "payouts_ok": not missing,
        "payouts_missing": missing,
        "win_ok": None if win is None else not win["incomplete"],
        "combo_ok": None if not combo_seen else not combo_bad,
        "combo_mismatch": combo_bad,
    }


def scene_report(snaps: list[OddsSnapshot], rows: list[dict[str, Any]], *, now: float | None = None) -> dict[str, Any]:
    view, seal = sealed_view(snaps)
    end = seal.anchor_index if seal.sealed and seal.anchor_index is not None else len(view) - 1
    post = scene_post_time(view) if view else None
    post_ts = post.timestamp() if post else None
    gaps, spacing = [], {k: [] for k, _ in PHASES}
    changes = {k: [] for k, _ in PHASES}
    prev = last_change = None
    for snap in view[: end + 1]:
        stamp = snapshot_time(snap)
        if stamp is None:
            continue
        ts = stamp.timestamp()
        mins = None if post_ts is None else (post_ts - ts) / 60
        phase = _phase(mins)
        content = (snap.win, snap.pla, snap.pool_win, snap.pool_pla)
        if prev is not None:
            gap = ts - prev[0]
            expected = cadence_for_minutes_to_post(prev[1], lifecycle=prev[2])
            spacing[phase].append(gap)
            if gap > gap_limit(expected):
                gaps.append({"from": _iso(prev[0]), "to": _iso(ts), "sec": round(gap), "expected": expected})
            if content != prev[3]:
                if last_change is not None:
                    changes[phase].append(ts - last_change)
                last_change = ts
        else:
            last_change = ts
        prev = (ts, mins, snap.lifecycle, content)
    last_ts = snapshot_time(view[-1]).timestamp() if view else None
    if now is not None and prev is not None and not seal.sealed and view[-1].lifecycle != "CLOSED":
        expected = cadence_for_minutes_to_post(prev[1], lifecycle=prev[2])
        if now - last_ts > gap_limit(expected):
            gaps.append({"from": _iso(last_ts), "to": None, "sec": round(now - last_ts), "expected": expected})
    return {
        "snapshots": len(view),
        "sealed": seal.sealed,
        "last_ok": _iso(last_ts),
        "gaps": gaps,
        "gap_sec": sum(g["sec"] for g in gaps),
        "phases": [
            {"key": k, "label": label, "fetch_sec": _median(spacing[k]), "change_sec": _median(changes[k])}
            for k, label in PHASES
        ],
        **_fetch_stats(rows),
    }


def build_report(store, combos, results, fetch_log: FetchLog, date_id: int, *, live: bool = False) -> dict[str, Any]:
    rows = fetch_log.read(date_id)
    by_scene: dict[Any, list] = {}
    for r in rows:
        by_scene.setdefault(r.get("s"), []).append(r)
    races = (results.load(int(date_id)) or {}).get("races") or {}
    scenes = sorted(set(store.scenes_for(int(date_id))) | {s for s in by_scene if isinstance(s, int)})
    now = time.time() if live else None
    out = []
    for n in scenes:
        snaps = store.load_scene(n, date_id=int(date_id))
        item = {"scene_num": n, **scene_report(snaps, by_scene.get(n, []), now=now)}
        if snaps and item["sealed"]:
            item["final"] = final_check(snaps, combos.load_scene(int(date_id), n), races.get(str(n)))
        out.append(item)
    return {
        "date_id": int(date_id),
        "live": live,
        "has_log": bool(rows),
        "total": _fetch_stats(rows),
        "timely": _fetch_stats(by_scene.get(None, [])),
        "scenes": out,
    }


class ReportCache:
    def __init__(self, ttl: float = 10.0) -> None:
        self.ttl = ttl
        self._items: dict[tuple[int, bool], tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def get(self, key: tuple[int, bool], build: Callable[[], dict]) -> dict:
        with self._lock:
            hit = self._items.get(key)
            if hit and time.monotonic() - hit[0] < self.ttl:
                return hit[1]
            value = build()
            if len(self._items) > 20:
                self._items.clear()
            self._items[key] = (time.monotonic(), value)
            return value
