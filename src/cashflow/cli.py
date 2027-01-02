"""CLI: poll | rank | replay — late-money inflow ranking."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .client import J18Client
from .checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from .checkpoints import frame_by_label
from .curve_store import CurveSeriesStore, ensure_curve_for_scene, prune_raw_snapshots
from .curves import DEFAULT_LATE_WINDOW_SEC
from .leaderboard import (
    build_live_leaderboard,
    format_leaderboard_text,
    looks_sealed,
)
from .poller import Poller, PollerConfig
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

    del args.window  # Live ranking uses the rolling window for the time to post.
    board = build_live_leaderboard(
        snaps,
        min_abs_delta_i=args.min_delta_i,
        min_delta_p=args.min_delta_p,
        top_n=args.top,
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
        if args.scene is None:
            scene_snaps = store.combos.attach(scene_snaps)
        if len(scene_snaps) < 2:
            continue
        board = build_live_leaderboard(
            scene_snaps,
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


def cmd_results(args: argparse.Namespace) -> int:
    """Fetch and store HKJC public results for retained race days."""
    from .hypothetical_returns import settle_and_store_meeting
    from .result_store import ResultStore
    from .return_store import ReturnStore
    from .retention import list_date_ids

    store = JsonlSnapshotStore(args.store)
    results_dir = args.results_dir or str(Path(args.store).resolve().parent / "results")
    returns_dir = args.returns_dir or str(Path(args.store).resolve().parent / "returns")
    results = ResultStore(results_dir)
    returns = ReturnStore(returns_dir)
    date_ids = [int(args.date_id)] if args.date_id is not None else list_date_ids(store)
    rows = []
    rc = 0
    for date_id in date_ids:
        payload = settle_and_store_meeting(
            store, results, returns, date_id, fetch=True, force_fetch=args.force, runners=True
        )
        settled = sum(
            1
            for race in (payload.get("races") or {}).values()
            if race.get("status") == "settled"
        )
        rows.append(
            {
                "date_id": date_id,
                "race_date": payload.get("race_date"),
                "venue_zh": payload.get("venue_zh"),
                "status": payload.get("status"),
                "race_count": len(payload.get("races") or {}),
                "settled_races": settled,
                "source_url": payload.get("source_url"),
                "fetch_error": payload.get("fetch_error"),
                "returns_path": str(returns.path_for(date_id)),
            }
        )
        if payload.get("fetch_error") or not payload.get("races"):
            rc = 1
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            print(
                f"date_id={row['date_id']} race_date={row['race_date']} "
                f"venue={row['venue_zh'] or '—'} status={row['status']} "
                f"races={row['race_count']} settled={row['settled_races']}"
                + (f" error={row['fetch_error']}" if row.get("fetch_error") else "")
            )
    return rc


def cmd_retain(args: argparse.Namespace) -> int:
    """Keep newest N race days of snapshots + curves; archive and prune older."""
    store = JsonlSnapshotStore(args.store)
    curve_dir = args.curve_dir or str(Path(args.store).resolve().parent / "curves")
    report = apply_retention(
        store,
        curve_dir=curve_dir,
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
            f"archived={report.archived_date_ids}"
            + (f" archive_errors={report.archive_errors}" if report.archive_errors else "")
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
        sealed = looks_sealed(snaps)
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


def cmd_evaluate(args: argparse.Namespace) -> int:
    """Compare official and candidate indices without writing any data."""
    from .checkpoint_stats import normalize_checkpoint_label
    from .evaluate import evaluate, format_evaluation

    labels = None
    if args.checkpoint:
        labels = [normalize_checkpoint_label(x) for x in args.checkpoint.split(",")]
        if None in labels:
            print("invalid checkpoint", file=sys.stderr)
            return 2
    date_ids = [int(x) for x in args.date_id.split(",")] if args.date_id else None
    report = evaluate(
        args.store,
        checkpoint_dir=args.checkpoint_dir,
        results_dir=args.results_dir,
        date_ids=date_ids,
        labels=labels,
        exclude_incomplete=not args.include_incomplete,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_evaluation(report))
    return 0


def cmd_combos(args: argparse.Namespace) -> int:
    """Print stored 連贏 and 位置Q combination odds of one race."""
    from .combo_store import ComboStore, default_combo_dir

    rows = ComboStore(default_combo_dir(args.store)).load_scene(args.date_id, args.scene)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for row in rows:
        pool = row.get("pool") or {}
        print(
            f"{row['fetched_at']} QIN={pool.get('QIN')} ({len(row.get('qin') or {})}) "
            f"QPL={pool.get('QPL')} ({len(row.get('qpl') or {})})"
        )
    print(f"rows={len(rows)}")
    return 0


def cmd_rebuild(args: argparse.Namespace) -> int:
    """Recompute one race day's checkpoints and 模擬投注."""
    from .rebuild import format_rebuild, rebuild_day

    report = rebuild_day(
        args.store,
        args.date_id,
        apply=args.apply,
        checkpoint_dir=args.checkpoint_dir,
        results_dir=args.results_dir,
        returns_dir=args.returns_dir,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_rebuild(report))
    return 0 if report["scenes"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cashflow",
        description="臨場大額資金流入排行 (ΔWIN+ΔPLA，有組合賠率時加連贏和位置Q)",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    poll = sub.add_parser("poll", help="Lifecycle-aware live poller → JSONL store")
    poll.add_argument("--store", default="data/snapshots.jsonl")
    poll.add_argument("--scenes", default="1,2,3,4,5,6,7,8,9,10,11")
    poll.add_argument("--base-url", default="https://api.j18.hk")
    poll.add_argument("--max-polls", type=int, default=None)
    poll.add_argument("--min-interval", type=float, default=3.05)
    poll.add_argument("--dry-run", action="store_true")
    poll.set_defaults(func=cmd_poll)

    rank = sub.add_parser("rank", help="Late-money inflow leaderboard from store")
    rank.add_argument("--store", default="data/snapshots.jsonl")
    rank.add_argument("--scene", type=int, required=True)
    rank.add_argument("--date-id", type=int, default=None)
    rank.add_argument("--window", type=float, default=0.0, help="ignored; live rank uses the rolling window for the time to post")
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
    replay.add_argument("--window", type=float, default=0.0, help="ignored; rank uses the rolling window for the time to post")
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
    serve_p.add_argument("--window", type=float, default=0.0, help="ignored; live rank uses the rolling window for the time to post")
    serve_p.add_argument("--base-url", default="https://api.j18.hk")
    serve_p.add_argument("--poller", action="store_true", help="background lifecycle poller")
    serve_p.add_argument("--min-interval", type=float, default=3.05)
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
        help="Keep newest N race days of snapshots/curves; archive and prune older",
    )
    retain_p.add_argument("--store", default="data/snapshots.jsonl")
    retain_p.add_argument("--curve-dir", default=None)
    retain_p.add_argument(
        "--keep-days",
        type=int,
        default=DEFAULT_RETENTION_RACE_DAYS,
        help=f"newest race days to keep (default {DEFAULT_RETENTION_RACE_DAYS})",
    )
    retain_p.add_argument("--json", action="store_true")
    retain_p.set_defaults(func=cmd_retain)

    results_p = sub.add_parser(
        "results",
        help="Fetch HKJC public results/dividends for retained race days and store them",
    )
    results_p.add_argument("--store", default="data/snapshots.jsonl")
    results_p.add_argument("--results-dir", default=None)
    results_p.add_argument("--returns-dir", default=None)
    results_p.add_argument("--date-id", type=int, default=None)
    results_p.add_argument("--force", action="store_true")
    results_p.add_argument("--json", action="store_true")
    results_p.set_defaults(func=cmd_results)

    eval_p = sub.add_parser("evaluate", help="Read-only comparison of official and candidate indices")
    eval_p.add_argument("--store", default="data/snapshots.jsonl")
    eval_p.add_argument("--checkpoint-dir", default=None)
    eval_p.add_argument("--results-dir", default=None)
    eval_p.add_argument("--date-id", default=None, help="comma-separated race days")
    eval_p.add_argument("--checkpoint", default=None, help="comma-separated nodes, e.g. T-5,SEALED")
    eval_p.add_argument("--include-incomplete", action="store_true")
    eval_p.add_argument("--json", action="store_true")
    eval_p.set_defaults(func=cmd_evaluate)

    combos_p = sub.add_parser("combos", help="Show stored 連贏 and 位置Q combination odds")
    combos_p.add_argument("--store", default="data/snapshots.jsonl")
    combos_p.add_argument("--date-id", type=int, required=True)
    combos_p.add_argument("--scene", type=int, required=True)
    combos_p.add_argument("--json", action="store_true")
    combos_p.set_defaults(func=cmd_combos)

    rebuild_p = sub.add_parser(
        "rebuild",
        help="Recompute one race day's checkpoints and 模擬投注 (dry-run by default)",
    )
    rebuild_p.add_argument("--store", default="data/snapshots.jsonl")
    rebuild_p.add_argument("--date-id", type=int, required=True)
    rebuild_p.add_argument("--checkpoint-dir", default=None)
    rebuild_p.add_argument("--results-dir", default=None)
    rebuild_p.add_argument("--returns-dir", default=None)
    rebuild_p.add_argument(
        "--apply", action="store_true", help="back up checkpoints/ and returns/, then rewrite"
    )
    rebuild_p.add_argument("--json", action="store_true")
    rebuild_p.set_defaults(func=cmd_rebuild)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
