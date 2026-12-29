"""Non-money reference data per race day, kept under ``data/form/``.

Jockey, trainer, draw, weight, rating and form records. Reference only:
nothing here is read by any scoring path.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .parse import HKT, parse_helper_title
from .result_store import ResultStore

log = logging.getLogger(__name__)

HELPER_FIELDS = {
    "name": "name",
    "jockey": "jockey",
    "trainer": "trainer",
    "weight": "handicapWeight",
    "rating": "runnerRating",
    "age_sex": "sexorage",
    "career": "match_all",
    "season": "match_current",
    "class_record": "match_shift",
    "venue_record": "match_place",
    "distance_record": "match_road",
    "venue_distance_record": "match_placeRoad",
    "jockey_record": "match_jockey",
    "last_run_log": "lastMatchLog",
}
RESULT_FIELDS = ("jockey", "trainer", "draw", "weight")


def default_form_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "form"


def _value(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return None if text in {"", "-", "---"} else text


def parse_helper_form(payload: Mapping[str, Any]) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    races = data.get("data") if isinstance(data.get("data"), dict) else data
    out: dict[str, Any] = {}
    race_date = None
    for key, race in (races or {}).items():
        if not str(key).isdigit() or not isinstance(race, dict):
            continue
        horses: dict[str, Any] = {}
        for row in race.get("horse") or []:
            if not isinstance(row, dict) or not str(row.get("num") or "").isdigit():
                continue
            item = {name: _value(row.get(src)) for name, src in HELPER_FIELDS.items()}
            last = row.get("lastMatch") if isinstance(row.get("lastMatch"), dict) else {}
            item["last_run_date"] = _value(last.get("date"))
            item["last_run_race"] = _value(last.get("scene"))
            horses[str(row["num"])] = {k: v for k, v in item.items() if v is not None}
        if not horses:
            continue
        post = parse_helper_title(race.get("title"))
        if post is not None and race_date is None:
            race_date = post.date().isoformat()
        out[str(int(key))] = {"title": race.get("title"), "horses": horses}
    return {"race_date": race_date, "races": out}


def _save(store: ResultStore, date_id: int, payload: dict[str, Any], old: Mapping[str, Any]) -> bool:
    strip = lambda d: {k: v for k, v in d.items() if k != "updated_at"}  # noqa: E731
    if old and strip(old) == strip(payload):
        return False
    payload["updated_at"] = datetime.now(tz=HKT).isoformat(timespec="seconds")
    store.save(date_id, payload)
    return True


def save_helper_form(directory: str | Path, date_id: int, payload: Mapping[str, Any],
                     race_date: str | None = None) -> bool:
    parsed = parse_helper_form(payload)
    if not parsed["races"]:
        return False
    if race_date and parsed["race_date"] and parsed["race_date"] != race_date:
        return False
    store = ResultStore(directory)
    old = store.load(date_id) or {}
    races = dict(old.get("races") or {})
    for scene, race in parsed["races"].items():
        prev = races.get(scene) or {}
        horses = {h: dict(v) for h, v in (prev.get("horses") or {}).items()}
        for horse, item in race["horses"].items():
            merged = dict(horses.get(horse) or {})
            for k, v in item.items():
                merged.setdefault(k, v)
            horses[horse] = merged
        races[scene] = {**prev, "title": race["title"], "horses": horses}
    new = {**old, "date_id": int(date_id), "race_date": old.get("race_date") or parsed["race_date"],
           "races": races, "reference_only": True}
    return _save(store, date_id, new, old)


def merge_result_form(directory: str | Path, date_id: int, meeting: Mapping[str, Any]) -> bool:
    """Add draw and the official jockey, trainer and weight from race results."""
    found = {
        str(scene): race.get("runners") or []
        for scene, race in (meeting.get("races") or {}).items()
        if isinstance(race, Mapping) and race.get("runners")
    }
    if not found:
        return False
    store = ResultStore(directory)
    old = store.load(date_id) or {}
    races = json.loads(json.dumps(old.get("races") or {}))
    for scene, runners in found.items():
        horses = races.setdefault(scene, {}).setdefault("horses", {})
        for runner in runners:
            item = horses.setdefault(str(runner.get("horse")), {})
            for name in RESULT_FIELDS:
                value = _value(runner.get(name))
                if value is not None:
                    item[name] = value
    new = {**old, "date_id": int(date_id), "race_date": old.get("race_date") or meeting.get("race_date"),
           "races": races, "reference_only": True}
    return _save(store, date_id, new, old)
