"""Stable JSON API (v1) for J18 to poll late-money rankings and lifecycle.

Reuses existing store / leaderboard / curve / checkpoint builders.
Optional API-key auth via env ``CASHFLOW_API_KEY`` (header or query).
When the key is unset/empty, v1 routes are open (local / UI-friendly).
"""

from __future__ import annotations

import hmac
import os
from typing import Any, Mapping
from urllib.parse import parse_qs

from .ranking import PLA_SCORE_WEIGHT

API_VERSION = "v1"
SEALED_ZH = "封盤"
SCORE_BASIS = "delta_win + delta_pla + delta_qin + delta_qpl"
API_KEY_ENV = "CASHFLOW_API_KEY"
API_KEY_HEADER = "X-API-Key"


def api_key_configured() -> str | None:
    """Return configured API key, or None when auth is disabled."""
    raw = os.environ.get(API_KEY_ENV)
    if raw is None:
        return None
    key = raw.strip()
    return key or None


def extract_request_api_key(
    headers: Mapping[str, str],
    query: Mapping[str, list[str]] | None = None,
) -> str | None:
    """Pull key from ``X-API-Key``, ``Authorization: Bearer``, or ``?api_key=``."""
    # BaseHTTPRequestHandler normalizes header names to Title-Case
    for name in (API_KEY_HEADER, "X-Api-Key", "x-api-key"):
        val = headers.get(name)
        if val:
            return val.strip()
    # Case-insensitive scan (handler headers are typically Title-Case)
    for k, v in headers.items():
        if k.lower() == "x-api-key" and v:
            return v.strip()
        if k.lower() == "authorization" and v:
            text = v.strip()
            if text.lower().startswith("bearer "):
                return text[7:].strip()
    if query:
        for key_name in ("api_key", "apikey"):
            vals = query.get(key_name)
            if vals and vals[0]:
                return str(vals[0]).strip()
    return None


def check_api_key(
    headers: Mapping[str, str],
    query: Mapping[str, list[str]] | None = None,
    *,
    expected: str | None = None,
) -> tuple[bool, str | None]:
    """Return (ok, error_message). ok=True when auth disabled or key matches."""
    want = expected if expected is not None else api_key_configured()
    if not want:
        return True, None
    got = extract_request_api_key(headers, query)
    if not got:
        return False, "missing api key (use X-API-Key header or ?api_key=)"
    if not hmac.compare_digest(got, want):
        return False, "invalid api key"
    return True, None


def ranking_meta() -> dict[str, Any]:
    return {
        "score_basis": SCORE_BASIS,
        "pla_weight": PLA_SCORE_WEIGHT,
        "sealed_label_zh": SEALED_ZH,
        "disclaimer": "estimated from pool + odds; not official per-horse investment",
    }


def _scene_row(
    state: Any,
    scene_num: int,
    *,
    include_minutes: bool = True,
) -> dict[str, Any]:
    from .leaderboard import race_state_for
    from .seal import effective_lifecycle

    from .store import meeting_date_id

    date_id = meeting_date_id(state.store, getattr(state.poller, "date_id", None))
    snaps = state.store.load_scene(scene_num, date_id=date_id)
    if not snaps:
        return {
            "scene_num": scene_num,
            "lifecycle": None,
            "race_state": "unknown",
            "sealed": False,
            "sealed_zh": None,
            "snapshot_count": 0,
            "date_id": None,
            "fetched_at": None,
            "scene_status": None,
            "minutes_to_post": (
                state.poller.minutes_to_post(scene_num) if include_minutes else None
            ),
        }

    life = effective_lifecycle(snaps)
    rs, message = race_state_for(life, snaps)
    if rs == "open" and life in {None, "SKIP"} and len(snaps) < 2:
        rs = "unknown"
    sealed = rs == "sealed" or life == "SEALED"
    row: dict[str, Any] = {
        "scene_num": scene_num,
        "lifecycle": life,
        "race_state": rs,
        "sealed": sealed,
        "sealed_zh": SEALED_ZH if sealed else None,
        "message": message,
        "snapshot_count": len(snaps),
        "date_id": snaps[-1].date_id,
        "fetched_at": snaps[-1].fetched_at,
        "scene_status": snaps[-1].scene_status,
    }
    if include_minutes:
        row["minutes_to_post"] = state.poller.minutes_to_post(scene_num)
    return row


