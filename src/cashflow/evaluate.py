"""Read-only comparison of official and candidate indices."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .candidates import CANDIDATE_DEFS, candidate_ranks, has_candidates
from .checkpoint_stats import CHECKPOINT_LABELS, fill_candidates, label_zh
from .checkpoints import SEALED_LABEL, CheckpointBoard, frame_by_label
from .hit_rate import BASELINE_ID, BASELINE_ZH, add_hits, empty_hits, finalize_hits, incomplete_odds, odds_baseline_ranks
from .hypothetical_returns import (
    CHECKPOINT_BOARD_DEFS,
    checkpoint_board_ranks,
    frame_win_odds,
    index_payouts,
    race_result_ready,
    settle_pool_bet,
)
from .scoring_version import SCORING_VERSION

METRICS = (("WIN", "獨贏頭2"), ("PLACE", "頭2逐匹入位"))


def _read(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _boards(cp_dir: Path) -> dict[int, list[Path]]:
    out: dict[int, list[Path]] = {}
    for path in cp_dir.glob("*_scene*.json"):
        did, _, scene = path.stem.partition("_scene")
        if did.isdigit() and scene.isdigit():
            out.setdefault(int(did), []).append(path)
    return {d: sorted(v, key=lambda p: int(p.stem.partition("_scene")[2])) for d, v in sorted(out.items())}


def _day_snapshots(store: Path, date_id: int, official: Mapping[str, Any]) -> dict[int, list]:
    from .rebuild import _load_day
    from .seal import is_legacy_tail, mark_recording_ended, resolve_seal

    scenes, _ = _load_day(store, date_id)
    for scene, snaps in scenes.items():
        if is_legacy_tail(snaps[-1]) and not resolve_seal(snaps).sealed and (official.get(str(scene)) or {}).get("finish"):
            scenes[scene] = mark_recording_ended(snaps)
    return scenes


class _Acc:
    def __init__(self) -> None:
        self.hits = {pool: empty_hits() for pool, _ in METRICS}
        self.races = 0
        self.cost = 0.0
        self.payout = 0.0
        self.overlap = 0
        self.overlap_n = 0

    def add(self, ranked: list[str], market: list[str], race: Mapping[str, Any]) -> None:
        if not ranked:
            return
        self.races += 1
        for pool, _ in METRICS:
            add_hits(self.hits[pool], ranked, market, pool, race)
        for pool in ("WIN", "PLACE", "QUINELLA", "QUINELLA PLACE"):
            bet = settle_pool_bet(ranked, pool, index_payouts((race.get("payouts") or {}).get(pool)),
                                  race.get("withdrawn") or [])
            if bet:
                self.cost += bet["cost"]
                self.payout += bet["payout"]
        top = ranked[:3]
        self.overlap += len(set(top) & set(market[:3]))
        self.overlap_n += len(top)

    def out(self) -> dict[str, Any]:
        return {
            "n": self.races,
            **{pool: finalize_hits(acc) for pool, acc in self.hits.items()},
            "return_rate": (self.payout - self.cost) / self.cost if self.cost else None,
            "market_overlap": self.overlap / self.overlap_n if self.overlap_n else None,
        }


def evaluate(
    store_path: str | Path,
    *,
    checkpoint_dir: str | Path | None = None,
    results_dir: str | Path | None = None,
    date_ids: list[int] | None = None,
    labels: list[str] | None = None,
    exclude_incomplete: bool = True,
) -> dict[str, Any]:
    store = Path(store_path).resolve()
    cp_dir = Path(checkpoint_dir) if checkpoint_dir else store.parent / "checkpoints"
    res_dir = Path(results_dir) if results_dir else store.parent / "results"
    labels = labels or list(CHECKPOINT_LABELS)
    defs = [(b["id"], b["label_zh"], "official") for b in CHECKPOINT_BOARD_DEFS]
    defs += [(c["id"], c["label_zh"], "candidate") for c in CANDIDATE_DEFS]
    defs.append((BASELINE_ID, BASELINE_ZH, "market"))
    ids = [d[0] for d in defs]
    total = {i: _Acc() for i in ids}
    by_label = {lab: {i: _Acc() for i in ids} for lab in labels}
    by_day: dict[int, dict[str, _Acc]] = {}
    days: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for did, paths in _boards(cp_dir).items():
        if date_ids and did not in date_ids:
            continue
        meeting = _read(res_dir / f"{did}.json") or {}
        official = meeting.get("races") or {}
        day_acc = {i: _Acc() for i in ids}
        snaps: dict[int, list] | None = None
        used = 0
        for path in paths:
            raw = _read(path)
            if raw is None:
                continue
            board = CheckpointBoard.from_dict(raw)
            scene = int(board.scene_num)
            race = official.get(str(scene)) or {}
            reason = None
            if not (board.sealed and board.stat_boards_locked):
                reason = "未封盤"
            elif board.scoring_version != SCORING_VERSION:
                reason = "舊版計分"
            elif not race_result_ready(race):
                reason = "未結算"
            else:
                check = incomplete_odds(frame_win_odds(frame_by_label(board, SEALED_LABEL)), race)
                if exclude_incomplete and check and check["incomplete"]:
                    reason = "資料不完整"
            if reason:
                skipped.append({"date_id": did, "scene_num": scene, "reason_zh": reason})
                continue
            if not has_candidates(board):
                if snaps is None:
                    snaps = _day_snapshots(store, did, official)
                if snaps.get(scene):
                    fill_candidates(board, snaps[scene])
            used += 1
            for lab in labels:
                frame = frame_by_label(board, lab)
                if frame is None:
                    continue
                market = odds_baseline_ranks(frame_win_odds(frame))
                ranks = checkpoint_board_ranks(frame.stat_boards, interval_leaderboard=frame.leaderboard)
                for c in CANDIDATE_DEFS:
                    ranks[c["id"]] = candidate_ranks(frame.stat_boards, c["id"])
                ranks[BASELINE_ID] = market
                for i in ids:
                    ranked = list(ranks.get(i) or [])
                    for acc in (total[i], by_label[lab][i], day_acc[i]):
                        acc.add(ranked, market, race)
        if used:
            by_day[did] = day_acc
            days.append({"date_id": did, "race_date": meeting.get("race_date"), "races": used})

    return {
        "scoring_version": SCORING_VERSION,
        "labels": labels,
        "days": days,
        "races": sum(d["races"] for d in days),
        "skipped": skipped,
        "boards": [
            {"id": i, "label_zh": zh, "kind": kind, **total[i].out(),
             "by_checkpoint": {lab: by_label[lab][i].out() for lab in labels},
             "by_day": {str(d): acc[i].out() for d, acc in by_day.items()}}
            for i, zh, kind in defs
        ],
    }


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


def _diff(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:+.1f}"


def format_evaluation(report: Mapping[str, Any]) -> str:
    kind_zh = {"official": "正式", "candidate": "候選", "market": "對照"}
    lines = [f"評估樣本：{len(report['days'])} 個賽日、{report['races']} 場，計分版本 {report['scoring_version']}。"]
    if report["skipped"]:
        lines.append("略過：" + "、".join(f"{s['date_id']} 第 {s['scene_num']} 場（{s['reason_zh']}）" for s in report["skipped"]))
    lines += ["", "| 類型 | 指數 | 樣本 | 獨贏頭2 | 較對照 | 頭2逐匹入位 | 較對照 | 與對照頭3重疊 | 四池回報 |",
              "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for b in report["boards"]:
        w, p = b["WIN"], b["PLACE"]
        lines.append(
            f"| {kind_zh[b['kind']]} | {b['label_zh']} | {b['n']} | {_pct(w['hit_rate'])} | {_diff(w['vs_baseline'])} "
            f"| {_pct(p['hit_rate'])} | {_diff(p['vs_baseline'])} | {_pct(b['market_overlap'])} | {_pct(b['return_rate'])} |"
        )
    for title, keys, field, name in (
        ("各檢查點頭2逐匹入位", report["labels"], "by_checkpoint", label_zh),
        ("各賽日頭2逐匹入位", [str(d["date_id"]) for d in report["days"]], "by_day", str),
    ):
        lines += ["", f"{title}：", "", "| 指數 | " + " | ".join(name(k) for k in keys) + " |",
                  "| --- |" + " ---: |" * len(keys)]
        for b in report["boards"]:
            cells = " | ".join(_pct(b[field][k]["PLACE"]["hit_rate"]) for k in keys)
            lines.append(f"| {b['label_zh']} | {cells} |")
    return "\n".join(lines)
