"""scoring_version and `cashflow rebuild`."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from test_checkpoint_stats import _series

from cashflow.checkpoint_store import CheckpointBoardStore
from cashflow.checkpoints import CheckpointBoard
from cashflow.cli import main
from cashflow.consensus import WEIGHTS
from cashflow.result_store import ResultStore
from cashflow.return_store import ReturnStore
from cashflow.store import JsonlSnapshotStore


def _seed(tmp_path: Path) -> Path:
    path = tmp_path / "snapshots.jsonl"
    store = JsonlSnapshotStore(path)
    store.extend(_series(sealed=True))
    cps = CheckpointBoardStore(tmp_path / "checkpoints")
    board = cps.upsert_from_snapshots(store.load_scene(5))
    raw = board.to_dict()
    raw.pop("scoring_version")
    raw["post_time"] = "2026-12-16T20:00:00+08:00"
    (tmp_path / "checkpoints" / "571_scene5.json").write_text(json.dumps(raw), encoding="utf-8")
    ResultStore(tmp_path / "results").save(571, {
        "date_id": 571, "race_date": "2026-12-16", "status": "ok",
        "races": {"5": {"scene_num": 5, "finish": [{"place": 1, "horse": "1"}],
                        "payouts": {"WIN": [{"combo": "1", "amount": 40.0}]}}},
    })
    ReturnStore(tmp_path / "returns").save(571, {"date_id": 571, "races": {}})
    return path


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_missing_version_is_version_one_and_kept_online(tmp_path):
    path = _seed(tmp_path)
    cps = CheckpointBoardStore(tmp_path / "checkpoints")
    board = cps.upsert_from_snapshots(JsonlSnapshotStore(path).load_scene(5))
    assert board.scoring_version == 1
    assert board.post_time == "2026-12-16T20:00:00+08:00"
    assert CheckpointBoard.from_dict(board.to_dict()).scoring_version == 1


def test_rebuild_dry_run_writes_nothing(tmp_path, capsys):
    path = _seed(tmp_path)
    before = _files(tmp_path)
    assert main(["rebuild", "--store", str(path), "--date-id", "571", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["applied"] is False
    row = report["scenes"][0]
    assert (row["old_version"], row["new_version"]) == (1, 2)
    assert _files(tmp_path) == before


def test_rebuild_apply_backs_up_and_is_idempotent(tmp_path, capsys):
    path = _seed(tmp_path)
    old_cp = (tmp_path / "checkpoints" / "571_scene5.json").read_bytes()
    args = ["rebuild", "--store", str(path), "--date-id", "571", "--apply", "--json"]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    backup = Path(report["backup"])
    assert (backup / "checkpoints" / "571_scene5.json").read_bytes() == old_cp
    assert (backup / "returns" / "571.json").is_file()

    board = CheckpointBoardStore(tmp_path / "checkpoints").load(5, date_id=571)
    assert board.scoring_version == 2
    for frame in board.frames:
        assert frame.stat_boards["consensus"]["weights"] == dict(WEIGHTS)
    assert ReturnStore(tmp_path / "returns").load(571)["races"]["5"]["scoring_version"] == 2
    nodes = ReturnStore(tmp_path / "returns" / "checkpoints").load(571)["checkpoints"]
    assert len(nodes) == 9
    assert all(n["races"]["5"]["scoring_version"] == 2 for n in nodes.values())

    first = {k: v for k, v in _files(tmp_path).items() if not k.startswith("backups")}
    assert main(args) == 0
    again = {k: v for k, v in _files(tmp_path).items() if not k.startswith("backups")}
    assert again == first


def test_rebuild_reads_archive_and_keeps_days_without_data(tmp_path, capsys):
    path = _seed(tmp_path)
    archive = tmp_path / "archive" / "snapshots" / "571.jsonl.gz"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(gzip.compress(path.read_bytes()))
    path.write_text("", encoding="utf-8")
    assert main(["rebuild", "--store", str(path), "--date-id", "571", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "archive"

    archive.unlink()
    before = _files(tmp_path)
    assert main(["rebuild", "--store", str(path), "--date-id", "571", "--apply"]) == 1
    assert _files(tmp_path) == before