def meeting_payload(state: Any) -> dict[str, Any]:
    """Current meeting + all scenes (lifecycle / 封盤) for J18 bootstrap."""
    from .store import meeting_date_id

    date_id = meeting_date_id(state.store, getattr(state.poller, "date_id", None))
    meeting_has_snaps = any(
        state.store.load_scene(n, date_id=date_id) for n in state.scenes
    ) if date_id is not None else False
    scenes = []
    for n in state.scenes:
        row = _scene_row(state, n)
        leftover_only = (
            meeting_has_snaps
            and not row.get("snapshot_count")
            and bool(state.store.load_scene(n))
        )
        if leftover_only:
            continue
        scenes.append(row)
    focus = getattr(state.poller, "focus_scene", None)

    return {
        "api_version": API_VERSION,
        "meeting_active": state.poller.meeting_active,
        "running_status": state.poller.running_status,
        "date_id": date_id,
        "focus_scene": focus,
        "poller_running": state.poller_running,
        "default_scene": state.default_scene,
        "default_window_sec": state.window,
        "late_window_sec": state.late_window_sec,
        "ranking": ranking_meta(),
        "scenes": scenes,
    }


def scenes_payload(state: Any) -> dict[str, Any]:
    """Per-scene lifecycle / 封盤 list (lighter than full meeting)."""
    meeting = meeting_payload(state)
    return {
        "api_version": API_VERSION,
        "meeting_active": meeting["meeting_active"],
        "running_status": meeting["running_status"],
        "date_id": meeting["date_id"],
        "focus_scene": meeting["focus_scene"],
        "ranking": ranking_meta(),
        "scenes": meeting["scenes"],
    }


def wrap_leaderboard(payload: dict[str, Any], *, scene: int, window: float) -> dict[str, Any]:
    """Attach stable v1 envelope to an existing leaderboard_payload dict."""
    life = payload.get("lifecycle")
    race_state = payload.get("race_state")
    sealed = race_state == "sealed" or life == "SEALED"
    out = {
        "api_version": API_VERSION,
        "scene_num": payload.get("scene_num", scene),
        "window_sec": window,
        "lifecycle": life,
        "race_state": race_state,
        "sealed": sealed,
        "sealed_zh": SEALED_ZH if sealed else None,
        "message": payload.get("message"),
        "meeting_active": payload.get("meeting_active"),
        "running_status": payload.get("running_status"),
        "minutes_to_post": payload.get("minutes_to_post"),
        "suggested_refresh_sec": payload.get("suggested_refresh_sec"),
        "allow_live_refresh": payload.get("allow_live_refresh"),
        "poller_running": payload.get("poller_running"),
        "snapshot_count": payload.get("snapshot_count"),
        "window": payload.get("window"),
        "pool": payload.get("pool"),
        "delta_pool": payload.get("delta_pool"),
        "delta_pool_win": payload.get("delta_pool_win"),
        "delta_pool_pla": payload.get("delta_pool_pla"),
        "ranking": ranking_meta(),
        "leaderboard": payload.get("leaderboard") or [],
        "flags": payload.get("flags") or [],
        "disclaimer": payload.get("disclaimer") or ranking_meta()["disclaimer"],
        "scene_status": payload.get("scene_status"),
    }
    if payload.get("error"):
        out["error"] = payload["error"]
    return out


def wrap_curves(payload: dict[str, Any]) -> dict[str, Any]:
    series = payload.get("series")
    sealed = bool(series and series.get("sealed"))
    return {
        "api_version": API_VERSION,
        "scene_num": payload.get("scene_num"),
        "sealed": sealed,
        "sealed_zh": SEALED_ZH if sealed else None,
        "message": payload.get("message"),
        "error": payload.get("error"),
        "ranking": ranking_meta(),
        "series": series,
    }


