"""Horse identity cards for the funds table.

Names, jockeys and trainers come from the stored helper form. Barrier
draws come from the rank ``horse_list``, or from the official result in the
stored form when no rank card was kept. Missing fields stay empty.
Nothing here is scored.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Mapping

from .form_store import default_form_dir
from .result_store import ResultStore

log = logging.getLogger(__name__)

CARD_FIELDS = ("name", "draw", "jockey", "trainer")


def default_runner_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "runners"


def _text(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return None if text in {"", "-", "---"} else text


def parse_rank_runners(payload: Mapping[str, Any] | None) -> dict[str, dict[str, str]]:
    """Read declared runners from rank ``horse_list.normal``. Alternates stay out."""
    data = payload.get("data") if isinstance(payload, Mapping) and isinstance(payload.get("data"), dict) else payload
    horse_list = (data or {}).get("horse_list") if isinstance(data, Mapping) else None
    rows = []
    if isinstance(horse_list, Mapping):
        rows = horse_list.get("normal") or []
    elif isinstance(horse_list, list):
        rows = horse_list
    out: dict[str, dict[str, str]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        num = _text(row.get("num"))
        if num is None or not num.isdigit():
            continue
        item = {
            "name": _text(row.get("name_ch")) or _text(row.get("name")),
            "draw": _text(row.get("barDraw")),
            "jockey": _text(row.get("jockey_name_full")) or _text(row.get("jockey_name")),
            "trainer": _text(row.get("trainer_name_full")) or _text(row.get("trainer_name")),
        }
        out[num] = {key: value for key, value in item.items() if value is not None}
    return out


def save_rank_runners(
    directory: str | Path,
    date_id: int,
    scene: int,
    payload: Mapping[str, Any] | None,
) -> bool:
    horses = parse_rank_runners(payload)
    if not horses:
        return False
    path = Path(directory) / f"{int(date_id)}_scene{int(scene)}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"date_id": int(date_id), "scene_num": int(scene), "horses": horses}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return True


def load_rank_runners(directory: str | Path, date_id: int, scene: int) -> dict[str, dict[str, str]]:
    path = Path(directory) / f"{int(date_id)}_scene{int(scene)}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("failed to read runners %s: %s", path, exc)
        return {}
    horses = data.get("horses") if isinstance(data, dict) else None
    return horses if isinstance(horses, dict) else {}


def load_form_horses(store_path: str | Path, date_id: int | None, scene: int) -> dict[str, dict[str, Any]]:
    if date_id is None:
        return {}
    stored = ResultStore(default_form_dir(store_path)).load(int(date_id)) or {}
    race = (stored.get("races") or {}).get(str(int(scene))) or {}
    horses = race.get("horses") or {}
    return horses if isinstance(horses, dict) else {}


def horse_card(
    horse: str,
    *,
    form: Mapping[str, Any] | None,
    rank: Mapping[str, Any] | None,
) -> dict[str, str | None]:
    form = form or {}
    rank = rank or {}
    name = _text(form.get("name")) or _text(rank.get("name"))
    draw = _text(rank.get("draw")) or _text(form.get("draw"))
    jockey = _text(form.get("jockey")) or _text(rank.get("jockey"))
    trainer = _text(form.get("trainer")) or _text(rank.get("trainer"))
    return {"name": name, "draw": draw, "jockey": jockey, "trainer": trainer}


def attach_horse_cards(
    payload: dict[str, Any],
    *,
    store_path: str | Path,
    scene: int,
    date_id: int | None,
) -> dict[str, Any]:
    form = load_form_horses(store_path, date_id, scene)
    rank = load_rank_runners(default_runner_dir(store_path), date_id, scene) if date_id is not None else {}
    rows = payload.get("rows")
    if isinstance(rows, list):
        for row in rows:
            horse = str(row.get("horse"))
            row.update(horse_card(horse, form=form.get(horse), rank=rank.get(horse)))
    horse = payload.get("horse")
    if horse is not None:
        payload.update(horse_card(str(horse), form=form.get(str(horse)), rank=rank.get(str(horse))))
    return payload
