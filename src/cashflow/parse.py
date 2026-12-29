"""Parse j18 API / fixture payloads into OddsSnapshot."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .models import OddsSnapshot

HKT = ZoneInfo("Asia/Hong_Kong")

# e.g. "2026年12月16日 18:40 跑馬地 草地 第一場 2200米"
_HELPER_TITLE_RE = re.compile(
    r"(?P<year>\d{4})年(?P<month>\d{1,2})月(?P<day>\d{1,2})日"
    r"\s+(?P<hour>\d{1,2}):(?P<minute>\d{2})"
)


def _now_iso() -> str:
    return datetime.now(tz=HKT).isoformat(timespec="milliseconds")


def _parse_odds_map(raw: dict[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    if not raw:
        return out
    for horse, val in raw.items():
        if isinstance(val, dict):
            v = val.get("value")
        else:
            v = val
        if v is None or v == "":
            continue
        try:
            odds = float(v)
        except (TypeError, ValueError):
            continue
        if odds <= 0:
            continue
        out[str(horse)] = odds
    return out


def _parse_pool(raw: dict[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    if not raw:
        return out
    for key, val in raw.items():
        if isinstance(val, dict):
            v = val.get("value")
        else:
            v = val
        if v is None or v == "":
            continue
        try:
            out[str(key)] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def parse_odds_response(
    payload: dict[str, Any],
    *,
    scene_num: int | None = None,
    fetched_at: str | None = None,
    scene_status: int | None = None,
    time_bar: dict[str, int] | None = None,
    focus_type: int | None = None,
    lifecycle: str = "SKIP",
    stagnant_win_frames: int = 0,
) -> OddsSnapshot:
    """Parse calculate/v1/odds JSON (code/data wrapper or bare data)."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        raise ValueError("odds payload missing data object")

    win = _parse_odds_map(data.get("win"))
    pla = _parse_odds_map(data.get("pla"))

    pool_raw = None
    scene = data.get("scene")
    if isinstance(scene, dict):
        json_data = scene.get("json_data") or {}
        pool_raw = json_data.get("pool")
        if not win:
            win = _parse_odds_map(json_data.get("win"))
        if not pla:
            pla = _parse_odds_map(json_data.get("pla"))
    if pool_raw is None:
        pool_raw = data.get("pool")
    pool = _parse_pool(pool_raw)

    sn = scene_num if scene_num is not None else data.get("scene_num")
    if sn is None and isinstance(scene, dict):
        sn = scene.get("scene_num")
    if sn is None:
        raise ValueError("scene_num required")

    date_id = data.get("date_id")
    if date_id is None and isinstance(scene, dict):
        date_id = scene.get("date_id")

    return OddsSnapshot(
        fetched_at=fetched_at or _now_iso(),
        date_id=int(date_id) if date_id is not None else None,
        scene_num=int(sn),
        win=win,
        pla=pla,
        pool=pool,
        scene_status=scene_status,
        focus_type=focus_type,
        time_bar={str(k): int(v) for k, v in (time_bar or {}).items()},
        lifecycle=lifecycle,
        stagnant_win_frames=stagnant_win_frames,
        raw_meta={"code": payload.get("code"), "message": payload.get("message")},
    )


