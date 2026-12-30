"""Recompute one race day's checkpoints and 模擬投注 with the current scoring."""

from __future__ import annotations

import gzip
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .checkpoint_stats import CHECKPOINT_LABELS, attach_stat_boards
from .combo_inflow import ComboMoneyIndex
from .checkpoint_store import CheckpointBoardStore
from .checkpoints import (
    CHECKPOINT_OFFSETS_MIN,
    SEALED_LABEL,
    CheckpointBoard,
    build_checkpoint_board,
    frame_by_label,
)
from .curves import DEFAULT_LATE_WINDOW_SEC
from .hypothetical_returns import (
    BOARD_DEFS,
    build_checkpoint_settled_race_record,
    build_settled_race_record,
    checkpoint_board_ranks,
    checkpoint_return_zh,
    frame_win_odds,
    race_is_stored_settled,
    race_result_ready,
)
from .models import OddsSnapshot
from .parse import HKT
from .result_store import ResultStore
from .return_store import ReturnStore
from .scoring_version import SCORING_VERSION, record_scoring_version
from .seal import is_legacy_tail, mark_recording_ended, resolve_seal
from .store import JsonlSnapshotStore


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def _load_day(store_path: Path, date_id: int) -> tuple[dict[int, list[OddsSnapshot]], str]:
    def collect(lines) -> dict[int, list[OddsSnapshot]]:
        scenes: dict[int, list[OddsSnapshot]] = {}
        for line in lines:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if row.get("date_id") is None or int(row["date_id"]) != date_id:
                continue
            snap = OddsSnapshot.from_dict(row)
            scenes.setdefault(snap.scene_num, []).append(snap)
        combos = ComboMoneyIndex(store_path)
        for scene, snaps in scenes.items():
            snaps.sort(key=lambda s: s.fetched_at)
            scenes[scene] = combos.attach(snaps)
        return scenes

    if store_path.is_file():
        with store_path.open(encoding="utf-8") as fh:
            scenes = collect(fh)
        if scenes:
            return scenes, "snapshots"
    archive = store_path.parent / "archive" / "snapshots" / f"{date_id}.jsonl.gz"
    if archive.is_file():
        with gzip.open(archive, "rt", encoding="utf-8") as fh:
            scenes = collect(fh)
        if scenes:
            return scenes, "archive"
    return {}, "none"


def _top(rows: list[str], n: int = 3) -> list[str]:
    return list(rows[:n])


