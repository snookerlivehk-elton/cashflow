"""CLI: poll | rank | replay — late-money inflow ranking."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .attribution import attribute_pla_delta, attribute_win_delta
from .client import J18Client
from .checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from .checkpoints import frame_by_label
from .curve_store import CurveSeriesStore, ensure_curve_for_scene, prune_raw_snapshots
from .curves import DEFAULT_LATE_WINDOW_SEC
from .leaderboard import (
    build_leaderboard_from_delta,
    build_rolling_leaderboard,
    deltas_from_snapshots,
    format_leaderboard_text,
    looks_sealed,
)
from .poller import Poller, PollerConfig
from .ranking import field_horses_from_snapshots
from .retention import DEFAULT_RETENTION_RACE_DAYS, apply_retention
from .store import JsonlSnapshotStore


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def cmd_poll(args: argparse.Namespace) -> int:
    scenes = [int(x) for x in args.scenes.split(",") if x.strip()]
    store = JsonlSnapshotStore(args.store)
    client = J18Client(base_url=args.base_url)
    config = PollerConfig(
        scenes=scenes,
        store_path=str(args.store),
        max_polls=args.max_polls,
        global_min_interval=args.min_interval,
        dry_run=args.dry_run,
    )
    poller = Poller(client, store, config)
    logging.getLogger(__name__).info(
        "polling scenes=%s store=%s max_polls=%s",
        scenes,
        args.store,
        args.max_polls,
    )
    poller.run_forever()
    return 0


def cmd_rank(args: argparse.Namespace) -> int:
    store = JsonlSnapshotStore(args.store)
    snaps = store.load_scene(args.scene, date_id=args.date_id)
    if len(snaps) < 2:
        print(
            f"need ≥2 snapshots for scene {args.scene} in {args.store} "
            f"(found {len(snaps)})",
            file=sys.stderr,
        )
        return 1

    if args.window and args.window > 0:
        board = build_rolling_leaderboard(
            snaps,
            window_seconds=float(args.window),
            min_abs_delta_i=args.min_delta_i,
            min_delta_p=args.min_delta_p,
            top_n=args.top,
        )
    else:
        # Adjacent: last two attributable frames (WIN + PLA)
        skip = not args.include_sealed
        win_deltas = deltas_from_snapshots(snaps, skip_sealed=skip, pool="WIN")
        pla_deltas = deltas_from_snapshots(snaps, skip_sealed=skip, pool="PLA")
        if not win_deltas:
            d = attribute_win_delta(snaps[-2], snaps[-1])
            win_deltas = [d] if d else []
        if not pla_deltas:
            d_pla = attribute_pla_delta(snaps[-2], snaps[-1])
            pla_deltas = [d_pla] if d_pla else []
        if not win_deltas:
            print("no attributable deltas", file=sys.stderr)
            return 1
        board = build_leaderboard_from_delta(
            win_deltas[-1],
            pla_delta=pla_deltas[-1] if pla_deltas else None,
            min_abs_delta_i=args.min_delta_i,
            min_delta_p=args.min_delta_p,
            top_n=args.top,
            field_horses=field_horses_from_snapshots(snaps),
        )

    if board is None:
        print("empty leaderboard", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(board.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_leaderboard_text(board))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .web import AppState, serve

    scenes = [int(x) for x in args.scenes.split(",") if x.strip()]
    state = AppState(
        store_path=args.store,
        scenes=scenes,
        default_scene=args.scene if args.scene is not None else scenes[0],
        window=args.window,
        base_url=args.base_url,
        enable_poller=args.poller,
        min_interval=args.min_interval,
        min_delta_i=args.min_delta_i,
        min_delta_p=args.min_delta_p,
        default_refresh_mode=args.refresh_mode,
    )
    serve(host=args.host, port=args.port, state=state)
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    """Replay a JSONL of OddsSnapshot (or build from fixture helper path)."""
    path = Path(args.input)
    if not path.exists():
        print(f"missing {path}", file=sys.stderr)
        return 1
    store = JsonlSnapshotStore(path)
    snaps = store.load_scene(args.scene) if args.scene else list(store.iter_all())
    if args.scene is None and snaps:
        # group by scene — rank each
        scenes = sorted({s.scene_num for s in snaps})
    else:
        scenes = [args.scene] if args.scene is not None else []

    rc = 0
    for scene in scenes:
        scene_snaps = [s for s in snaps if s.scene_num == scene]
        scene_snaps.sort(key=lambda s: s.fetched_at)
        if len(scene_snaps) < 2:
            continue
        board = build_rolling_leaderboard(
            scene_snaps,
            window_seconds=float(args.window),
            min_abs_delta_i=args.min_delta_i,
            min_delta_p=args.min_delta_p,
            top_n=args.top,
        )
        if board is None:
            continue
        if args.json:
            print(json.dumps(board.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(format_leaderboard_text(board))
            print()
    return rc


def cmd_curves(args: argparse.Namespace) -> int:
    """Build / show late-window cumulative inflow curves from store."""
    store = JsonlSnapshotStore(args.store)
    curve_dir = args.curve_dir or str(Path(args.store).resolve().parent / "curves")
    cp_dir = str(Path(args.store).resolve().parent / "checkpoints")
    curves = CurveSeriesStore(curve_dir)
    # Save checkpoint boards before optional raw prune
    ensure_checkpoints_for_scene(
        store,
        CheckpointBoardStore(cp_dir),
        args.scene,
        date_id=args.date_id,
        late_window_sec=args.late_window,
    )
    series = ensure_curve_for_scene(
        store,
        curves,
        args.scene,
        date_id=args.date_id,
        late_window_sec=args.late_window,
        prune_raw_when_sealed=args.prune_raw,
    )
    if series is None:
        print("no curve series", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(series.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(
            f"scene={series.scene_num} points={len(series.points)} "
            f"horses={','.join(series.horses)} sealed={series.sealed} "
            f"window={series.window_start} → {series.window_end}"
        )
        if series.points:
            last = series.points[-1]
            for h in series.horses:
                print(f"  {h}: cum ΔI = {last.cum.get(h, 0):,.0f}")
    return 0


def cmd_checkpoints(args: argparse.Namespace) -> int:
    """Build / show T-N + SEALED checkpoint ranking boards."""
    store = JsonlSnapshotStore(args.store)
    cp_dir = args.checkpoint_dir or str(
        Path(args.store).resolve().parent / "checkpoints"
    )
    cps = CheckpointBoardStore(cp_dir)
    board = ensure_checkpoints_for_scene(
        store,
        cps,
        args.scene,
        date_id=args.date_id,
        late_window_sec=args.late_window,
    )
    if board is None:
        print("no checkpoint board", file=sys.stderr)
        return 1
    if args.json:
        if args.label:
            frame = frame_by_label(board, args.label)
            if frame is None:
                print(f"label not found: {args.label}", file=sys.stderr)
                return 1
            print(json.dumps(frame.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(json.dumps(board.to_dict(), ensure_ascii=False, indent=2))
        return 0
    print(
        f"scene={board.scene_num} post={board.post_time} anchor={board.anchor} "
        f"sealed={board.sealed} frames={len(board.frames)}"
    )
    for f in board.frames:
        top = f.leaderboard[0].horse if f.leaderboard else "—"
        print(
            f"  {f.label:>7}  t={f.t}  method={f.sample_method}  "
            f"offset={f.offset_sec:+.0f}s  interval_top={top}  "
            f"interval_ΔP={f.delta_pool:,.0f}"
        )
    return 0


def cmd_retain(args: argparse.Namespace) -> int:
    """Keep newest N race days of snapshots + curves/checkpoints; prune older."""
    store = JsonlSnapshotStore(args.store)
    curve_dir = args.curve_dir or str(Path(args.store).resolve().parent / "curves")
    cp_dir = args.checkpoint_dir or str(
        Path(args.store).resolve().parent / "checkpoints"
    )
    report = apply_retention(
        store,
        curve_dir=curve_dir,
        checkpoint_dir=cp_dir,
        keep_race_days=args.keep_days,
    )
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(
            f"keep_days={report.keep_race_days} "
            f"kept={report.kept_date_ids} dropped={report.dropped_date_ids} "
            f"snapshots_removed={report.snapshots_removed} "
            f"curves_removed={report.curve_files_removed} "
            f"checkpoints_removed={report.checkpoint_files_removed}"
        )
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    """Persist curve + checkpoints then drop raw JSONL rows for sealed scenes."""
    store = JsonlSnapshotStore(args.store)
    curve_dir = args.curve_dir or str(Path(args.store).resolve().parent / "curves")
    cp_dir = args.checkpoint_dir or str(
        Path(args.store).resolve().parent / "checkpoints"
    )
    curves = CurveSeriesStore(curve_dir)
    cps = CheckpointBoardStore(cp_dir)
    scenes = [int(x) for x in args.scenes.split(",") if x.strip()]
    removed_total = 0
    for scene in scenes:
        snaps = store.load_scene(scene, date_id=args.date_id)
        if not snaps:
            continue
        sealed = looks_sealed(snaps) or snaps[-1].lifecycle in {"SEALED", "CLOSED"}
        if not sealed and not args.force:
            print(f"scene {scene}: skip (not sealed; use --force)", file=sys.stderr)
            continue
        ensure_curve_for_scene(
            store,
            curves,
            scene,
            date_id=args.date_id,
            late_window_sec=args.late_window,
            prune_raw_when_sealed=False,
        )
        ensure_checkpoints_for_scene(
            store,
            cps,
            scene,
            date_id=args.date_id,
            late_window_sec=args.late_window,
        )
        removed = prune_raw_snapshots(
            store, drop_scenes=[scene], date_id=args.date_id
        )
        removed_total += removed
        print(
            f"scene {scene}: pruned {removed} raw rows; "
            f"curve→{curve_dir} checkpoints→{cp_dir}"
        )
    print(f"total removed={removed_total}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cashflow",
        description="臨場大額資金流入排行 (ΔWIN+ΔPLA)",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    poll = sub.add_parser("poll", help="Lifecycle-aware live poller → JSONL store")
    poll.add_argument("--store", default="data/snapshots.jsonl")
    poll.add_argument("--scenes", default="1,2,3,4,5,6,7,8,9,10,11")
    poll.add_argument("--base-url", default="https://api.j18.hk")
    poll.add_argument("--max-polls", type=int, default=None)
    poll.add_argument("--min-interval", type=float, default=2.0)
    poll.add_argument("--dry-run", action="store_true")
    poll.set_defaults(func=cmd_poll)

    rank = sub.add_parser("rank", help="Late-money inflow leaderboard from store")
    rank.add_argument("--store", default="data/snapshots.jsonl")
    rank.add_argument("--scene", type=int, required=True)
    rank.add_argument("--date-id", type=int, default=None)
    rank.add_argument("--window", type=float, default=60.0, help="rolling seconds; 0=last adjacent")
    rank.add_argument("--min-delta-i", type=float, default=500.0)
    rank.add_argument("--min-delta-p", type=float, default=1000.0)
    rank.add_argument(
        "--top",
        type=int,
        default=0,
        help="max rows; 0 = every horse with usable odds (default)",
    )
    rank.add_argument("--include-sealed", action="store_true")
    rank.add_argument("--json", action="store_true")
    rank.set_defaults(func=cmd_rank)

    replay = sub.add_parser("replay", help="Rank from a snapshots JSONL file")
    replay.add_argument("input", help="path to snapshots.jsonl")
    replay.add_argument("--scene", type=int, default=None)
    replay.add_argument("--window", type=float, default=60.0)
    replay.add_argument("--min-delta-i", type=float, default=500.0)
    replay.add_argument("--min-delta-p", type=float, default=1000.0)
    replay.add_argument(
        "--top",
        type=int,
        default=0,
        help="max rows; 0 = every horse with usable odds (default)",
    )
    replay.add_argument("--json", action="store_true")
    replay.set_defaults(func=cmd_replay)

    serve_p = sub.add_parser("serve", help="Single-page web UI (binds PORT)")
    serve_p.add_argument("--host", default="0.0.0.0")
    serve_p.add_argument("--port", type=int, default=None, help="default: $PORT or 8080")
    serve_p.add_argument("--store", default="data/snapshots.jsonl")
    serve_p.add_argument("--scenes", default="1,2,3,4,5,6,7,8,9,10,11")
    serve_p.add_argument("--scene", type=int, default=None, help="default scene in UI")
    serve_p.add_argument("--window", type=float, default=60.0)
    serve_p.add_argument("--base-url", default="https://api.j18.hk")
    serve_p.add_argument("--poller", action="store_true", help="background lifecycle poller")
    serve_p.add_argument("--min-interval", type=float, default=2.0)
    serve_p.add_argument("--min-delta-i", type=float, default=100.0)
    serve_p.add_argument("--min-delta-p", type=float, default=100.0)
    serve_p.add_argument(
        "--refresh-mode",
        default="auto",
        help="UI auto-refresh: auto|5|8|10|20|30|off (also REFRESH_MODE / ?refresh=)",
    )
    serve_p.set_defaults(func=cmd_serve)

    curves_p = sub.add_parser(
        "curves", help="Build/show late-window cumulative inflow curves"
    )
    curves_p.add_argument("--store", default="data/snapshots.jsonl")
    curves_p.add_argument("--curve-dir", default=None)
    curves_p.add_argument("--scene", type=int, required=True)
    curves_p.add_argument("--date-id", type=int, default=None)
    curves_p.add_argument(
        "--late-window",
        type=float,
        default=DEFAULT_LATE_WINDOW_SEC,
        help="seconds before last frame to keep (default 45m)",
    )
    curves_p.add_argument(
        "--prune-raw",
        action="store_true",
        help="after building sealed curve, drop that scene's raw JSONL rows",
    )
    curves_p.add_argument("--json", action="store_true")
    curves_p.set_defaults(func=cmd_curves)

    cp_p = sub.add_parser(
        "checkpoints",
        help="Build/show T-30…T-1 + SEALED checkpoint ranking boards",
    )
    cp_p.add_argument("--store", default="data/snapshots.jsonl")
    cp_p.add_argument("--checkpoint-dir", default=None)
    cp_p.add_argument("--scene", type=int, required=True)
    cp_p.add_argument("--date-id", type=int, default=None)
    cp_p.add_argument(
        "--late-window",
        type=float,
        default=DEFAULT_LATE_WINDOW_SEC,
        help="seconds before post to include (default 45m)",
    )
    cp_p.add_argument(
        "--label",
        default=None,
        help="print one frame only (e.g. T-5, SEALED); with --json",
    )
    cp_p.add_argument("--json", action="store_true")
    cp_p.set_defaults(func=cmd_checkpoints)

    prune_p = sub.add_parser(
        "prune-raw",
        help="Save curve + checkpoints then discard raw JSONL for sealed scenes",
    )
    prune_p.add_argument("--store", default="data/snapshots.jsonl")
    prune_p.add_argument("--curve-dir", default=None)
    prune_p.add_argument("--checkpoint-dir", default=None)
    prune_p.add_argument("--scenes", required=True, help="comma-separated scene nums")
    prune_p.add_argument("--date-id", type=int, default=None)
    prune_p.add_argument("--late-window", type=float, default=DEFAULT_LATE_WINDOW_SEC)
    prune_p.add_argument(
        "--force", action="store_true", help="prune even if not detected sealed"
    )
    prune_p.set_defaults(func=cmd_prune)

    retain_p = sub.add_parser(
        "retain",
        help="Keep newest N race days of snapshots/curves/checkpoints; prune older",
    )
    retain_p.add_argument("--store", default="data/snapshots.jsonl")
    retain_p.add_argument("--curve-dir", default=None)
    retain_p.add_argument("--checkpoint-dir", default=None)
    retain_p.add_argument(
        "--keep-days",
        type=int,
        default=DEFAULT_RETENTION_RACE_DAYS,
        help=f"newest race days to keep (default {DEFAULT_RETENTION_RACE_DAYS})",
    )
    retain_p.add_argument("--json", action="store_true")
    retain_p.set_defaults(func=cmd_retain)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