def parse_rank_lifecycle(payload: dict[str, Any]) -> dict[str, Any]:
    """Extract scene_status / time_bar / content type from rank_position/list_v1."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return {"scene_status": None, "time_bar": {}, "content_type": None}

    status = data.get("scene_status")
    content = data.get("scene_content_status") or data.get("content") or {}
    content_type = None
    if isinstance(content, dict):
        content_type = content.get("type")
        if status is None:
            status = content_type

    time_bar = data.get("time_bar") or {}
    return {
        "scene_status": int(status) if status is not None else None,
        "time_bar": {str(k): int(v) for k, v in time_bar.items()},
        "content_type": int(content_type) if content_type is not None else None,
        "date_id": data.get("date_id"),
        "scene_result": data.get("scene_result"),
        "post_time": _optional_int(data.get("time")),
        "meeting_scenes": sorted(
            n
            for n in (_optional_int(k) for k in _as_mapping(data.get("racing_status")))
            if n is not None and n > 0
        ),
    }


def _as_mapping(value: Any) -> dict[str, Any]:
    """timely scene_status / scene_result are dicts in-play and [] when idle."""
    return value if isinstance(value, dict) else {}


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_timely(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize delay/timely.txt JSON (often nested under data.data)."""
    root = payload
    if isinstance(payload.get("data"), dict):
        root = payload["data"]
        if isinstance(root.get("data"), dict):
            root = root["data"]

    scene_status = _as_mapping(root.get("scene_status"))
    scene_result = _as_mapping(root.get("scene_result"))
    return {
        "running_status": root.get("running_status"),
        "date_id": root.get("date_id"),
        "date_val": root.get("date_val"),
        "scene_count": root.get("scene_count"),
        "timely_time": root.get("time"),
        "first_running_time": _optional_int(root.get("first_running_time")),
        "last_running_time": _optional_int(root.get("last_running_time")),
        "focus_scene": scene_status.get("scene_num"),
        "focus_type": scene_status.get("type"),
        "result_scene": scene_result.get("scene_num"),
        "result_sort": scene_result.get("sort_result"),
        "raw_scene_status": scene_status,
        "raw_scene_result": scene_result,
    }


def odds_are_usable(
    snap: OddsSnapshot,
    *,
    date_id: int | None = None,
) -> bool:
    """True when WIN/PLA odds and a WIN or PLA pool exist for this meeting."""
    if date_id is not None:
        if snap.date_id is None or int(snap.date_id) != int(date_id):
            return False
    if not snap.win or not snap.pla:
        return False
    return snap.pool_win > 0 or snap.pool_pla > 0


def snapshot_from_flat(
    *,
    fetched_at: str,
    scene_num: int,
    win: dict[str, Any],
    pool: dict[str, Any],
    pla: dict[str, Any] | None = None,
    date_id: int | None = None,
    scene_status: int | None = None,
    time_bar: dict[str, int] | None = None,
    lifecycle: str = "SKIP",
    stagnant_win_frames: int = 0,
) -> OddsSnapshot:
    """Build snapshot from flattened fixture shapes (retest / synthetic)."""
    return OddsSnapshot(
        fetched_at=fetched_at,
        date_id=date_id,
        scene_num=scene_num,
        win=_parse_odds_map(win),
        pla=_parse_odds_map(pla),
        pool=_parse_pool(pool),
        scene_status=scene_status,
        time_bar={str(k): int(v) for k, v in (time_bar or {}).items()},
        lifecycle=lifecycle,
        stagnant_win_frames=stagnant_win_frames,
    )


def utc_now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="milliseconds")


def parse_helper_title(title: str | None) -> datetime | None:
    """Parse post time from helper race title (HKT). Returns None on failure."""
    if not title or not isinstance(title, str):
        return None
    m = _HELPER_TITLE_RE.search(title.strip())
    if not m:
        return None
    try:
        return datetime(
            int(m.group("year")),
            int(m.group("month")),
            int(m.group("day")),
            int(m.group("hour")),
            int(m.group("minute")),
            tzinfo=HKT,
        )
    except ValueError:
        return None


def parse_helper_schedule(payload: dict[str, Any]) -> dict[int, datetime]:
    """Map scene_num → post datetime from calculate/v1/tool/helper payload."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return {}
    # v2-style: data.data is the race map
    races = data.get("data") if isinstance(data.get("data"), dict) else data
    if not isinstance(races, dict):
        return {}

    out: dict[int, datetime] = {}
    for key, race in races.items():
        if not isinstance(race, dict):
            continue
        try:
            scene_num = int(key)
        except (TypeError, ValueError):
            continue
        post = parse_helper_title(race.get("title"))
        if post is not None:
            out[scene_num] = post
    return out