def _rank_diff(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> dict[str, Any]:
    old_ranks = (old or {}).get("ranks") or {}
    new_ranks = new.get("ranks") or {}
    out: dict[str, Any] = {}
    for board in BOARD_DEFS:
        key = board["id"]
        before, after = _top(list(old_ranks.get(key) or [])), _top(list(new_ranks.get(key) or []))
        if before != after:
            out[key] = {"old": before, "new": after}
    return out


def _keep_stamp(old: Mapping[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """Reuse the stored settle time when nothing else changed."""
    if not old or "settled_at" not in old:
        return new
    probe = dict(new, settled_at=old["settled_at"])
    return probe if probe == dict(old) else new


def _checkpoint_ranks(board: CheckpointBoard | None, label: str) -> dict[str, list[str]]:
    frame = None if board is None else frame_by_label(board, label)
    if frame is None:
        return {}
    return checkpoint_board_ranks(frame.stat_boards, interval_leaderboard=frame.leaderboard)


def _meeting_meta(old: Mapping[str, Any], meeting: Mapping[str, Any], date_id: int) -> dict[str, Any]:
    out = dict(old)
    out["date_id"] = date_id
    for key in ("race_date", "venue_zh", "source_url", "fetched_at"):
        out[key] = meeting.get(key) or old.get(key)
    out["fetch_error"] = meeting.get("fetch_error")
    return out


def _finish_meeting(payload: dict[str, Any], races: dict[str, Any], old: Mapping[str, Any]) -> dict[str, Any]:
    settled = sum(1 for r in races.values() if race_is_stored_settled(r))
    payload["races"] = races
    payload["status"] = "ok" if settled else "unsettled"
    payload["settled_races"] = settled
    if old and {k: v for k, v in payload.items() if k != "updated_at"} == {
        k: v for k, v in old.items() if k != "updated_at"
    }:
        return dict(old)
    payload["updated_at"] = datetime.now(tz=HKT).isoformat(timespec="seconds")
    return payload


def _unsettled(date_id: int, scene: int, reason: str, label: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"date_id": date_id, "scene_num": scene}
    if label is not None:
        row["checkpoint"] = label
    row.update({"status": "unsettled", "status_zh": "未結算", "reason_zh": reason})
    return row


def backup_dirs(root: Path, date_id: int, dirs: Mapping[str, Path]) -> Path:
    stamp = datetime.now(tz=HKT).strftime("%Y%m%d-%H%M%S-%f")
    target = root / "backups" / f"rebuild-{date_id}-{stamp}"
    target.mkdir(parents=True, exist_ok=False)
    for name, src in dirs.items():
        if src.is_dir():
            shutil.copytree(src, target / name)
    return target


def rebuild_day(
    store_path: str | Path,
    date_id: int,
    *,
    apply: bool = False,
    checkpoint_dir: str | Path | None = None,
    results_dir: str | Path | None = None,
    returns_dir: str | Path | None = None,
) -> dict[str, Any]:
    store_path = Path(store_path).resolve()
    root = store_path.parent
    cp_dir = Path(checkpoint_dir) if checkpoint_dir else root / "checkpoints"
    res_dir = Path(results_dir) if results_dir else root / "results"
    ret_dir = Path(returns_dir) if returns_dir else root / "returns"
    date_id = int(date_id)

    scenes, source = _load_day(store_path, date_id)
    report: dict[str, Any] = {
        "date_id": date_id,
        "scoring_version": SCORING_VERSION,
        "source": source,
        "applied": False,
        "backup": None,
        "scenes": [],
    }
    if not scenes:
        report["message"] = "沒有原始快照或壓縮檔，保留舊版計分"
        return report

    meeting = _read_json(res_dir / f"{date_id}.json") or {}
    official = meeting.get("races") or {}
    old_returns = _read_json(ret_dir / f"{date_id}.json") or {}
    old_cp_returns = _read_json(ret_dir / "checkpoints" / f"{date_id}.json") or {}
    store = JsonlSnapshotStore(store_path) if source == "snapshots" else None
    for scene, snaps in scenes.items():
        if not is_legacy_tail(snaps[-1]) or resolve_seal(snaps).sealed:
            continue
        race = official.get(str(scene)) or {}
        if race.get("finish"):
            scenes[scene] = mark_recording_ended(snaps)
        elif store is not None:
            scenes[scene] = store.with_ended_recordings(snaps)

    returns_races = dict(old_returns.get("races") or {})
    old_nodes = dict(old_cp_returns.get("checkpoints") or {})
    node_races = {
        label: dict((old_nodes.get(label) or {}).get("races") or {}) for label in CHECKPOINT_LABELS
    }

    boards: list[CheckpointBoard] = []
    for scene in sorted(scenes):
        snaps = scenes[scene]
        key = str(scene)
        old_raw = _read_json(cp_dir / f"{date_id}_scene{scene}.json")
        old_board = CheckpointBoard.from_dict(old_raw) if old_raw else None
        board = build_checkpoint_board(
            snaps,
            late_window_sec=DEFAULT_LATE_WINDOW_SEC,
            top_n=0,
            min_abs_delta_i=0.0,
            offsets_min=CHECKPOINT_OFFSETS_MIN,
        )
        if board is None:
            continue
        attach_stat_boards(board, snaps)
        boards.append(board)

        seal = resolve_seal(snaps)
        race = official.get(key)
        ready = seal.sealed and race_result_ready(race)
        reason = "未封盤" if not seal.sealed else "未結算"

        old_rec = returns_races.get(key)
        if ready:
            new_rec = _keep_stamp(
                old_rec,
                build_settled_race_record(date_id=date_id, scene_num=scene, snaps=snaps, race=race),
            )
        elif race_is_stored_settled(old_rec):
            new_rec = old_rec
        else:
            new_rec = _unsettled(date_id, scene, reason)
        returns_races[key] = new_rec

        changed_nodes = 0
        for label in CHECKPOINT_LABELS:
            frame = frame_by_label(board, label)
            prev = node_races[label].get(key)
            if ready and frame is not None and board.stat_boards_locked:
                rec = _keep_stamp(
                    prev,
                    build_checkpoint_settled_race_record(
                        date_id=date_id,
                        scene_num=scene,
                        label=label,
                        frame_t=frame.t,
                        ranks=_checkpoint_ranks(board, label),
                        race=race,
                        odds=frame_win_odds(frame),
                        seal_odds=frame_win_odds(frame_by_label(board, SEALED_LABEL)),
                    ),
                )
            elif race_is_stored_settled(prev):
                rec = prev
            else:
                rec = _unsettled(date_id, scene, reason, label)
            node_races[label][key] = rec
            if _rank_diff(
                {"ranks": _checkpoint_ranks(old_board, label)},
                {"ranks": _checkpoint_ranks(board, label)},
            ):
                changed_nodes += 1

        seal_frame = frame_by_label(board, SEALED_LABEL)
        report["scenes"].append(
            {
                "scene_num": scene,
                "sealed": seal.sealed,
                "old_version": record_scoring_version(old_raw) if old_raw else None,
                "new_version": board.scoring_version,
                "old_post_time": None if old_board is None else old_board.post_time,
                "new_post_time": board.post_time,
                "changed_checkpoints": changed_nodes,
                "returns_status": new_rec.get("status"),
                "returns_version": record_scoring_version(new_rec)
                if race_is_stored_settled(new_rec)
                else None,
                "returns_diff": _rank_diff(old_rec, new_rec) if race_is_stored_settled(new_rec) else {},
                "consensus_weights": dict(
                    ((seal_frame.stat_boards or {}).get("consensus") or {}).get("weights") or {}
                )
                if seal_frame is not None
                else {},
            }
        )

    if not apply:
        return report

    report["backup"] = str(backup_dirs(root, date_id, {"checkpoints": cp_dir, "returns": ret_dir}))
    cps = CheckpointBoardStore(cp_dir)
    for board in boards:
        cps.save(board)

    ReturnStore(ret_dir).save(
        date_id, _finish_meeting(_meeting_meta(old_returns, meeting, date_id), returns_races, old_returns)
    )
    nodes = dict(old_nodes)
    for label in CHECKPOINT_LABELS:
        prev_node = old_nodes.get(label) or {}
        node = _meeting_meta(prev_node, meeting, date_id)
        node["checkpoint"] = label
        node["checkpoint_zh"] = checkpoint_return_zh(label)
        nodes[label] = _finish_meeting(node, node_races[label], prev_node)
    cp_payload = dict(old_cp_returns)
    cp_payload.update(
        {
            "date_id": date_id,
            "race_date": meeting.get("race_date") or old_cp_returns.get("race_date"),
            "venue_zh": meeting.get("venue_zh") or old_cp_returns.get("venue_zh"),
            "checkpoints": nodes,
        }
    )
    if cp_payload != old_cp_returns:
        cp_payload["updated_at"] = datetime.now(tz=HKT).isoformat(timespec="seconds")
    ResultStore(ret_dir / "checkpoints").save(date_id, cp_payload)
    report["applied"] = True
    return report


def format_rebuild(report: Mapping[str, Any]) -> str:
    lines = [
        f"date_id={report['date_id']} scoring_version={report['scoring_version']} "
        f"source={report['source']} {'applied' if report['applied'] else 'dry-run'}"
    ]
    if report.get("message"):
        lines.append(str(report["message"]))
    for row in report.get("scenes") or []:
        old_v = "—" if row["old_version"] is None else f"v{row['old_version']}"
        lines.append(
            f"  scene {row['scene_num']:>2}: {old_v} → v{row['new_version']} "
            f"sealed={row['sealed']} post {row['old_post_time'] or '—'} → {row['new_post_time']} "
            f"changed_checkpoints={row['changed_checkpoints']} 模擬投注={row['returns_status']}"
        )
        for board_id, diff in (row.get("returns_diff") or {}).items():
            lines.append(
                f"      {board_id}: {','.join(diff['old']) or '—'} → {','.join(diff['new']) or '—'}"
            )
    if report.get("backup"):
        lines.append(f"backup: {report['backup']}")
    elif report.get("scenes"):
        lines.append("未寫入。加 --apply 先備份再重寫。")
    return "\n".join(lines)