def wrap_checkpoints(
    payload: dict[str, Any], *, label: str | None = None
) -> dict[str, Any]:
    board = payload.get("board")
    if board and label:
        frames = [f for f in (board.get("frames") or []) if f.get("label") == label]
        board = {**board, "frames": frames}
    sealed_frame = None
    if board:
        for fr in board.get("frames") or []:
            if fr.get("label") == "SEALED":
                sealed_frame = fr
                break
    return {
        "api_version": API_VERSION,
        "scene_num": payload.get("scene_num"),
        "label": label,
        "message": payload.get("message"),
        "ranking": ranking_meta(),
        "rank_basis": (board or {}).get("rank_basis")
        or "interval_delta_win_plus_delta_pla",
        "latest_label": (board or {}).get("latest_label"),
        "rank_curve": (board or {}).get("rank_curve"),
        "board": board,
        "sealed_frame": sealed_frame,
    }


def wrap_replay(payload: dict[str, Any]) -> dict[str, Any]:
    sealed = bool(payload.get("sealed"))
    out = {
        "api_version": API_VERSION,
        "scene_num": payload.get("scene_num"),
        "sealed": sealed,
        "sealed_zh": SEALED_ZH if sealed else None,
        "ranking": ranking_meta(),
        **{k: v for k, v in payload.items() if k not in {"scene_num", "sealed"}},
    }
    return out


def wrap_history(payload: dict[str, Any]) -> dict[str, Any]:
    return {"api_version": API_VERSION, "ranking": ranking_meta(), **payload}


def wrap_ops(payload: dict[str, Any]) -> dict[str, Any]:
    return {"api_version": API_VERSION, **payload}


def wrap_rank_points(payload: dict[str, Any]) -> dict[str, Any]:
    sealed = (
        payload.get("frozen") is True
        or payload.get("race_state") == "sealed"
        or payload.get("lifecycle") == "SEALED"
    )
    return {
        "api_version": API_VERSION,
        "ranking": ranking_meta(),
        **payload,
        "sealed": sealed,
        "sealed_zh": payload.get("sealed_zh") or (SEALED_ZH if sealed else None),
    }


def wrap_index_boards(payload: dict[str, Any]) -> dict[str, Any]:
    sealed = (
        payload.get("frozen") is True
        or payload.get("race_state") == "sealed"
        or payload.get("lifecycle") == "SEALED"
    )
    return {
        "api_version": API_VERSION,
        "ranking": ranking_meta(),
        **payload,
        "sealed": sealed,
        "sealed_zh": payload.get("sealed_zh") or (SEALED_ZH if sealed else None),
    }


def wrap_money_list(payload: dict[str, Any]) -> dict[str, Any]:
    sealed = payload.get("sealed") is True or payload.get("race_state") == "sealed"
    return {
        "api_version": API_VERSION,
        "ranking": ranking_meta(),
        **payload,
        "sealed": sealed,
        "sealed_zh": payload.get("sealed_zh") or (SEALED_ZH if sealed else None),
    }


def wrap_fund(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "api_version": API_VERSION,
        **payload,
    }


def wrap_candles(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "api_version": API_VERSION,
        **payload,
    }


def wrap_consensus(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "api_version": API_VERSION,
        "ranking": ranking_meta(),
        **payload,
    }


def wrap_anomalies(payload: dict[str, Any]) -> dict[str, Any]:
    sealed = payload.get("race_state") == "sealed" or payload.get("lifecycle") == "SEALED"
    return {
        "api_version": API_VERSION,
        "ranking": ranking_meta(),
        **payload,
        "sealed": sealed,
        "sealed_zh": SEALED_ZH if sealed else None,
    }


def parse_query(raw_query: str) -> dict[str, list[str]]:
    return parse_qs(raw_query, keep_blank_values=False)
