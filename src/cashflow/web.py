"""Minimal single-page late-money leaderboard web UI (stdlib http.server).

Binds $PORT for Railway. Prefer JSONL store; optional live refresh + background poller.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .api import (
    API_VERSION,
    check_api_key,
    meeting_payload,
    scenes_payload,
    wrap_checkpoints,
    wrap_curves,
    wrap_history,
    wrap_anomalies,
    wrap_candles,
    wrap_fund,
    wrap_leaderboard,
    wrap_ops,
    wrap_replay,
    wrap_consensus,
    wrap_index_boards,
    wrap_money_list,
    wrap_rank_points,
)
from .index_cache import cached, cached_anomaly_boards, cached_index_boards, cached_rank_points
from .pool_index import cached_pool_index
from .client import J18Client
from .checkpoint_stats import (
    CHECKPOINT_LABELS,
    build_board_timeline,
    label_zh as checkpoint_label_zh,
    interval_stat_rows,
    live_stat_boards,
    overview_pick_horses,
    previous_live_snapshots,
    PICK_BOARD_IDS,
)
from .checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from .checkpoints import SEALED_LABEL, frame_by_label
from .consensus import WEIGHTS
from .seal import effective_lifecycle, resolve_seal
from .candle_store import CandleStore, candles_payload, default_candle_dir
from .curve_store import CurveSeriesStore, ensure_curve_for_scene
from .curves import (
    DEFAULT_LATE_WINDOW_SEC,
    DEFAULT_MAX_POINTS,
    DEFAULT_TOP_HORSES,
    series_at,
)
from .leaderboard import (
    build_live_leaderboard,
    looks_sealed,
    race_state_for,
)
from .models import OddsSnapshot
from .race_date import hkt_date
from .hypothetical_returns import (
    POOLS,
    evaluate_hypothetical_returns,
    seal_win_odds,
    normalize_checkpoint_label,
)
from .consensus import board_overlap, board_ranks, consensus_from_boards
from .result_store import ResultStore, default_results_dir
from .return_store import (
    ReturnStore,
    default_checkpoint_returns_dir,
    default_returns_dir,
)
from .lifecycle import ui_refresh_seconds
from .ops import OpsEventLog, history_days_payload, ops_status_payload
from .fetch_monitor import MonitoredPoller, ReportCache, build_report
from .poller import PollerConfig
from .hit_rate import incomplete_odds, odds_baseline_ranks
from .index_rates import build_index_rates
from .combo_store import ComboStore, default_combo_dir
from .form_store import default_form_dir
from .flow_trend import trend_at
from .fund_frames import FundFrames, horse_names
from .index_frames import build_index_step
from .history_views import HistoryViews, ResponseCache, dir_stamp, file_stamp
from .fund_board import finish_place, attach_fund_display, build_fund_board, build_fund_horse, minute_snapshots
from .parse import parse_helper_title
from .money_list import build_money_list
from .finalize import (
    FINALIZE_INTERVAL_SEC,
    finalize_pending_days,
    persist_sealed_display,
)
from .history_archive import archived_history_days, history_scene_snapshots
from .retention import DEFAULT_RETENTION_RACE_DAYS, apply_retention
from .store import JsonlSnapshotStore, meeting_date_id
from .changelog import changelog_payload, render_changelog_html

log = logging.getLogger(__name__)

PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>臨場節點資金排名</title>
<style>
  :root {
    --bg: #0f1419;
    --panel: #1a222c;
    --text: #e8eef4;
    --muted: #8b9aab;
    --accent: #3d9a6a;
    --warn: #c9a227;
    --bad: #c45c5c;
    --line: #2a3542;
    --focus: #5b8def;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh;
    font-family: "Noto Sans TC", "PingFang TC", "Helvetica Neue", sans-serif;
    background:
      radial-gradient(1200px 600px at 10% -10%, #1c3a2e 0%, transparent 55%),
      radial-gradient(900px 500px at 100% 0%, #243044 0%, transparent 50%),
      var(--bg);
    color: var(--text);
  }
  main { max-width: 960px; margin: 0 auto; padding: 1.25rem 1rem 3rem; }
  .top {
    display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between;
    gap: 0.75rem 1rem; margin-bottom: 0.85rem;
  }
  h1 { font-size: 1.55rem; font-weight: 700; letter-spacing: 0.02em; margin: 0; }
  .sub { color: var(--muted); font-size: 0.9rem; margin: 0.2rem 0 0; }
  .page-nav { display: flex; gap: 0.35rem; flex-wrap: wrap; }
  .page-nav button {
    font: inherit; border-radius: 6px; border: 1px solid var(--line);
    background: var(--panel); color: var(--muted); padding: 0.4rem 0.75rem;
    cursor: pointer; font-weight: 600;
  }
  .page-nav button.active {
    background: var(--accent); color: #04140c; border-color: transparent;
  }
  .banner {
    display: none; margin: 0 0 0.85rem; padding: 0.7rem 0.9rem;
    border: 1px solid var(--line); border-radius: 6px; background: #18232e;
    font-size: 0.95rem;
  }
  .banner.show { display: block; }
  .banner.sealed { border-color: var(--warn); color: var(--warn); }
  .banner.offday { border-color: var(--focus); color: var(--text); background: #152033; }
  .banner.info { color: var(--text); }
  .data-delay { margin: 0 0 0.85rem; padding: 0.6rem 0.9rem; border: 1px solid var(--warn); border-radius: 6px; background: #2a2412; color: #f0c14a; font-size: 0.9rem; }
  .mon-wrap { overflow-x: auto; }
  .mon-table th, .mon-table td { white-space: nowrap; font-size: 0.82rem; }
  .mon-row { cursor: pointer; }
  .mon-row:hover td { background: #1f2a36; }
  .mon-table .mon-detail td { white-space: normal; text-align: left; color: var(--muted); line-height: 1.7; background: #141b23; }
  .mon-ok { color: #5fc48c; }
  .mon-bad { color: #f08a7a; }
  .mon-dim { color: var(--muted); }
  .mon-note { font-size: 0.8rem; color: var(--muted); }
  .scene-nav {
    display: flex; flex-wrap: nowrap; gap: 0.4rem; margin-bottom: 0.65rem;
    overflow-x: auto; -webkit-overflow-scrolling: touch; padding: 0.1rem 0 0.35rem;
  }
  .scene-nav button {
    font: inherit; flex: 0 0 auto; min-width: 3.15rem; padding: 0.42rem 0.55rem 0.38rem;
    border-radius: 8px; border: 1px solid var(--line); border-top: 4px solid #3d9a6a;
    background: var(--panel); color: var(--text); cursor: pointer;
    font-weight: 700; font-size: 0.95rem;
  }
  .race-card {
    display: flex; flex-wrap: wrap; gap: 0.35rem 0.85rem; align-items: center;
    margin: 0 0 0.55rem; font-size: 0.86rem; color: var(--text);
  }
  .race-card strong { font-weight: 700; }
  .header-pool {
    margin: 0 0 0.65rem; border: 1px solid var(--line); border-radius: 6px;
    background: #121b24; padding: 0.15rem 0.55rem 0.2rem;
  }
  .header-pool summary {
    cursor: pointer; color: var(--muted); font-size: 0.78rem; padding: 0.28rem 0;
  }
  .header-pool[open] { padding-bottom: 0.45rem; }
  .scene-nav button .tag {
    display: block; font-size: 0.65rem; font-weight: 500; color: var(--muted);
    margin-top: 0.1rem;
  }
  .scene-nav button.active {
    border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent);
  }
  .scene-nav button.life-late, .scene-nav button.life-near, .scene-nav button.life-at_post {
    border-color: var(--accent); color: var(--accent);
  }
  @keyframes scene-live-glow {
    0%, 100% { box-shadow: 0 0 10px 3px rgba(61, 154, 106, 0.55); }
    50% { box-shadow: 0 0 18px 5px rgba(90, 210, 140, 0.9); }
  }
  #sceneNav button.life-late,
  #sceneNav button.life-near,
  #sceneNav button.life-at_post,
  #statsSceneNav button.life-late,
  #statsSceneNav button.life-near,
  #statsSceneNav button.life-at_post {
    border-color: var(--accent);
    box-shadow: 0 0 12px 3px rgba(61, 154, 106, 0.7);
    animation: scene-live-glow 1.8s ease-in-out infinite;
  }
  #sceneNav button.active,
  #statsSceneNav button.active {
    border-color: var(--accent);
    outline: 1px solid var(--accent);
    outline-offset: 0;
  }
  #sceneNav button.active.life-late,
  #sceneNav button.active.life-near,
  #sceneNav button.active.life-at_post,
  #statsSceneNav button.active.life-late,
  #statsSceneNav button.active.life-near,
  #statsSceneNav button.active.life-at_post {
    box-shadow: 0 0 12px 3px rgba(61, 154, 106, 0.7);
    animation: scene-live-glow 1.8s ease-in-out infinite;
  }
  .scene-nav button.life-sealed, .scene-nav button.life-closed {
    opacity: 0.72; color: var(--warn);
  }
  .scene-nav button.life-unknown { opacity: 0.55; }
  .bar {
    display: flex; flex-wrap: wrap; gap: 0.65rem; align-items: end;
    margin-bottom: 0.85rem;
  }
  label { display: flex; flex-direction: column; gap: 0.25rem; font-size: 0.78rem; color: var(--muted); }
  select, button.action {
    font: inherit; border-radius: 6px; border: 1px solid var(--line);
    background: var(--panel); color: var(--text); padding: 0.42rem 0.7rem;
  }
  button.action {
    background: var(--accent); border-color: transparent; color: #04140c;
    font-weight: 600; cursor: pointer;
  }
  button.action.secondary { background: var(--panel); color: var(--text); border-color: var(--line); }
  button.action:disabled { opacity: 0.5; cursor: wait; }
  .meta {
    display: flex; flex-wrap: wrap; gap: 0.65rem 1.1rem;
    font-size: 0.85rem; color: var(--muted); margin-bottom: 0.65rem;
  }
  .meta strong { color: var(--text); font-weight: 600; }
  .flags span {
    display: inline-block; margin: 0.15rem 0.25rem 0 0; padding: 0.15rem 0.45rem;
    border: 1px solid var(--line); border-radius: 4px; font-size: 0.75rem;
  }
  table {
    width: 100%; border-collapse: collapse; background: rgba(26,34,44,0.72);
    border: 1px solid var(--line); border-radius: 8px; overflow: hidden;
  }
  th, td { padding: 0.5rem 0.6rem; text-align: right; border-bottom: 1px solid var(--line); }
  th:nth-child(2), td:nth-child(2) { text-align: center; }
  th { font-size: 0.72rem; color: var(--muted); font-weight: 600; background: #141b23; }
  tr:last-child td { border-bottom: none; }
  .move-short { color: var(--accent); }
  .move-flat { color: var(--muted); }
  .move-long { color: var(--warn); }
  td.finish-hit, .finish-hit { color: var(--accent); font-weight: 700; }
  .empty, .err { color: var(--muted); padding: 1.25rem 0; }
  .err { color: var(--bad); }
  .short { color: var(--accent); font-size: 0.75rem; }
  .panel[hidden] { display: none !important; }
  .panel {
    margin-top: 1.15rem; padding-top: 0.95rem; border-top: 1px solid var(--line);
  }
  .panel h2 { font-size: 1.02rem; font-weight: 600; margin: 0 0 0.3rem; }
  .panel .hint { color: var(--muted); font-size: 0.78rem; margin: 0 0 0.7rem; }
  .board-help {
    margin: 0 0 0.75rem; padding: 0.7rem 0.85rem;
    border: 1px solid var(--line); border-radius: 8px;
    background: rgba(26,34,44,0.55);
  }
  .board-help h2 { font-size: 1.02rem; font-weight: 600; margin: 0 0 0.35rem; }
  .board-help p {
    margin: 0.28rem 0 0; color: var(--muted); font-size: 0.8rem; line-height: 1.5;
  }
  .board-help strong { color: var(--text); font-weight: 600; }
  .panel .hint.help { line-height: 1.5; font-size: 0.8rem; }
  .panel .hint.help strong { color: var(--text); font-weight: 600; }
  .curve-tools {
    display: flex; flex-wrap: wrap; gap: 0.7rem; align-items: center;
    margin-bottom: 0.55rem;
  }
  .curve-tools label.inline {
    flex-direction: row; align-items: center; gap: 0.4rem; font-size: 0.85rem;
  }
  .curve-tools input[type="range"] { width: min(420px, 70vw); accent-color: var(--accent); }
  #curveCanvas, #histCurveCanvas {
    width: 100%; height: 220px; display: block;
    background: rgba(20, 27, 35, 0.85); border: 1px solid var(--line); border-radius: 8px;
  }
  #rankCurveCanvas, #histRankCurveCanvas {
    width: 100%; height: 260px; display: block;
    background: rgba(20, 27, 35, 0.85); border: 1px solid var(--line); border-radius: 8px;
  }
  .candle-scroll {
    overflow-x: auto; -webkit-overflow-scrolling: touch;
    border: 1px solid var(--line); border-radius: 8px;
    background: rgba(20, 27, 35, 0.85);
  }
  #histCandleCanvas {
    width: 100%; height: 360px; display: block; cursor: pointer;
    background: transparent;
  }
  @media (max-width: 640px) {
    #histCandleCanvas { height: 400px; }
  }
  .candle-tools { display: flex; flex-wrap: wrap; gap: 0.4rem; margin: 0.2rem 0 0.55rem; }
  .candle-tools button {
    font: inherit; font-weight: 600; font-size: 0.78rem;
    padding: 0.32rem 0.55rem; border-radius: 6px; border: 1px solid var(--line);
    background: var(--panel); color: var(--muted); cursor: pointer;
  }
  .candle-tools button.active {
    background: var(--accent); color: #04140c; border-color: transparent;
  }
  .candle-banner { color: var(--warn); font-size: 0.82rem; margin: 0 0 0.55rem; }
  .candle-readout { font-size: 0.8rem; color: var(--muted); min-height: 1.3rem; margin-top: 0.45rem; }
  .legend {
    display: flex; flex-wrap: wrap; gap: 0.55rem 1rem;
    margin-top: 0.5rem; font-size: 0.78rem; color: var(--muted);
  }
  .legend i {
    display: inline-block; width: 0.7rem; height: 0.7rem; border-radius: 2px;
    margin-right: 0.3rem; vertical-align: -0.05rem;
  }
  .legend i.hollow {
    background: transparent !important; border: 1.5px solid #3d9a6a; box-sizing: border-box;
  }
  .rank-picks {
    display: flex; flex-wrap: wrap; gap: 0.35rem; align-items: center;
    margin: 0.15rem 0 0.55rem;
  }
  .rank-picks .pick-label {
    font-size: 0.78rem; color: var(--muted); margin-right: 0.15rem;
  }
  .rank-picks button {
    font: inherit; font-weight: 600; font-size: 0.78rem;
    min-width: 2.4rem; min-height: 2.1rem; padding: 0.28rem 0.5rem;
    border-radius: 6px; border: 1px solid var(--line);
    background: var(--panel); color: var(--muted); cursor: pointer;
  }
  .rank-picks button.rank-pick {
    display: inline-flex; flex-direction: column; align-items: center;
    justify-content: center; gap: 0.18rem;
    padding: 0.22rem 0.42rem 0.26rem;
  }
  .rank-picks button.rank-pick .pick-swatch {
    display: block; width: 1.35rem; height: 3px; border-radius: 2px;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.28);
  }
  .rank-picks button.on {
    background: var(--accent); color: #04140c; border-color: transparent;
  }
  .rank-picks button.reset {
    font-weight: 500; min-width: auto;
  }
  .cp-tabs { display: flex; flex-wrap: wrap; gap: 0.35rem; margin-bottom: 0.7rem; }
  .cp-tabs button {
    background: var(--panel); color: var(--muted); border: 1px solid var(--line);
    font: inherit; font-weight: 500; padding: 0.32rem 0.5rem; font-size: 0.78rem;
    border-radius: 6px; cursor: pointer; line-height: 1.25; text-align: center;
  }
  .cp-tabs button .cp-tab-time {
    display: block; font-size: 0.68rem; font-weight: 500; opacity: 0.82;
  }
  #nodeReplayLabel, #histNodeReplayLabel { display: block; width: 100%; }
  .cp-tabs button.active {
    background: var(--accent); color: #04140c; border-color: transparent; font-weight: 700;
  }
  .pool-switch { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 4px; max-width: 28rem; margin: 0.5rem 0 0.7rem; }
  .pool-switch button {
    min-height: 2.6rem; padding: 0 0.2rem; margin: 0; font: inherit; font-size: 0.9rem; font-weight: 600;
    background: var(--panel); color: var(--text); border: 1px solid #3a4858; border-radius: 6px;
    cursor: pointer; touch-action: manipulation;
  }
  .pool-switch button.active { background: var(--accent); border-color: var(--accent); color: #04140c; }
  .pool-index { overflow-x: auto; }
  .interval-cum { margin-top: 1.6rem; padding-top: 1rem; border-top: 1px solid #3a4858; overflow-x: auto; }
  .interval-cum h3 { margin: 0 0 0.5rem; font-size: 1.05rem; }
  #poolIntervalBase { overflow-x: auto; }
  .pool-note { margin: 0 0 0.4rem; font-size: 0.8rem; color: var(--muted); }
  @media (max-width: 640px) { .pool-index th, .pool-index td { padding: 0.45rem 0.3rem; } }
  .cp-meta { font-size: 0.78rem; color: var(--muted); margin-bottom: 0.5rem; }
  .view[hidden] { display: none !important; }
  .ops-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
    gap: 0.55rem; margin-bottom: 1rem;
  }
  .ops-card {
    background: rgba(26,34,44,0.85); border: 1px solid var(--line);
    border-radius: 8px; padding: 0.65rem 0.75rem;
  }
  .ops-card .k { font-size: 0.72rem; color: var(--muted); }
  .ops-card .v { font-size: 1.05rem; font-weight: 700; margin-top: 0.2rem; }
  .day-nav { display: flex; flex-wrap: wrap; gap: 0.35rem; margin-bottom: 0.85rem; }
  .day-nav button {
    font: inherit; border-radius: 6px; border: 1px solid var(--line);
    background: var(--panel); color: var(--text); padding: 0.4rem 0.65rem;
    cursor: pointer; font-size: 0.82rem;
  }
  .day-nav button.active {
    background: var(--focus); color: #071018; border-color: transparent; font-weight: 700;
  }
  @media (max-width: 600px) {
    .day-nav {
      flex-wrap: nowrap; overflow-x: auto; overscroll-behavior-x: contain;
      -webkit-overflow-scrolling: touch; padding-bottom: 0.3rem;
    }
    .day-nav button { flex: 0 0 auto; white-space: nowrap; min-height: 2.5rem; }
  }
  footer { margin-top: 1rem; font-size: 0.78rem; color: var(--muted); line-height: 1.45; }
  .mono { font-variant-numeric: tabular-nums; }
  tr.top6 td { background: rgba(61, 154, 106, 0.12); }
  .top6-tag { color: var(--accent); font-size: 0.72rem; font-weight: 700; }
  .consensus-nums {
    display: flex; flex-wrap: wrap; gap: 0.55rem; align-items: stretch;
  }
  .consensus-num {
    min-width: 7.4rem; padding: 0.45rem 0.65rem 0.55rem;
    border: 1px solid var(--line); border-radius: 8px;
    background: var(--panel); text-align: center;
  }
  .consensus-num .ord {
    display: block; font-size: 0.68rem; color: var(--muted); font-weight: 600;
  }
  .consensus-num .horse {
    display: block; margin-top: 0.1rem;
    font-size: 1.35rem; font-weight: 700; color: var(--text);
    font-variant-numeric: tabular-nums;
  }
  .consensus-num .odds {
    display: block; margin-top: 0.2rem;
    font-size: 0.72rem; color: var(--text);
    font-variant-numeric: tabular-nums;
  }
  .consensus-num .ranks {
    display: block; margin-top: 0.28rem;
    font-size: 0.66rem; line-height: 1.35; color: var(--muted);
    text-align: left;
  }
  .overlap { margin-top: 0.8rem; }
  .overlap summary { cursor: pointer; color: var(--muted); font-size: 0.82rem; margin-bottom: 0.5rem; }
  .overlap-table { width: max-content; min-width: 100%; font-size: 0.82rem; }
  .overlap-table th, .overlap-table td { white-space: nowrap; padding: 0.4rem 0.5rem; }
  .overlap-table th:first-child, .overlap-table td:first-child { text-align: left; }
  .sort-toggle { font-size: 0.78rem; margin: 0 0 0.5rem; }
  .pool-chart { margin: 0.2rem 0 0.7rem; }
  .pool-chart-legend { display: flex; flex-wrap: wrap; gap: 0.55rem; font-size: 0.72rem; color: var(--text); margin-bottom: 0.35rem; }
  .pool-key { color: var(--text); }
  .pool-key::before { content: ""; display: inline-block; width: 0.55rem; height: 0.55rem; margin-right: 0.25rem; border-radius: 2px; vertical-align: -1px; }
  .pool-chart-plot { display: flex; align-items: flex-end; gap: 0.35rem; min-height: 92px; overflow-x: auto; }
  .pool-chart-col { display: flex; flex-direction: column; align-items: center; gap: 0.15rem; min-width: 1.6rem; font-size: 0.68rem; color: var(--muted); }
  .pool-chart-bars { display: flex; flex-direction: column-reverse; justify-content: flex-start; width: 14px; height: 88px; }
  .pool-bar { display: block; width: 14px; }
  .pool-bar.pool-win, .pool-key.pool-win::before { background: #e7f4ff; }
  .pool-bar.pool-pla, .pool-key.pool-pla::before { background: #b7dbff; }
  .pool-bar.pool-qin, .pool-key.pool-qin::before { background: #7eb8f2; }
  .pool-bar.pool-qpl, .pool-key.pool-qpl::before { background: #4a90d9; }
  .pool-bar.pool-up, .pool-key.pool-up::before { background: #2b6cb0; }
  .pool-bar.pool-down, .pool-key.pool-down::before { background: #1a4f86; }
  .money-list th, .money-list td { text-align: right; padding: 0.28rem 0.42rem; font-size: 0.82rem; }
  .money-list th:first-child, .money-list td.ml-horse { text-align: left; }
  .ml-num { display: block; font-size: 1.1rem; font-weight: 700; }
  .ml-main { display: block; }
  .ml-sub { display: block; font-size: 0.74rem; color: var(--muted); }
  .ml-mark { display: inline-block; margin-left: 0.3rem; padding: 0 0.3rem; border-radius: 4px; font-size: 0.68rem; font-weight: 700; }
  .ml-burst { background: rgba(230, 170, 60, 0.2); color: var(--warn); }
  .ml-large { background: var(--bad); color: #fff; }
  td.ml-on-burst { background: rgba(230, 170, 60, 0.08); }
  td.ml-on-large { background: rgba(220, 70, 70, 0.14); }
  @media (max-width: 640px) {
    .money-list thead { display: none; }
    .money-list, .money-list tbody { display: block; }
    .money-list tr { display: grid; grid-template-columns: 3.6rem 1fr 1fr; border-bottom: 1px solid var(--line); }
    .money-list td { border-bottom: none; padding: 0.3rem 0.4rem; font-size: 0.82rem; }
    .money-list td.ml-horse { grid-row: span 8; }
    .money-list td.ml-total { grid-column: span 2; }
    .money-list td.ml-total .ml-main, .money-list td.ml-total .ml-sub { display: inline; }
    .money-list td.ml-cell::before { content: attr(data-label); display: block; font-size: 0.66rem; color: var(--muted); }
  }
  .fund-pools {
    display: flex; flex-wrap: wrap; gap: 0.4rem 1rem; align-items: center;
    background: #f8fafc; color: #1b2430; border: 1px solid #c9d2dc;
    padding: 0.45rem 0.7rem; margin: 0 0 0.7rem; font-size: 0.82rem;
  }
  .fund-pools b { font-weight: 700; }
  .fund-wrap { overflow-x: auto; background: #fff; border-radius: 4px; }
  table.funds {
    width: max-content; max-width: none; min-width: 0; border-collapse: collapse; table-layout: fixed;
    color: #1b2430; font-size: 0.86rem; background: #fff;
  }
  table.funds th, table.funds td {
    border: 1px solid #c5ced8; text-align: center; padding: 0.28rem 0.08rem;
    width: 2.55rem; height: 2.35rem; box-sizing: border-box;
  }
  table.funds thead th {
    background: #1a3d7c; color: #fff; font-weight: 700; font-size: 0.72rem; line-height: 1.2;
    white-space: normal;
  }
  table.funds .fund-horse { width: 4.15rem; }
  table.funds .horse-name {
    width: var(--fund-name-col, calc(4em + 12px));
    min-width: var(--fund-name-col, calc(4em + 12px));
    max-width: none; white-space: nowrap; overflow: visible; text-overflow: clip;
  }
  table.funds .fund-odds { width: 4.55rem; }
  table.funds .score { width: 2.55rem; }
  table.funds .fund-dbl { width: 2.7rem; color: var(--muted); }
  table.funds .fund-sort {
    background: none; border: 0; color: inherit; font: inherit; font-weight: 700;
    cursor: pointer; padding: 0; width: 100%;
  }
  table.funds .fund-burst {
    display: inline-block; margin-left: 0.2rem; font-size: 0.68rem; font-weight: 800; color: #9b0f1a;
  }
  .fund-summary {
    display: flex; flex-direction: column; gap: 0.45rem;
    margin: 0 0 0.65rem; font-size: 0.9rem; color: #1b2430;
  }
  .fund-summary-row {
    display: flex; flex-wrap: wrap; gap: 0.45rem 0.7rem; align-items: center;
    min-height: 3.35rem; padding: 0.42rem 0.7rem;
    background: #fff6d8; border-radius: 10px;
  }
  .fund-summary b { font-weight: 700; color: #1b2430; }
  .fund-index-pick { flex: 0 0 auto; }
  .fund-index-btn {
    display: inline-flex; align-items: center; gap: 0.35rem;
    min-height: 2.55rem; padding: 0.35rem 0.7rem;
    border: 0; border-radius: 999px; cursor: pointer;
    background: linear-gradient(135deg, #f0b429 0%, #ef7a45 55%, #e25b6a 100%);
    color: #fff; font: inherit; font-weight: 800; font-size: 0.92rem;
  }
  .index-top6-tag { cursor: default; }
  .index-node-note { color: #6b5a2a; font-size: 0.8rem; }
  .fund-index-btn .chev { font-size: 0.72rem; line-height: 1; }
  .fund-index-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem 0.7rem; }
  .fund-index-note { color: var(--muted); font-size: 0.8rem; }
  .fund-index-menu {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(10.5rem, 1fr)); gap: 0.35rem;
    padding: 0.45rem; border-radius: 10px; background: #fff; border: 1px solid #e0c36a;
  }
  .fund-index-menu button {
    display: flex; align-items: center; gap: 0.5rem; width: 100%; min-height: 2.75rem; margin: 0;
    text-align: left; border: 1px solid #e3e7ec; background: transparent;
    color: #1b2430; font: inherit; font-weight: 700; padding: 0.3rem 0.55rem;
    border-radius: 7px; cursor: pointer; touch-action: manipulation;
  }
  .fund-index-menu button.active { background: #fff4d2; border-color: #e0a526; }
  .fund-index-menu button[aria-disabled="true"] { cursor: default; }
  .fund-index-menu .tick {
    flex: 0 0 1.2rem; height: 1.2rem; box-sizing: border-box; border: 2px solid #9aa5b1; border-radius: 4px;
    display: inline-flex; align-items: center; justify-content: center; font-size: 0.8rem; line-height: 1; color: #fff;
  }
  .fund-index-menu .active .tick { background: #d9822b; border-color: #d9822b; }
  .fund-index-label { min-width: 6.4rem; font-weight: 700; color: #1b2430; }
  .fund-summary-row[data-fund-board] .fund-index-label { min-width: 6.2em; }
  @media (max-width: 599px) {
    .fund-index-menu { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .fund-index-menu button { font-size: 0.85rem; gap: 0.35rem; padding: 0.3rem 0.4rem; }
    .fund-summary-row[data-fund-board] .fund-index-label { flex: 1 0 100%; }
  }
  .fund-picks { display: inline-flex; flex-wrap: wrap; gap: 0.42rem; align-items: center; }
  .fund-pick {
    position: relative; display: inline-flex; align-items: center; justify-content: center;
    width: 2.55rem; height: 2.55rem; min-width: 2.55rem; padding: 0;
    border-radius: 50%; border: 1.5px solid #d4a017;
    background: #fff; color: #1d4f91;
    font-weight: 800; font-size: 1.05rem; line-height: 1;
  }
  .fund-pick.ringed { border-color: #d4a017; background: #fff; color: #1d4f91; }
  .fund-pick.p1 { background: #d32f2f; border-color: #d32f2f; color: #fff; }
  .fund-pick.p2 { background: #2e9a3a; border-color: #2e9a3a; color: #fff; }
  .fund-pick.p3 { background: #1e6fd9; border-color: #1e6fd9; color: #fff; }
  .fund-pick.p4 { background: #ef8a1f; border-color: #ef8a1f; color: #fff; }
  .fund-pick .mark {
    position: absolute; top: -0.28rem; left: -0.22rem;
    min-width: 1.02rem; height: 1.02rem; padding: 0 0.12rem;
    border-radius: 999px; background: #1c1c1c; color: #f0c14a;
    font-size: 0.62rem; line-height: 1; font-weight: 800;
    display: inline-flex; align-items: center; justify-content: center;
  }
  .fund-pick-wrap { display: inline-flex; align-items: center; gap: 0.18rem; }
  .fund-burst-n {
    min-width: 1.35rem; color: #9b0f1a; font-size: 0.78rem; font-weight: 800; line-height: 1;
    white-space: nowrap;
  }
  .fund-summary:has(> .fund-index-bar) { gap: 0.25rem; margin-bottom: 0.5rem; }
  .fund-index-bar .fund-index-btn {
    min-height: 1.9rem; padding: 0.15rem 0.65rem; font-size: 0.85rem; line-height: 1.2;
    touch-action: manipulation;
  }
  .fund-index-menu { gap: 0.25rem; padding: 0.3rem; }
  .fund-index-menu button { min-height: 2.25rem; padding-top: 0.2rem; padding-bottom: 0.2rem; }
  .fund-summary-row[data-fund-board] {
    min-height: 0; gap: 0.3rem 0.7rem; padding: 0.35rem 0.6rem 0.25rem; border-radius: 8px;
  }
  .fund-summary-row[data-fund-board] .fund-index-label { line-height: 1.2; }
  .fund-summary-row[data-fund-board] .fund-picks { gap: 0.35rem 0.45rem; }
  .fund-summary-row[data-fund-board] .fund-pick {
    width: 2.1rem; height: 2.1rem; min-width: 2.1rem; font-size: 0.98rem;
  }
  .fund-summary-row[data-fund-board] .fund-pick .mark {
    top: -0.28rem; left: -0.32rem; min-width: 0.95rem; height: 0.95rem; padding: 0 0.08rem;
  }
  @media (max-width: 599px) {
    .fund-summary-row[data-fund-board] { padding: 0.25rem 0.55rem; }
    .fund-summary-row[data-fund-board] .fund-index-label { font-size: 0.82rem; }
    .fund-summary-row[data-fund-board] .fund-pick { width: 2rem; height: 2rem; min-width: 2rem; font-size: 0.95rem; }
  }
  .fund-rates {
    display: grid; grid-template-columns: repeat(6, 3.1rem); gap: 0 0.4rem;
    margin-left: auto; text-align: center; line-height: 1.2; font-variant-numeric: tabular-nums;
  }
  .fund-rate { display: flex; flex-direction: column; white-space: nowrap; }
  .fund-rate span { color: #6b5a2a; font-size: 0.7rem; }
  .fund-rate strong { color: #1b2430; font-size: 0.8rem; font-weight: 700; }
  .fund-index-bar .fund-rate-note { flex: 1 1 11rem; font-size: 0.72rem; line-height: 1.25; }
  @media (max-width: 599px) {
    .fund-summary-row.has-rates { gap: 0.35rem 0.4rem; }
    .fund-summary-row.has-rates .fund-index-label { flex: 0 0 auto; min-width: 6em; }
    .fund-summary-row.has-rates .fund-picks { order: 2; flex: 1 0 100%; }
    .fund-rates {
      order: 1; flex: 1 1 13rem; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.05rem 0.6rem;
      margin: 0; padding: 0.1rem 0.3rem; border-radius: 5px; background: rgba(224, 165, 38, 0.13);
    }
    .fund-rate { flex-direction: row; justify-content: space-between; align-items: baseline; gap: 0.1rem; }
    .fund-rate span { font-size: 0.68rem; }
    .fund-rate strong { font-size: 0.74rem; }
  }
    .fund-rate span { font-size: 0.64rem; }
    .fund-rate strong { font-size: 0.74rem; }
  }
  table.funds tbody tr:nth-child(even) td { background: #f4f7fb; }
  table.funds thead .horse-name,
  table.funds thead .horse-name .fund-sort { color: #fff; text-align: center; }
  table.funds tbody .horse-name {
    text-align: left; padding-left: 4px; padding-right: 4px; color: #1548a0; font-weight: 700;
  }
  table.funds thead .fund-dbl { color: #fff; }
  table.funds .horse-link {
    background: none; border: 0; color: #1548a0; font: inherit; font-weight: 700;
    cursor: pointer; padding: 0;
  }
  table.funds .odds.fly { color: #c05612; font-weight: 800; }
  table.funds .odds.back { color: #1e5bb8; font-weight: 800; }
  table.funds .odds .tag { display: inline-block; margin-left: 4px; font-size: 0.72rem; font-weight: 800; }
  table.funds .odds .tag.flat { margin-left: 5px; }
  table.funds .score { font-weight: 700; }
  table.funds .score.anom { background: #2e9a3a !important; color: #fff; }
  table.funds .score.severe { background: #8a4b22 !important; color: #fff; }
  table.funds .score.burst { color: #9b0f1a; font-weight: 800; }
  table.funds .score.anom.burst, table.funds .score.severe.burst {
    color: #9b0f1a; text-shadow: 0 0 2px #fff, 0 0 3px #fff;
  }
  table.funds tr.ml-focus td { outline: 2px solid #e87722; }
  .fund-legend { display: flex; flex-wrap: wrap; gap: 0.45rem 1rem; margin-top: 0.7rem; font-size: 0.78rem; color: var(--muted); }
  .fund-swatch { width: 0.85rem; height: 0.85rem; display: inline-block; vertical-align: -2px; margin-right: 0.25rem; }
  .fund-swatch.green { background: #2e9a3a; }
  .fund-swatch.brown { background: #8a4b22; }
  .fund-replay {
    display: flex; flex-wrap: wrap; gap: 0.45rem 0.8rem; align-items: center;
    margin: 0 0 0.55rem; font-size: 0.82rem; color: var(--muted);
  }
  .fund-replay[data-fund-replay] { flex-direction: column; align-items: stretch; max-width: 34rem; }
  .fund-nodes { display: grid; grid-template-columns: repeat(8, minmax(0, 1fr)); gap: 3px; }
  .fund-step { display: flex; gap: 0.5rem; align-items: center; }
  .fund-replay button {
    min-height: 2.5rem; padding: 0 0.1rem; margin: 0; font: inherit; font-weight: 600;
    background: var(--panel); color: var(--text); border: 1px solid #3a4858; border-radius: 6px;
    cursor: pointer; touch-action: manipulation; user-select: none; -webkit-user-select: none;
  }
  .fund-replay button:disabled { opacity: 0.35; cursor: default; }
  .fund-nodes button.passed { border-color: var(--accent); color: #7fd3a6; }
  .fund-nodes button.active { background: var(--accent); border-color: var(--accent); color: #04140c; }
  .fund-step button { flex: 0 0 3.5rem; font-size: 1rem; }
  .fund-step button.fund-live { flex: 0 0 auto; padding: 0 0.6rem; font-size: 0.82rem; border-color: var(--accent); }
  .fund-now { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; align-items: center; line-height: 1.3; font-variant-numeric: tabular-nums; }
  .fund-now strong { color: var(--text); font-size: 1.05rem; }
  .fund-now span, .fund-replay-note { font-size: 0.74rem; }
  .fund-bars { max-width: 56rem; margin: 0 0 0.8rem; padding: 1rem 1.2rem; background: #fbfcfb; color: #1a1a1a; border-radius: 8px; font-variant-numeric: tabular-nums; }
  .fund-bars-head { display: flex; flex-wrap: wrap; align-items: center; gap: 0.25rem 0.8rem; }
  .fund-bars-head b { font-size: 1.3rem; font-weight: 800; line-height: 1.3; }
  .fund-bars-head span { color: #666; font-size: 0.85rem; }
  .fund-bars-head button { order: 1; margin: 0 0 0 auto; padding: 0.25rem 0.7rem; background: #fff; border: 1px solid #c49a5c; border-radius: 6px; color: #444; font: inherit; font-size: 0.8rem; cursor: pointer; }
  .fund-bars-grid { display: flex; margin-top: 1.6rem; }
  .fund-bars-axis { flex: 0 0 3.2rem; display: flex; flex-direction: column; color: #555; }
  .fund-bars-plot { flex: 1 1 0; min-width: 0; display: flex; }
  .fund-row { display: block; width: 100%; height: 1.55rem; line-height: 1.55rem; text-align: center; font-size: 0.92rem; white-space: nowrap; overflow: hidden; color: #1a1a1a; }
  .fund-bars-axis .fund-row, .fund-bars-axis .fund-bar-no { text-align: right; padding-right: 8px; color: #555; font-weight: 400; font-size: 0.82rem; }
  .fund-row-seg { margin-top: 0.35rem; border-top: 1px solid #dfe3e0; height: 1.7rem; line-height: 1.75rem; }
  .fund-lean { position: relative; display: flex; align-items: center; justify-content: center; width: 100%; height: 52px; margin: 3px 0; font-size: 0.82rem; background: linear-gradient(#b9bfbb, #b9bfbb) center / 100% 1px no-repeat; }
  .fund-bars-axis .fund-lean { background: none; justify-content: flex-end; padding-right: 8px; }
  .fund-lean i { position: absolute; left: 22%; right: 22%; }
  .fund-lean i.up { bottom: 50%; background: #c9cdca; }
  .fund-lean i.dn { top: 50%; background: #c9cdca; }
  .fund-lean i.high, .fund-swatch.fund-lean-key.high { background: #8fb3d9; border: 1px solid #4f7fae; }
  .fund-lean i.hot, .fund-lean-key { background: #2f5f93; border: 1px solid #234a73; }
  .fund-row-lean.high, .fund-row-times.high { color: #3d6f9f; }
  .fund-row-lean.hot, .fund-row-times.hot { color: #1f4a7a; font-weight: 800; }
  .fund-row-lean.low, .fund-row-times.low { color: #777; }
  .fund-bars-plot.weak .fund-lean i { opacity: 0.45; }
  .fund-seg-head { display: flex; flex-wrap: wrap; gap: 0.2rem 0.8rem; margin-top: 0.6rem; font-size: 0.85rem; color: #555; }
  .fund-seg-head b, .fund-seg-head strong { color: #1a1a1a; }
  .fund-bars-head .fund-seg-tag { color: #2f5f93; }
  .fund-seg-weak { color: #a8321f; }
  .fund-bar-col { flex: 1 1 0; min-width: 0; display: flex; flex-direction: column; align-items: center; padding: 0; margin: 0; border: 0; border-radius: 0; background: none; color: #1a1a1a; font: inherit; cursor: pointer; }
  .fund-bar-track { position: relative; display: flex; flex-direction: column; justify-content: flex-end; align-items: center; width: 100%; height: 320px; margin-bottom: 0.4rem; }
  .fund-bar-col .fund-bar-track { background: linear-gradient(#e9ecea, #e9ecea) center / 1px 100% no-repeat, repeating-linear-gradient(to top, #e9ecea 0 1px, transparent 1px 40px); box-shadow: inset 0 1px #e9ecea; }
  .fund-bars-axis .fund-bar-track span { position: absolute; right: 8px; transform: translateY(50%); font-size: 0.78rem; line-height: 1; color: #777; }
  .fund-bar-total { position: absolute; left: 0; right: 0; bottom: 3px; z-index: 1; text-align: center; font-size: 1.1rem; font-weight: 700; line-height: 1.2; white-space: nowrap; color: #1a1a1a; }
  .fund-bar-total.out { font-size: 0.95rem; margin-bottom: 2px; }
  .fund-bar { --body: #f6ecd9; --mid: #d9b77f; --top: #8a5a2b; --edge: #b88a4a; display: flex; flex-direction: column-reverse; width: 78%; max-width: 3.4rem; flex: 0 0 auto; height: 0; overflow: hidden; border: 1px solid var(--edge); transition: height var(--bar-time, 400ms) cubic-bezier(0.22, 1, 0.36, 1) var(--bar-delay, 0ms); }
  .fund-bar.anom { --top: #5f9e45; --edge: #5f9e45; }
  .fund-bar.severe { --top: #c23b26; --edge: #a8321f; }
  .fund-bar-mid { background: var(--mid, #d9b77f); border-bottom: 1px solid var(--edge, #b88a4a); }
  .fund-bar .fund-bar-mid.none { border-width: 0; }
  .fund-split { max-width: 56rem; margin: -0.4rem 0 0.8rem; padding: 0.6rem 1rem; background: #fbfcfb; color: #1a1a1a; border-radius: 8px; font-size: 0.85rem; }
  .fund-split-parts { display: flex; flex-wrap: wrap; gap: 0.3rem 1.2rem; margin-top: 0.35rem; font-variant-numeric: tabular-nums; }
  .fund-split-parts span { display: inline-flex; align-items: center; gap: 0.35rem; }
  .fund-split .fund-swatch { margin: 0; border: 1px solid #b88a4a; }
  .fund-split .fund-bar-add.anom { background: #5f9e45; border-color: #5f9e45; }
  .fund-split .fund-bar-add.severe { background: #c23b26; border-color: #a8321f; }
  .fund-split small { display: block; margin-top: 0.3rem; color: #777; }
  .fund-bar i { display: block; flex-basis: 0; flex-shrink: 1; min-height: 0; transition: flex-grow var(--bar-time, 400ms) cubic-bezier(0.22, 1, 0.36, 1) var(--bar-delay, 0ms); }
  .fund-bars-plot.entering .fund-bar { --bar-time: 650ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(2) .fund-bar { --bar-delay: 30ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(3) .fund-bar { --bar-delay: 60ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(4) .fund-bar { --bar-delay: 90ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(5) .fund-bar { --bar-delay: 120ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(6) .fund-bar { --bar-delay: 150ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(7) .fund-bar { --bar-delay: 180ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(8) .fund-bar { --bar-delay: 210ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(9) .fund-bar { --bar-delay: 240ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(10) .fund-bar { --bar-delay: 270ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(11) .fund-bar { --bar-delay: 300ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(12) .fund-bar { --bar-delay: 330ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(13) .fund-bar { --bar-delay: 360ms; }
  .fund-bars-plot.entering .fund-bar-col:nth-child(14) .fund-bar { --bar-delay: 390ms; }
  .fund-bar.still, .fund-bar.still i { transition: none; }
  @media (prefers-reduced-motion: reduce) { .fund-bar, .fund-bar i { transition: none; } }
  .fund-bars .fund-bar-no { margin: 0; color: #1a1a1a; font-size: 1.1rem; font-weight: 700; }
  .fund-bars .fund-bars-axis .fund-bar-no { color: #555; font-weight: 400; font-size: 0.82rem; }
  .fund-bars .fund-row-chg { height: 1.4rem; line-height: 1.4rem; }
  .fund-bars .fund-bar-col em { font-style: normal; font-size: 0.85rem; color: #777; white-space: nowrap; }
  .fund-bars .fund-bar-col em.up { color: #8a5a1c; font-weight: 600; }
  .fund-bars .fund-bar-name { font-size: 0.74rem; color: #777; }
  .fund-bars .fund-bars-key { align-items: center; margin: 0.7rem 0 0; gap: 0.4rem 1.4rem; font-size: 0.82rem; color: #444; }
  .fund-bars .fund-bars-key span { display: inline-flex; align-items: center; gap: 0.4rem; }
  .fund-bars .fund-bars-key .fund-swatch { width: 1.2rem; height: 0.95rem; margin: 0; border: 1px solid #c49a5c; }
  .fund-bars .fund-bars-key .fund-bar-add.anom { background: #5f9e45; border-color: #5f9e45; }
  .fund-bars .fund-bars-key .fund-bar-add.severe { background: #c23b26; border-color: #a8321f; }
  .fund-bars .fund-bars-key .fund-lean-key { border-color: #234a73; }
  .fund-bars .fund-bars-key .fund-lean-key.high { border-color: #4f7fae; }
  .fund-bars .fund-bars-note { margin: 0.5rem 0 0; font-size: 0.76rem; color: #777; }
  .fund-bars #indexBars + .fund-bars-detail, .fund-bars #histIndexBars + .fund-bars-detail { max-width: 56rem; }
  #indexBars + .fund-bars-detail, #histIndexBars + .fund-bars-detail { max-width: 56rem; }
  .fund-bar-base { background: var(--body, #f6ecd9); }
  .fund-bar-add { background: var(--top, #8a5a2b); border-bottom: 1px solid var(--edge, #b88a4a); }
  .fund-bar .fund-bar-add { min-height: 6px; flex-shrink: 0; }
  .fund-bar .fund-bar-add.none { min-height: 0; border-width: 0; }
  .fund-bar-no { margin-top: 0.2rem; font-size: 0.85rem; font-weight: 700; color: #8fc1f5; }
  .fund-bar-col em { font-style: normal; font-size: 0.68rem; color: var(--muted); white-space: nowrap; letter-spacing: -0.03em; }
  .fund-bar-col em.up { color: #f0c14a; }
  .fund-bar-name { font-size: 0.72rem; color: var(--muted); white-space: nowrap; max-width: 100%; overflow: hidden; }
  .fund-bars-key { margin: 0.5rem 0.2rem 0; gap: 0.3rem 0.8rem; }
  .fund-bars-note { margin: 0.25rem 0.2rem 0; font-size: 0.72rem; color: var(--muted); }
  .trend-card { max-width: 56rem; margin: 0 0 0.8rem; padding: 1rem 1.2rem; background: #fbfcfb; color: #1a1a1a; border-radius: 8px; font-variant-numeric: tabular-nums; }
  .trend-title { font-size: 1.3rem; font-weight: 800; line-height: 1.3; }
  .trend-sub { margin-top: 0.25rem; font-size: 0.85rem; color: #666; }
  .trend-warn { color: #a8321f; }
  .trend-grid, .trend-plot { display: flex; }
  .trend-grid { margin-top: 2rem; }
  .trend-axis { flex: 0 0 3.2rem; display: flex; flex-direction: column; }
  .trend-plot { flex: 1 1 0; min-width: 0; }
  .trend-col { flex: 1 1 0; min-width: 0; display: flex; flex-direction: column; padding: 0; margin: 0; border: 0; border-radius: 0; background: none; color: inherit; font: inherit; cursor: pointer; }
  .trend-track { position: relative; display: flex; justify-content: center; align-items: flex-end; width: 100%; height: 418px; margin-bottom: 0.4rem; }
  .trend-col .trend-track { background: linear-gradient(#e9ecea, #e9ecea) center / 1px 100% no-repeat, repeating-linear-gradient(to top, #e9ecea 0 1px, transparent 1px 38px); box-shadow: inset 0 1px #e9ecea; }
  .trend-axis .trend-track span { position: absolute; right: 8px; transform: translateY(50%); font-size: 0.78rem; line-height: 1; color: #777; }
  .trend-bar { --body: #f3e6cf; --top: #dcc39a; --edge: #c49a5c; position: relative; display: flex; flex-direction: column; width: 78%; max-width: 3.4rem; border: 1px solid var(--edge); transition: height 400ms ease-out; }
  .trend-col.green .trend-bar { --body: #e3f1d9; --top: #9cc98a; --edge: #6c9a58; }
  .trend-bar i { display: block; flex-basis: 0; min-height: 0; transition: flex-grow 400ms ease-out; }
  .trend-top { background: var(--top); border-bottom: 1px solid var(--edge); }
  .trend-base { background: var(--body); }
  .trend-text { display: flex; flex-direction: column; align-items: center; font-size: 1rem; line-height: 1.2; color: #1a1a1a; }
  .trend-text b { font-size: 1.2rem; font-weight: 700; }
  .trend-bar .trend-text { position: absolute; left: 0; right: 0; bottom: 3px; }
  .trend-over { position: absolute; left: 0; right: 0; display: flex; flex-direction: column; align-items: center; gap: 4px; padding-bottom: 4px; transition: bottom 400ms ease-out; pointer-events: none; }
  .trend-over .trend-text b { font-size: 0.95rem; }
  @media (prefers-reduced-motion: reduce) { .trend-bar, .trend-bar i, .trend-over { transition: none; } }
  .trend-dot { display: inline-flex; flex: 0 0 auto; align-items: center; justify-content: center; width: 2.4rem; height: 2.4rem; border-radius: 50%; font-size: 0.95rem; border: 2px solid #1a1a1a; }
  .trend-dot.white { background: #fff; color: #1a1a1a; }
  .trend-dot.red { background: #a8321f; color: #fff; }
  .trend-row { display: block; height: 1.7rem; line-height: 1.7rem; text-align: center; font-size: 1rem; white-space: nowrap; }
  .trend-row.t-no { font-size: 1.1rem; font-weight: 700; }
  .trend-row.t-from { font-size: 0.9rem; color: #777; }
  .trend-axis .trend-row { text-align: right; padding-right: 8px; font-size: 0.82rem; font-weight: 400; color: #555; }
  .trend-key { display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem 1.6rem; margin-top: 0.7rem; font-size: 0.82rem; color: #444; }
  .trend-key span { display: inline-flex; align-items: center; gap: 0.4rem; }
  .trend-key i { display: inline-block; flex: 0 0 auto; width: 1.2rem; height: 0.95rem; border: 1px solid #c49a5c; }
  .trend-key .trend-k1 { background: #f3e6cf; } .trend-key .trend-k2 { background: #dcc39a; } .trend-key .trend-k3 { background: #9cc98a; border-color: #6c9a58; }
  .trend-key .trend-dot { width: 1.15rem; height: 1.15rem; border: 2px solid #1a1a1a; }
  .trend-aside { margin-left: auto; color: #999; font-size: 0.74rem; }
  @media (max-width: 640px) {
    .trend-card { padding: 0.7rem 0.3rem; }
    .trend-title, .trend-sub, .trend-key { padding: 0 0.3rem; }
    .trend-title { font-size: 1rem; }
    .trend-sub { font-size: 0.72rem; }
    .trend-grid { margin-top: 1.4rem; }
    .trend-axis { flex-basis: 1.75rem; }
    .trend-track { height: 330px; }
    .trend-col .trend-track { background-size: 1px 100%, auto; background-image: linear-gradient(#e9ecea, #e9ecea), repeating-linear-gradient(to top, #e9ecea 0 1px, transparent 1px 30px); }
    .trend-axis .trend-track span { right: 3px; font-size: 0.6rem; }
    .trend-bar { width: 84%; }
    .trend-text { font-size: 0.56rem; letter-spacing: -0.05em; }
    .trend-text b, .trend-over .trend-text b { font-size: 0.7rem; letter-spacing: -0.06em; }
    .trend-bar .trend-text { bottom: 1px; }
    .trend-over { gap: 2px; padding-bottom: 2px; }
    .trend-dot { width: 1.4rem; height: 1.4rem; font-size: 0.58rem; letter-spacing: -0.08em; border-width: 1.5px; }
    .trend-row { height: 1.25rem; line-height: 1.25rem; font-size: 0.68rem; letter-spacing: -0.04em; }
    .trend-row.t-no { font-size: 0.8rem; }
    .trend-row.t-from { font-size: 0.62rem; }
    .trend-axis .trend-row { padding-right: 3px; font-size: 0.56rem; letter-spacing: -0.06em; }
    .trend-key { gap: 0.3rem 0.8rem; margin-top: 0.5rem; font-size: 0.68rem; }
    .trend-key i { width: 0.9rem; height: 0.75rem; }
    .trend-key .trend-dot { width: 0.9rem; height: 0.9rem; border-width: 1.5px; }
    .trend-aside { font-size: 0.64rem; }
  }
  .fund-bars-detail { max-width: 52rem; max-height: 22rem; overflow: auto; margin: 0 0 0.8rem; }
  @media (max-width: 640px) {
    .fund-bars { padding: 0.7rem 0.25rem; }
    .fund-bars .fund-bars-head, .fund-bars .fund-seg-head, .fund-bars .fund-bars-key, .fund-bars .fund-bars-note { padding: 0 0.3rem; }
    .fund-bars .fund-bars-head b { flex: 1 1 60%; font-size: 1rem; }
    .fund-bars .fund-bars-head span { order: 2; font-size: 0.72rem; }
    .fund-bars .fund-bars-grid { margin-top: 1.3rem; }
    .fund-bars .fund-bars-axis { flex-basis: 1.6rem; }
    .fund-bars .fund-bars-axis .fund-row, .fund-bars .fund-bars-axis .fund-bar-no, .fund-bars .fund-bars-axis .fund-lean { padding-right: 2px; font-size: 0.62rem; letter-spacing: -0.05em; }
    .fund-bars .fund-row { font-size: 0.68rem; height: 1.25rem; line-height: 1.25rem; letter-spacing: -0.05em; }
    .fund-bars .fund-bar-no { font-size: 0.82rem; }
    .fund-bars .fund-row-chg { height: 1.15rem; line-height: 1.15rem; }
    .fund-bars .fund-row-seg { height: 1.35rem; line-height: 1.35rem; }
    .fund-bars .fund-lean { height: 40px; }
    .fund-bars .fund-lean i { left: 16%; right: 16%; }
    .fund-bars .fund-seg-head { font-size: 0.74rem; }
    .fund-bars .fund-bar-track { height: 240px; }
    .fund-bars .fund-bar-col .fund-bar-track { background-image: linear-gradient(#e9ecea, #e9ecea), repeating-linear-gradient(to top, #e9ecea 0 1px, transparent 1px 30px); }
    .fund-bars .fund-bars-axis .fund-bar-track span { right: 3px; font-size: 0.6rem; }
    .fund-bars .fund-bar { width: 86%; }
    .fund-bars .fund-bar-total, .fund-bars .fund-bar-total.out { font-size: 0.66rem; letter-spacing: -0.07em; }
    .fund-bars .fund-bar-col em { font-size: 0.62rem; letter-spacing: -0.07em; }
    .fund-bars .fund-bar-name { display: none; }
    .fund-bars .fund-bars-key { gap: 0.3rem 0.8rem; font-size: 0.7rem; }
    .fund-bars .fund-bars-key .fund-swatch { width: 0.9rem; height: 0.75rem; }
    .fund-bars .fund-bars-note { font-size: 0.68rem; }
  }
  .fund-detail { margin-top: 0.85rem; }
  .fund-detail table { width: 100%; border-collapse: collapse; font-size: 0.78rem; }
  .fund-detail th, .fund-detail td { border-bottom: 1px solid var(--line); padding: 0.3rem 0.35rem; text-align: right; }
  .fund-detail th:first-child, .fund-detail td:first-child { text-align: left; }
  @media (max-width: 640px) {
    table.funds { font-size: 0.78rem; }
    table.funds th, table.funds td { padding: 0.24rem 0.08rem; }
  }
  .fund-wrap.compact { margin: 0 -10px; }
  table.funds.compact {
    width: 100%; max-width: 100%; table-layout: fixed; border: 0;
    font-size: min(15px, 3.9vw); font-variant-numeric: tabular-nums;
  }
  table.funds.compact th, table.funds.compact td {
    width: auto; height: 48px; padding: 3px 0; line-height: 1.25; white-space: nowrap; overflow: hidden;
  }
  table.funds.compact thead th { height: 40px; font-size: min(13px, 3.5vw); }
  table.funds.compact .fund-sort { display: block; min-height: 40px; padding: 0; margin: 0; touch-action: manipulation; }
  table.funds.compact .fund-pair { display: flex; }
  table.funds.compact .fund-pair .fund-sort:first-child { flex: 0 0 30px; }
  table.funds.compact .fund-pair .fund-sort:last-child { flex: 1 1 auto; width: auto; text-align: left; padding-left: 4px; }
  table.funds.compact tbody td.fund-who { text-align: left; padding: 0; }
  table.funds.compact .horse-link {
    display: flex; align-items: center; width: 100%; min-height: 46px; padding: 0; margin: 0;
    color: #1548a0; text-align: left; white-space: normal; line-height: 1.2;
  }
  table.funds.compact .horse-link b { flex: 0 0 28px; text-align: center; color: #5b6675; }
  table.funds.compact .fund-line { display: block; }
  table.funds.compact .fund-line.fly { color: #c05612; font-weight: 800; }
  table.funds.compact .fund-line.back { color: #1e5bb8; font-weight: 800; }
  table.funds.compact .fund-line.pla { font-size: 0.88em; }
  table.funds.compact .fund-tag { font-size: 0.7em; margin-left: 2px; }
  .pool-strip {
    display: flex; flex-wrap: wrap; gap: 0.45rem 0.9rem; margin: 0.35rem 0 0.7rem;
    font-size: 0.82rem; color: var(--muted);
  }
  .pool-strip strong { color: var(--text); font-variant-numeric: tabular-nums; }
  .move-list { display: flex; flex-direction: column; gap: 0.3rem; margin: 0.4rem 0 0.8rem; }
  .move-list button {
    text-align: left; background: transparent; border: 1px solid var(--line); color: var(--text);
    border-radius: 6px; padding: 0.35rem 0.55rem; cursor: pointer; font: inherit; font-size: 0.8rem;
  }
  .move-list button:hover { border-color: var(--focus); }
  tr.ml-focus td { outline: 1px solid var(--focus); }
  .iso-date { display: block; font-size: 0.74rem; color: var(--muted); margin-top: 0.15rem; }
  .offday-link { margin-top: 0.6rem; }
  .index-split { display: grid; gap: 1rem; }
  @media (min-width: 860px) {
    .index-split { grid-template-columns: 1fr 1fr; }
  }
  .returns-tools {
    display: flex; flex-wrap: wrap; gap: 0.65rem 1rem; align-items: end;
    margin: 0.2rem 0 0.7rem;
  }
  .returns-tools select { min-width: 8rem; }
  .returns-tools input[type="date"] {
    font: inherit; border-radius: 6px; border: 1px solid var(--line);
    background: var(--panel); color: var(--text); padding: 0.42rem 0.7rem;
    color-scheme: dark; min-width: 10.5rem; min-height: 2.4rem;
  }
  .returns-tools label.returns-check { flex-direction: row; align-items: center; gap: 0.35rem; align-self: center; }
  .returns-tools .returns-check input { width: auto; margin: 0; }
  tr.returns-baseline td { border-top: 2px solid var(--line, #888); font-weight: 600; }
  .hint.incomplete-note, .incomplete-note { color: var(--warn); }
  .returns-scroll {
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
    max-width: 100%;
  }
  #histReturnsBoard table {
    width: max-content;
    min-width: 100%;
  }
  #histReturnsBoard th:first-child,
  #histReturnsBoard td:first-child {
    text-align: left;
    white-space: nowrap;
  }
  #histReturnsBoard th,
  #histReturnsBoard td {
    white-space: nowrap;
  }
  #statsReturnsBoard table {
    width: max-content;
    min-width: 100%;
  }
  #statsReturnsBoard th:first-child,
  #statsReturnsBoard td:first-child {
    text-align: left;
    white-space: nowrap;
  }
  #statsReturnsBoard th,
  #statsReturnsBoard td {
    white-space: nowrap;
  }
  @media (min-width: 860px) {
    #histReturnsBoard table, #statsReturnsBoard table { width: 100%; font-size: 0.8rem; }
    #histReturnsBoard th, #histReturnsBoard td,
    #statsReturnsBoard th, #statsReturnsBoard td { padding: 0.45rem 0.3rem; }
    #histReturnsBoard th, #statsReturnsBoard th { white-space: normal; font-size: 0.7rem; vertical-align: bottom; }
  }
  .stats-scroll { overflow-x: auto; -webkit-overflow-scrolling: touch; max-width: 100%; }
  .stats-scroll table { width: max-content; min-width: 100%; }
  .stats-scroll th, .stats-scroll td { white-space: nowrap; }
  .chg-up { color: var(--accent); }
  .chg-down { color: var(--bad); }
  .stats-tabs { display: flex; flex-wrap: wrap; gap: 0.35rem; margin: 0.2rem 0 0.7rem; }
  .stats-tabs button {
    background: var(--panel); color: var(--muted); border: 1px solid var(--line);
    font: inherit; font-weight: 600; padding: 0.32rem 0.55rem; font-size: 0.8rem;
    border-radius: 6px; cursor: pointer;
  }
  .stats-tabs button.active {
    background: var(--accent); color: #04140c; border-color: transparent;
  }
  .stats-overview-rows {
    display: flex;
    flex-direction: column;
    gap: 0.38rem;
    padding: 0.45rem;
    border: 1px solid #e4d3a4;
    border-radius: 10px;
    background: #faebd7;
  }
  .stats-overview-row {
    display: grid;
    grid-template-columns: 7.6rem minmax(0, 1fr) auto;
    align-items: center;
    gap: 0.35rem 0.55rem;
    min-height: 2.7rem;
    padding: 0.28rem 0.45rem 0.28rem 0.32rem;
    border-radius: 999px;
    background: #ffebac;
  }
  .stats-overview-label {
    all: unset;
    cursor: pointer;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 2rem;
    padding: 0.28rem 0.5rem;
    border-radius: 999px;
    background: #134086;
    color: #fff;
    font-size: 0.78rem;
    font-weight: 700;
    line-height: 1.25;
    text-align: center;
  }
  .stats-overview-label:hover { background: #1b569f; }
  .stats-overview-picks {
    display: flex;
    flex-wrap: nowrap;
    align-items: center;
    gap: 0.22rem 0.42rem;
    min-width: 0;
  }
  .stats-overview-pick {
    display: inline-flex;
    align-items: center;
    gap: 0.12rem;
    font-variant-numeric: tabular-nums;
    flex: 0 0 auto;
  }
  .stats-overview-pick .horse {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1.85rem;
    height: 1.85rem;
    border-radius: 50%;
    border: 1px solid #ff9d00;
    background: #fff9d9;
    color: #134086;
    font-size: 0.95rem;
    font-weight: 800;
    line-height: 1;
  }
  .stats-overview-pick .chg { font-size: 0.66rem; font-weight: 700; color: #415779; }
  .stats-overview-rows .chg-up { color: #1f8a46; }
  .stats-overview-rows .chg-down { color: #d12b2b; }
  .stats-overview-copy {
    all: unset;
    cursor: pointer;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 3.1rem;
    min-height: 1.7rem;
    padding: 0.18rem 0.48rem;
    border-radius: 999px;
    border: 1px solid #134086;
    background: #fff9d9;
    color: #134086;
    font-size: 0.72rem;
    font-weight: 700;
    line-height: 1;
    white-space: nowrap;
  }
  .stats-overview-copy:hover { background: #fff; }
  .stats-overview-copy.copied {
    border-color: #1f8a46;
    color: #1f8a46;
  }
  .ver-card {
    border: 1px solid var(--line); border-radius: 8px;
    background: rgba(26,34,44,0.72); padding: 0.8rem 0.9rem; margin: 0 0 0.7rem;
  }
  .ver-card.current { border-color: var(--accent); }
  .ver-card.pending { border-color: #5a4a22; }
  .ver-card h2, .ver-card h3 { margin: 0.15rem 0 0.35rem; font-size: 1rem; font-weight: 650; }
  .ver-card p { margin: 0.25rem 0; }
  .ver-card ul { margin: 0.35rem 0 0; padding-left: 1.15rem; color: var(--text); }
  .ver-card li { margin: 0.15rem 0; }
  .ver-meta { color: var(--muted); font-size: 0.8rem; margin: 0; }
  .ver-card.pending .ver-meta { color: var(--warn); }
  .help-q {
    display: inline-flex; align-items: center; justify-content: center;
    width: 1.15rem; height: 1.15rem; margin-left: 0.35rem; padding: 0;
    border-radius: 50%; border: 1px solid var(--line); background: transparent;
    color: var(--muted); font: inherit; font-size: 0.72rem; font-weight: 700;
    line-height: 1; cursor: pointer; vertical-align: middle;
  }
  .help-q:hover, .help-q[aria-expanded="true"] {
    color: var(--text); border-color: var(--accent);
  }
  h1 .help-q, h2 .help-q, h3 .help-q { margin-left: 0.4rem; }
  .help-body[hidden] { display: none !important; }
  .interval-rail {
    position: relative; margin: 0.15rem 0 0.7rem; padding: 0 0.15rem 0.15rem;
    overflow-x: auto; -webkit-overflow-scrolling: touch;
  }
  .interval-rail-inner { position: relative; width: 100%; min-width: 62rem; height: 4.55rem; }
  .interval-rail-track {
    position: absolute; left: 1.15rem; right: 1.15rem; top: 2.85rem;
    height: 6px; border-radius: 999px; background: #3a4552;
  }
  .interval-rail-fill {
    position: absolute; left: 0; top: 0; bottom: 0; width: 0;
    border-radius: 999px; background: #e08a3c;
  }
  .interval-node {
    position: absolute; top: 0; transform: translateX(-50%);
    width: 4.6rem; padding: 0; border: 0; background: transparent;
    color: var(--muted); cursor: pointer; font: inherit;
  }
  .interval-node .interval-node-label {
    display: block; font-size: 0.62rem; line-height: 1.15; min-height: 2.35rem;
    white-space: normal;
  }
  .interval-node.start .interval-node-label { font-size: 0.62rem; white-space: normal; }
  .interval-node .interval-node-dot {
    display: block; width: 0.62rem; height: 0.62rem; margin: 0.28rem auto 0;
    border-radius: 50%; background: #d7dee6; box-shadow: 0 0 0 2px #1a222c;
  }
  .interval-node.passed { color: #e8eef4; }
  .interval-node.passed .interval-node-dot { background: #e08a3c; }
  .interval-node.on { color: #e08a3c; font-weight: 700; }
  .interval-node.on .interval-node-dot {
    width: 0.95rem; height: 0.95rem; margin-top: 0.12rem;
    background: #fff; box-shadow: 0 0 0 3px #e08a3c;
  }
  .interval-node:disabled { opacity: 0.35; cursor: default; }
  .section-tabs {
    display: flex; flex-wrap: wrap; gap: 0.35rem; align-items: center;
    margin: 0 0 0.85rem;
  }
  #liveSectionTabs, #histSectionTabs {
    display: flex; flex-wrap: nowrap; align-items: stretch; gap: 0;
    overflow-x: auto; -webkit-overflow-scrolling: touch;
    width: fit-content; max-width: 100%;
    margin: 0 0 0.85rem; padding: 0.18rem;
    border-radius: 999px; background: #243140;
  }
  #liveSectionTabs button, #histSectionTabs button {
    flex: 0 0 auto; border: 0; border-radius: 999px;
    background: transparent; color: #c5d0dc;
    padding: 0.38rem 0.78rem; white-space: nowrap;
  }
  #liveSectionTabs button.active, #histSectionTabs button.active {
    background: #15202b; color: #fff; border-color: transparent;
  }
  #liveSectionTabs .section-more,
  #liveSectionTabs .section-more-menu,
  #histSectionTabs .section-more,
  #histSectionTabs .section-more-menu { display: none !important; }
  #liveSectionTabs button[data-more-item="1"],
  #histSectionTabs button[data-more-item="1"] { display: inline-flex; }
  .section-tabs button {
    font: inherit; border-radius: 6px; border: 1px solid var(--line);
    background: var(--panel); color: var(--muted); padding: 0.38rem 0.7rem;
    cursor: pointer; font-weight: 600; font-size: 0.82rem;
  }
  .section-tabs button.active {
    background: var(--accent); color: #04140c; border-color: transparent;
  }
  .section-more { display: none; }
  .section-more-menu {
    display: none; flex-wrap: wrap; gap: 0.35rem; width: 100%;
  }
  .section-tabs.more-open .section-more-menu { display: flex; }
  .live-overview-rows { display: flex; flex-direction: column; gap: 0.4rem; }
  .live-overview-row {
    display: grid; grid-template-columns: 8.4rem minmax(0, 1fr) auto;
    gap: 0.35rem 0.55rem; align-items: center;
    padding: 0.4rem 0.5rem; border: 1px solid var(--line); border-radius: 8px;
    background: rgba(26,34,44,0.72);
  }
  .live-overview-copy {
    all: unset; cursor: pointer; box-sizing: border-box;
    display: inline-flex; align-items: center; justify-content: center;
    min-width: 3.1rem; min-height: 1.7rem; padding: 0.18rem 0.48rem;
    border-radius: 999px; border: 1px solid var(--line);
    background: var(--panel); color: var(--text);
    font-size: 0.72rem; font-weight: 700; line-height: 1; white-space: nowrap;
  }
  .live-overview-copy:hover { border-color: var(--accent); }
  .live-overview-copy.copied { border-color: #1f8a46; color: #8fd4a8; }
  .live-overview-label {
    all: unset; cursor: pointer; box-sizing: border-box;
    display: flex; align-items: center; justify-content: center;
    min-height: 2rem; padding: 0.25rem 0.4rem; border-radius: 6px;
    background: var(--panel); color: var(--text); border: 1px solid var(--line);
    font-size: 0.76rem; font-weight: 700; text-align: center; line-height: 1.25;
  }
  .live-overview-picks { display: flex; flex-wrap: nowrap; gap: 0.22rem 0.4rem; min-width: 0; }
  .live-overview-pick {
    display: inline-flex; align-items: baseline; gap: 0.22rem;
    font-variant-numeric: tabular-nums;
  }
  .live-overview-pick .horse {
    display: inline-flex; align-items: center; justify-content: center;
    width: 1.55rem; height: 1.55rem; border-radius: 50%;
    border: 1px solid var(--accent); color: var(--text); font-weight: 700; font-size: 0.82rem;
  }
  .live-overview-pick .horse.heat-hot { background: #c45c5c; border-color: #e08a8a; color: #fff; }
  .live-overview-pick .horse.heat-mid { background: #c9a227; border-color: #e0c56a; color: #1a1404; }
  .live-overview-pick .horse.heat-cold { background: #3d6f99; border-color: #7eabd0; color: #fff; }
  .live-overview-legend {
    display: flex; flex-wrap: wrap; gap: 0.35rem 0.7rem; align-items: center;
    margin: 0 0 0.55rem; color: var(--muted); font-size: 0.74rem;
  }
  .live-overview-legend i {
    display: inline-block; width: 0.7rem; height: 0.7rem; border-radius: 50%;
    margin-right: 0.22rem; vertical-align: -0.05rem;
  }
  .live-overview-legend .heat-hot { background: #c45c5c; }
  .live-overview-legend .heat-mid { background: #c9a227; }
  .live-overview-legend .heat-cold { background: #3d6f99; }
  .live-overview-pick .num { color: var(--muted); font-size: 0.74rem; }
  .live-overview-pick .chg { font-size: 0.68rem; font-weight: 700; }
  .live-overview-row .empty { padding: 0.15rem 0; margin: 0; }
  @media (max-width: 640px) {
    .live-overview-row { grid-template-columns: minmax(0, 1fr) auto; }
    .live-overview-label { justify-content: flex-start; }
    .live-overview-copy { grid-column: 2; grid-row: 1; }
    .live-overview-picks, .live-overview-row .empty { grid-column: 1 / -1; }
    .live-overview-picks { gap: 0.12rem 0.22rem; }
    .live-overview-pick { gap: 0.12rem; }
    .live-overview-pick .horse { width: 1.28rem; height: 1.28rem; font-size: 0.72rem; }
    .live-overview-pick .num { font-size: 0.66rem; }
    .live-overview-copy { min-width: 2.6rem; font-size: 0.62rem; padding: 0.14rem 0.32rem; }
  }
  #histRaceChrome[hidden],
  [data-section-tab][hidden] { display: none !important; }
  @media (max-width: 640px) {
    .section-more { display: inline-flex; }
    .section-tabs button[data-more-item="1"]:not(.active) { display: none; }
    .section-tabs.more-open .section-more-menu button[data-more-item="1"] { display: inline-flex; }
  }
  @media (max-width: 420px) {
    .interval-rail-inner { height: 4.75rem; min-width: 58rem; }
    .interval-node { width: 4.2rem; }
    .interval-node.start { width: 3.4rem; }
    .interval-node .interval-node-label { font-size: 0.56rem; }
    .interval-node.start .interval-node-label { font-size: 0.52rem; }
    .ver-card { padding: 0.7rem 0.75rem; }
    .stats-overview-rows { padding: 0.32rem; gap: 0.28rem; }
    .stats-overview-row {
      grid-template-columns: 5.35rem minmax(0, 1fr) auto;
      padding: 0.22rem 0.28rem;
      min-height: 2.35rem;
      gap: 0.22rem 0.28rem;
    }
    .stats-overview-label { font-size: 0.66rem; padding: 0.2rem 0.22rem; }
    .stats-overview-picks { gap: 0.12rem 0.18rem; }
    .stats-overview-pick .horse { width: 1.42rem; height: 1.42rem; font-size: 0.78rem; }
    .stats-overview-pick .chg { font-size: 0.58rem; }
    .stats-overview-copy { min-width: 2.6rem; font-size: 0.62rem; padding: 0.14rem 0.32rem; }
  }
</style>
</head>
<body>
<main>
  <div class="top">
    <div>
      <h1>臨場節點資金排名</h1>
      <p class="sub">最近一段滾動時間窗內的全彩池流入排名。孖寶獨立，不計入；有組合賠率時再加連贏和位置Q。池子和賠率都沒變時保留上一輪排序。封盤後停在封盤前最後一段時間窗。節點回放封盤前從最新快照前 30 分鐘到封盤，封盤後從封盤前 30 分鐘到封盤</p>
    </div>
    <nav class="page-nav" id="pageNav" aria-label="頁面">
      <button type="button" data-page="live" class="active">臨場</button>
      <button type="button" data-page="history">歷史</button>
      <button type="button" data-page="stats">統計</button>
      <button type="button" data-page="ops">運維</button>
      <button type="button" data-page="versions">版本</button>
    </nav>
  </div>

  <section class="view" id="view-live">
    <div id="banner" class="banner"></div>
    <div id="dataDelay" class="data-delay" role="status" hidden></div>
    <div class="scene-nav" id="sceneNav" aria-label="場次"></div>
    <div class="race-card" id="liveRaceCard" aria-label="本場資料"></div>
    <details class="header-pool" id="livePoolFold">
      <summary>彩池與區間數字</summary>
      <div class="meta" id="liveTune" aria-label="視窗與刷新狀態"></div>
      <div class="pool-strip" id="livePoolStrip" aria-label="彩池總額"></div>
      <div class="meta" id="meta"></div>
    </details>
    <div class="flags" id="flags"></div>
    <nav class="section-tabs" id="liveSectionTabs" aria-label="臨場分頁"></nav>
    <section class="panel" id="liveOverviewPanel" data-section-tab="overview">
      <h2>總覽</h2>
      <p class="hint help">顯示各指數目前靠前的馬號和數字。時間窗跟著目前刷新，直至<strong>封盤</strong>。規則：每個指數只列目前靠前的馬，完整排名留在該指數分頁；點指數名稱可打開該分頁。馬號按獨贏熱度上色：熱是獨贏賠率 ≤5，中是 ≤12，其餘為冷。金額以萬顯示；落飛和位置追趕以點顯示，1 點＝1%。</p>
      <div class="cp-meta" id="liveOverviewMeta"></div>
      <p class="live-overview-legend" id="liveOverviewLegend">馬號由熱到冷：<span><i class="heat-hot"></i>熱 ≤5</span><span><i class="heat-mid"></i>中 ≤12</span><span><i class="heat-cold"></i>冷</span></p>
      <div id="liveOverview"><p class="empty">載入中…</p></div>
      <h2>異動列</h2>
      <p class="hint help">顯示最近的資金和賠率異動，不是排名。時間窗是已記錄的突發和大額流入，加上<strong>最近一次有變動的相鄰幀</strong>裡獨贏落飛或回飛的馬，直至<strong>封盤</strong>。規則：先列最新的突發和大額紀錄，再補上同一間隔裡尚未列出、且獨贏落飛或回飛的馬。門檻沿用突發流入指數的絕對金額。點一筆會跳到該馬在資金表的位置。</p>
      <div class="move-list" id="liveMoveList"><p class="empty">尚無異動</p></div>
      <p class="offday-link" id="offdayHistoryLink" hidden><button type="button" class="action" id="offdayHistoryBtn">查看最近已存賽日</button></p>
    </section>
    <section class="panel" id="moneyListPanel" data-section-tab="money" hidden>
      <h2>資金表（展示）</h2>
      <p class="hint help">顯示每匹馬的<strong>資金趨向指數</strong>，只作展示，不計入綜合指數。棒身是目前獨贏和位置的基礎資金份額，獨贏權重 0.6、位置權重 0.4；棒頂是持續超額流入。時間窗：開跑前 30 分鐘之前只顯示基礎分；其後趨向由開跑前 30 分鐘起計，<strong>封盤</strong>後改由封盤時間倒數。有馬退出或變動時，趨向改由變動後起計。已過表定開跑而尚未封盤時，圓圈改由目前這一幀往回算。規則：分數＝基礎分＋趨向分，最高 100。趨向分 20 以上標綠色。連贏或位置Q 份額比起點升 25% 以上，標 Q 或 QP。白圈是開跑前或封盤前 5 分鐘起指數升 5 分以上，紅圈是 2 分鐘起升 5 分以上；同時符合時只顯示紅圈。柱子按當時獨贏賠率由熱到冷排列，不是按分數排名。點柱子可看該馬資金表詳情。</p>
      <p class="hint help">顯示每匹馬一行的<strong>資金表</strong>，包括馬名，只作展示，不進入正式綜合指數，也不改突發正式計分。時間窗是目前累計投注額，直至<strong>封盤</strong>。時間軸可選 T30、T15、T10、T5、T3、T2、T1、封盤；封盤後節點由封盤時間倒數，封盤前由表定開跑時間倒數，未到達的節點不能按。左右箭頭每次移動一幀有變化的快照，只顯示該刻已累計的投注額和分數，對照欄和標記跟著該時刻更新。規則：分數由各分類估算持份換算，1萬＝0.1分。個位數顯示一位小數，兩位數或以上四捨五入。熱錢是該馬獨贏、位置、連贏、位置Q 估算投注額直接加總後再換算。孖寶先不加。孖寶上、孖寶下欄留空。連贏和位置Q 沒有組合賠率時這兩類不加，也不顯示每匹馬拆分。列表另顯示獨贏賠率3' 和熱錢3'。開跑前 5 分鐘以前，對照取不晚於 3 分鐘前的最後一幀；開跑前 5 分鐘起，對照取不晚於 30 秒前的最後一幀。沒有可對照幀時顯示「—」。獨贏、位置賠率以對照幀比較：上三角：落飛，下三角：回飛，「-」：持平。熱錢和各資金類別以這一段對照判斷，持平或下降不標。3 分鐘窗升幅至少 20% 且增加金額達到該時段現行絕對門檻，標異常；升幅至少 80% 且金額達標，標非常異常。30 秒窗升幅至少 30% 且金額達標標異常；升幅至少 80% 且金額達標標非常異常。對照間隔超過 12 分鐘不標。達到時數字用深紅粗體，綠色：異常，棕色：非常異常。正式突發流入指數和突發次數仍用現行絕對金額。突發流入指數前 6 補上突發次數。表上方可多選綜合指數、落飛指數及其他指數，每個選中的指數各列一排前 6，不計入分類分數。指數卡上的六項入圍率是該指數在 T-5 的歷史命中情況，只作對照。預設按熱錢由高至低，可點欄名改排。點馬號可看該馬分類分數和賠率。沒有資料就留空。</p>
      <div class="cp-meta" id="moneyListMeta"></div>
      <div id="moneyListBoard"><p class="empty">載入中…</p></div>
      <div class="fund-detail" id="fundHorseDetail" hidden></div>
    </section>
    <section class="panel" id="intervalTopPanel" data-section-tab="interval" hidden>
      <h2>區間資金指數</h2>
      <p class="hint help">顯示<strong>最近一段滾動時間窗</strong>內每一匹有可用賠率的馬的全彩池流入（獨贏＋位置，有組合賠率時加連贏和位置Q）、ΔWIN、ΔPLA，包括零與負流入。缺少組合賠率時合計仍是獨贏＋位置。孖寶獨立，不計入。時間窗以最新一幀為終點，每次更新都重算：T-120 前 20 分鐘，T-120 至 T-30 10 分鐘，T-30 至 T-5 1 分鐘，T-5 起 30 秒。新快照若池子和賠率都沒變，排序保持上一輪。<strong>封盤</strong>後停在封盤前最後一段時間窗。時間軸可回看當時的資金棒形圖、區間資金和累計名次，未封盤場次也可回看。棒形圖只作展示：柱子按當時獨贏賠率由熱到冷排列，每柱分成 T30 前累計、T30 後累計和本次流入；本次流入沿用資金表對照窗，開跑前 5 分鐘以前 3 分鐘，之後 30 秒，與 T30 重疊的部分只算在本次流入。下方另列上一個節點到目前這一幀的流入、佔比和傾向。排名規則：按該時間窗<strong>全彩池流入</strong>合計由大到小，名次 1 在最上。流入是時間窗兩端相減；彩池增加而某馬差額為負時，該馬計 0，正差額按比例分配彩池增量。賠率動向中，落飛是獨贏賠率下跌，回飛是獨贏賠率上升。頁上可改看合併、獨贏、位置、連贏或 QP；各彩池只計該池，只作展示，不計入綜合指數。獨贏只計獨贏池，不含孖寶。</p>
      <div class="cp-meta" id="liveIntervalMeta"></div>
      <div id="board"><p class="empty">載入中…</p></div>
      <div class="interval-cum" id="intervalCum">
        <h3>累計名次指數<span id="intervalCumTitle"></span></h3>
        <p class="hint help">顯示各馬<strong>累計名次指數</strong>，參考用，不取代區間資金指數。時間窗由<strong>基準幀</strong>起，到<strong>封盤</strong>為止，按固定時間格計分：T-120 前每 5 分鐘，T-120 至 T-30 每 2 分鐘，T-30 至封盤每 30 秒。只計已結束的格子，封盤時補上最後一格；各彩池和賠率都沒變的格子不計分；缺少組合賠率的格子仍按獨贏＋位置。孖寶獨立，不計入。排名規則：每一格按<strong>全彩池流入</strong>（獨贏＋位置，有組合賠率時加連贏和位置Q）排全場名次，第 1 名 8 分直到第 8 名 1 分，第 9 名及之後 0 分，再把各格分數加總；分數高的在前。金額相同時馬號小的排前，名次不並列。已沒有獨贏賠率的馬不列出。封盤後榜凍結在封盤時的累計。「T-30 後」一欄只計預定開跑前 30 分鐘之後的分數，僅供參考，正式名次仍按全日累計。各彩池分頁只計該池，算法相同，不計入綜合指數。</p>
        <div class="cp-meta" id="intervalCumMeta"></div>
        <div id="intervalCumBoard"><p class="empty">載入中…</p></div>
      </div>
    </section>
    <section class="panel" id="indexShortenPanel" data-section-tab="shorten" hidden>
      <h2>落飛指數（參考）</h2>
      <p class="hint help">顯示各馬相對<strong>基準幀</strong>的落飛分數，參考用，不取代區間資金指數。時間窗由基準幀累計到當下；<strong>封盤</strong>後凍結在封盤節點。基準是獨贏池和位置池都達到 $20 萬、且沒有 999 賠率的第一幀；未達門檻前暫不計分，到 T-30 仍未達到時改用 T-30 那一幀。排名規則：比值＝現在獨贏／基準獨贏，只留兩幀獨贏都大於 1 且小於 999 的馬；分數＝1－比值。現在獨贏低於基準（落飛）才得正分，落飛越多分越高。等於基準得 0 分，不入正分榜，可列在表底，不給名次。高於基準（回飛）按幅度扣分，分數為負。中間某一段回飛，只要現在仍低於基準，累計仍算落飛。按分數由高到低，同分馬號小的在前。前 6 只標正分馬。統計的累計分數等於封盤時相對基準的分數，不加總各次抽幀。正分前 6 次數按固定時間格抽幀計算。0 分馬留在統計表底，不給名次。歷史命中率見歷史頁和統計頁的模擬投注。</p>
      <div class="cp-meta" id="indexShortenMeta"></div>
      <div class="index-split">
        <div id="indexShortenBoard"><p class="empty">載入中…</p></div>
        <div id="indexShortenStats"><p class="empty">載入中…</p></div>
      </div>
    </section>
    <section class="panel" id="indexGapPanel" data-section-tab="gap" hidden>
      <h2>位置追趕指數（參考）</h2>
      <p class="hint help">顯示各馬相對<strong>基準幀</strong>的位置占比與獨贏占比差距，參考用，不取代區間資金指數。時間窗由基準幀累計到當下；<strong>封盤</strong>後凍結在封盤節點。基準是獨贏池和位置池都達到 $20 萬、且沒有 999 賠率的第一幀；未達門檻前暫不計分，到 T-30 仍未達到時改用 T-30 那一幀。排名規則：兩幀各自用 1／賠率正規化出獨贏占比和位置占比，賠率小於或等於 1 或達到 999 的不進占比；累計差距＝位置占比－獨贏占比。分數只在累計差距比基準擴大時給出，等於擴大的幅度。不變或縮小都是 0 分，不扣分、不入正分榜，可列在表底，不給名次。按分數由高到低，同分馬號小的在前。前 6 只標正分馬。統計的累計分數等於封盤時相對基準的分數，不加總各次抽幀。正分前 6 次數按固定時間格抽幀計算。0 分馬留在統計表底，不給名次。歷史命中率見歷史頁和統計頁的模擬投注。</p>
      <div class="cp-meta" id="indexGapMeta"></div>
      <div class="index-split">
        <div id="indexGapBoard"><p class="empty">載入中…</p></div>
        <div id="indexGapStats"><p class="empty">載入中…</p></div>
      </div>
    </section>
    <section class="panel" id="rankCurvePanel" data-section-tab="rankcurve" hidden>
      <h2>區間排名曲線</h2>
      <p class="hint help">顯示各馬在檢查點節點上的<strong>區間名次</strong>。時間窗封盤前是最新快照前 30 分鐘至目前，封盤後是封盤前 30 分鐘至<strong>封盤</strong>。規則：橫軸是節點，縱軸是該區間名次且第 1 名在頂；點上金額是該區間合計，單位萬，用來分辨名次跳動是否只是很少錢。預設只畫此圖旁邊排名的前 6 匹，可點選要顯示的馬。排名表仍列出全場。節點重播可回看某一節點的區間排名。</p>
      <div class="curve-tools">
        <label class="inline"><input type="checkbox" id="nodeReplayMode"/> 節點重播</label>
        <label class="inline">節點
          <input type="range" id="nodeReplayScrub" min="0" max="8" value="0" disabled/>
        </label>
        <span id="nodeReplayLabel" class="hint"></span>
      </div>
      <div class="rank-picks" id="rankCurvePicks" aria-label="曲線顯示馬匹"></div>
      <canvas id="rankCurveCanvas" width="900" height="260"></canvas>
      <div class="legend" id="rankCurveLegend"></div>
      <div id="nodeReplayBoard"></div>
    </section>
    <section class="panel" id="checkpointPanel" data-section-tab="checkpoint" hidden>
      <h2>檢查點區間資金／排名</h2>
      <p class="hint help">顯示所選檢查點<strong>該區間</strong>的每馬全彩池流入（獨贏＋位置，有組合賠率時加連贏和位置Q）、ΔWIN、ΔPLA。孖寶獨立，不計入。時間窗是上一節點到該節點；最新快照前 30 分鐘從晚窗起點起算，預設約開跑前 45 分鐘。封盤前，按鈕寫最新快照前 N 分鐘，會隨最新快照移動；封盤後固定為封盤前 N 分鐘。排名規則：只按該區間<strong>全彩池流入</strong>由大到小，列出全場有可用賠率的馬。累計金額只作參考，不是排序依據。金額單位：萬。</p>
      <div class="cp-tabs" id="cpTabs"></div>
      <div class="cp-meta" id="cpMeta"></div>
      <div id="cpBoard"><p class="empty">載入中…</p></div>
    </section>
    <section class="panel" id="cumRefPanel" data-section-tab="cum" hidden>
      <h2>累計資金參考</h2>
      <p class="hint help">顯示由晚窗起點累積到所選檢查點的累計全彩池流入（獨贏＋位置，有組合賠率時加連贏和位置Q）。孖寶獨立，不計入。只作參考，不是臨場主排名。時間窗是晚窗起點到所選節點。封盤前按鈕寫最新快照前 N 分鐘，封盤後寫封盤前 N 分鐘；尚未封盤時錨點是目前最後一幀。排名規則：按累計合計由大到小，列出全場有可用賠率的馬。</p>
      <div class="cp-tabs" id="cumCpTabs"></div>
      <div class="cp-meta" id="cumCpMeta"></div>
      <div id="cumCpBoard"></div>
    </section>
    <section class="panel" id="curvePanel" data-section-tab="curve" hidden>
      <h2>臨場累積流入曲線（參考）</h2>
      <p class="hint help">顯示各馬由晚窗起點累積的 <strong>ΔWIN 實線</strong>與 <strong>ΔPLA 虛線</strong>。這是累計金額曲線，不是區間排名曲線。時間窗預設約開跑前 <strong>45 分鐘</strong>到目前或<strong>封盤</strong>；尚未封盤時錨點是最後一幀。選馬規則：該窗結束時累計 ΔWIN＋ΔPLA 合計最高的前幾匹（預設 6 匹）。封盤後可重播。</p>
      <div class="curve-tools">
        <label class="inline"><input type="checkbox" id="replayMode"/> 重播</label>
        <label class="inline">時間軸
          <input type="range" id="replayScrub" min="0" max="0" value="0" disabled/>
        </label>
        <span id="replayTime" class="hint"></span>
      </div>
      <canvas id="curveCanvas" width="900" height="220"></canvas>
      <div class="legend" id="curveLegend"></div>
      <div id="replayBoard"></div>
    </section>
    <section class="panel" id="countPanel" data-section-tab="burst" hidden>
      <h2>突發流入指數（參考）</h2>
      <p class="hint help">參考用。顯示每匹馬的<strong>突發流入指數</strong>、大額流入次數、大額金額，以及最新獨贏／位置賠率。時間窗由<strong>基準幀到現在，直至封盤</strong>，按與累計名次指數相同的固定時間格計算。排名規則：按<strong>突發次數</strong>由多到少，次數相同則大額次數較多者在前；不是累積金額，也不是區間主排名。突發指一個固定時間格內該馬全彩池流入（獨贏＋位置，有組合賠率時加連贏和位置Q）達到該時段的金額門檻。孖寶獨立，不計入。每格門檻：T-120 前每 5 分鐘 $100,000；T-120 至 T-30 每 2 分鐘 $100,000；T-30 至 T-5 每 30 秒 $40,000；T-5 至 T-3 每 30 秒 $60,000；T-3 至封盤每 30 秒 $675,000。同一格超過該門檻 4 倍，另記大額流入，並顯示該筆大額金額。已沒有獨贏賠率的馬不列出。</p>
      <div id="countBoard"><p class="empty">載入中…</p></div>
    </section>
    <section class="panel" id="liveAnomalyPanel" data-section-tab="anomaly" hidden>
      <h2>即時流入異常（參考）</h2>
      <p class="hint help">參考用。顯示<strong>最新一個固定時間格</strong>剛達到突發金額門檻的馬，並列出時間、ΔWIN、ΔPLA、連贏和位置Q、合計，以及是否大額流入、獨贏賠率有沒有落飛。時間窗只看最新一個已結束的時間格，直至<strong>封盤</strong>。合計是全彩池流入：獨贏＋位置，有組合賠率時加連贏和位置Q；缺少組合賠率時合計仍是獨贏＋位置。孖寶獨立，不計入。達標條件與突發流入指數相同。排名規則：按該格<strong>合計金額</strong>由大至小，金額相同時再按馬號。最新一段不再達標就會下榜。</p>
      <div id="liveAnomalyBoard"><p class="empty">載入中…</p></div>
    </section>
    <section class="panel" id="consensusPanel" data-section-tab="consensus" hidden>
      <h2>綜合指數</h2>
      <p class="hint help">顯示六種排序加權後的<strong>綜合指數</strong>。時間窗跟著目前刷新：區間資金指數用最近一次有變動的相鄰間隔，其餘指數用各自的累計窗，直至<strong>封盤</strong>。排名規則：各指數第 1 名 6 分直到第 6 名 1 分，再按權重加總（區間資金指數 30、累計名次指數 15、落飛指數 20、位置追趕指數 20、累計資金參考 10、突發流入指數 5）；綜合分高的在前，只列最高的 6 匹。綜合指數名次按分數排列，市場熱門名次按當時獨贏賠率由熱到冷排列。</p>
      <div id="consensusBoard"><p class="empty">載入中…</p></div>
    </section>
  </section>

  <section class="view" id="view-history" hidden>
    <p class="hint" id="histHint">保留約 15 個賽馬日的曲線與數字</p>
    <nav class="section-tabs" id="histSectionTabs" aria-label="歷史分頁"></nav>
    <section class="panel" id="histReturnsPanel" data-section-tab="returns">
      <h2>模擬投注回報</h2>
      <p class="hint" id="histReturnsHint">獨立歷史列表，不寫進即時排行。可揀選日期期間。結果以該期間的累計回報和累計回報率為主。累計回報率＝期間內淨回報合計／成本合計。未中成本照扣，可以是負數。落注名單用該場封盤時凍結的排名。取不到的場次標成未結算。歷史列表讀已存結算。</p>
      <div class="returns-tools">
        <label>彩池
          <select id="histReturnsPool">
            <option value="WIN" selected>獨贏</option>
            <option value="PLACE">位置</option>
            <option value="QUINELLA">連贏</option>
            <option value="QUINELLA PLACE">位置Q</option>
          </select>
        </label>
        <label>檢查點
          <select id="histReturnsCheckpoint">
            <option value="" selected>封盤（最後一幀）</option>
            <option value="T-30">T-30</option>
            <option value="T-15">T-15</option>
            <option value="T-10">T-10</option>
            <option value="T-5">T-5</option>
            <option value="T-4">T-4</option>
            <option value="T-3">T-3</option>
            <option value="T-2">T-2</option>
            <option value="T-1">T-1</option>
            <option value="SEALED">封盤（前1分鐘）</option>
          </select>
        </label>
        <label>開始日期
          <input type="date" id="histReturnsFrom"/>
          <span class="iso-date" id="histReturnsFromIso"></span>
        </label>
        <label>結束日期
          <input type="date" id="histReturnsTo"/>
          <span class="iso-date" id="histReturnsToIso"></span>
        </label>
        <label class="returns-check"><input type="checkbox" id="histReturnsCurrentOnly"/> 只看目前計分版本</label>
        <label class="returns-check"><input type="checkbox" id="histReturnsExcludeIncomplete"/> 排除資料不完整</label>
      </div>
      <div class="meta" id="histReturnsMeta"></div>
      <div id="histReturnsBoard"><p class="empty">載入模擬投注回報…</p></div>
      <div id="histReturnsUnsettled"></div>
    </section>
    <div id="histRaceChrome" hidden>
      <div class="day-nav" id="dayNav"></div>
      <div class="scene-nav" id="histSceneNav"></div>
      <div class="race-card" id="histRaceCard" aria-label="本場資料"></div>
      <details class="header-pool" id="histPoolFold">
        <summary>彩池與區間數字</summary>
        <div class="meta" id="histMeta"></div>
        <div class="pool-strip" id="histPoolStrip" aria-label="歷史彩池總額"></div>
      </details>
    </div>
    <section class="panel" id="histMoneyListPanel" data-section-tab="money" hidden>
      <h2>資金表（展示）</h2>
      <p class="hint">資金趨向指數與臨場相同：只作展示，不計入綜合指數。封盤後由封盤時間倒數，趨向由封盤前 30 分鐘起計。柱子按當時獨贏賠率由熱到冷排列。分數＝基礎分＋趨向分，最高 100。</p>
      <p class="hint">與臨場同一張展示表，按所選賽日和場次讀已存資料。每匹馬一行，並顯示馬名。沒有資料就留空。分數按 1萬＝0.1分 換算。連贏和位置Q 沒有組合賠率時不顯示每匹馬拆分。孖寶上、孖寶下欄留空。列表只多顯示獨贏「賠率3'」和「熱錢3'」。開跑前 5 分鐘以前對照 3 分鐘前，開跑前 5 分鐘起對照 30 秒前。落飛用上三角，回飛用下三角，持平用「-」。異常與非常異常按這段對照的升幅和現行絕對金額判斷。持平或下降不標。3 分鐘窗升幅至少 20% 標異常、至少 80% 標非常異常；30 秒窗升幅至少 30% 標異常、至少 80% 標非常異常。正式突發次數不變。切換時間軸時，對照欄和標記跟著該時刻更新。突發流入指數前 6 補上突發次數。表上方可多選指數，每個選中的指數各列一排前 6。預設按熱錢由高至低，可點欄名改排。時間軸可選 T30、T15、T10、T5、T3、T2、T1、封盤（由封盤時間倒數），左右箭頭每次移動一幀有變化的快照，顯示該刻已累計的投注額和分數。點馬號可看該馬分類分數和賠率。正式綜合指數和突發正式計分不變。</p>
      <div class="cp-meta" id="histMoneyListMeta"></div>
      <div id="histMoneyListBoard"><p class="empty">選擇賽馬日與場次</p></div>
      <div class="fund-detail" id="histFundHorseDetail" hidden></div>
    </section>
    <section class="panel" id="histCandlePanel" data-section-tab="candles" hidden>
      <h2>資金陰陽燭</h2>
      <p class="hint help">顯示所選馬在各彩池的<strong>資金陰陽燭</strong>，只作參考，不是正式指數。時間窗是 30 秒一格，由基準幀到<strong>封盤</strong>。保留窗口內的賽日讀已存燭圖，打開頁面不重算；更早且已壓縮的賽日從壓縮快照重畫陰陽燭和節點。沒有壓縮快照時會寫明，不補造。規則：每根燭是該馬在這一格的資金流入，相對該彩池同一格流入的百分比。百分比只表示集中程度。該馬流入為負時，百分比為負。百分比可以超過 100%，例如其他馬這一格流入為負。彩池流入低於現行突發門檻時留空；該馬絕對流入未達門檻標普通流入，達到門檻才標突發，超過 4 倍標大額。各彩池分開：獨贏、位置、孖寶上、孖寶下。孖寶參照該場獨贏賠率拆分，不是真實投注佔比。連贏和位置Q 沒有組合賠率時只顯示彩池總額。綜合燭先把獨贏、位置、本場孖寶，以及有組合賠率時的連贏、位置Q 半份加總，再除以這些彩池的合計流入，不是把各彩池百分比平均。孖寶下不併入綜合。沒有組合賠率時，綜合只含獨贏、位置和本場孖寶，並說明缺少連贏、位置Q；這兩個彩池總額不計入分母。缺幀標出，不補造高低。燭身同一顏色。收市高於開市畫空心，收市低於開市畫實心。影線是高和低。圖上有時間刻度，點一格可看該格時間、開高低收和流入。窄螢幕可左右滑動看完整時間。金額單位：萬。</p>
      <div class="candle-tools" id="histCandlePools" aria-label="燭圖彩池"></div>
      <div class="rank-picks" id="histCandleHorses" aria-label="燭圖馬匹"></div>
      <p class="candle-banner" id="histCandleBanner" hidden></p>
      <div class="cp-meta" id="histCandleMeta"></div>
      <div class="candle-scroll" id="histCandleScroll">
        <canvas id="histCandleCanvas" width="900" height="280"></canvas>
      </div>
      <div class="legend" id="histCandleLegend"></div>
      <div class="candle-readout" id="histCandleReadout"></div>
    </section>
    <section class="panel" id="histRankCurvePanel" data-section-tab="rankcurve" hidden>
      <h2>歷史區間排名曲線</h2>
      <p class="hint">點時間軸節點可回看該區間。節點是開始賠率、封盤前 30 分鐘、封盤前 15 分鐘、封盤前 10 分鐘、封盤前 5 分鐘、封盤前 4 分鐘、封盤前 3 分鐘、封盤前 2 分鐘、封盤前 1 分鐘、封盤。橫軸同樣是這些節點，縱軸是該區間名次，第 1 名在頂。金額是該區間合計，單位萬。預設只畫此圖旁邊排名的前 6 匹，可點選要顯示的馬。排名表仍列出全場。沒有紀錄的節點不補。</p>
      <div class="interval-rail" id="histIntervalRail" role="tablist" aria-label="歷史區間節點"></div>
      <p class="hint" id="histNodeReplayLabel"></p>
      <div class="rank-picks" id="histRankCurvePicks" aria-label="歷史曲線顯示馬匹"></div>
      <canvas id="histRankCurveCanvas" width="900" height="260"></canvas>
      <div class="legend" id="histRankCurveLegend"></div>
      <div id="histNodeReplayBoard"></div>
    </section>
    <section class="panel" id="histRankPointsPanel" data-section-tab="rank" hidden>
      <h2>歷史累計名次指數</h2>
      <p class="hint">參考用，不是歷史主排名。計分與臨場累計名次指數相同：固定時間格按全彩池流入名次給分後加總，有組合賠率時包含連贏和位置Q，封盤後凍結在封盤時的累計。「T-30 後」一欄只計預定開跑前 30 分鐘之後的分數，僅供參考，正式名次仍按全日累計。</p>
      <div class="cp-meta" id="histRankPointsMeta"></div>
      <div id="histRankPointsBoard"><p class="empty">選擇賽馬日與場次</p></div>
    </section>
    <section class="panel" id="histIndexShortenPanel" data-section-tab="shorten" hidden>
      <h2>歷史落飛指數（參考）</h2>
      <p class="hint">參考用，不是歷史主排名。公式與臨場落飛指數相同：對基準累計，沒變 0 分不入正分榜，回飛扣分，封盤後凍結。歷史命中率見模擬投注回報。</p>
      <div class="cp-meta" id="histIndexShortenMeta"></div>
      <div class="index-split">
        <div id="histIndexShortenBoard"><p class="empty">選擇賽馬日與場次</p></div>
        <div id="histIndexShortenStats"><p class="empty">選擇賽馬日與場次</p></div>
      </div>
    </section>
    <section class="panel" id="histIndexGapPanel" data-section-tab="gap" hidden>
      <h2>歷史位置追趕指數（參考）</h2>
      <p class="hint">參考用，不是歷史主排名。公式與臨場位置追趕指數相同：對基準累計，差距擴大才得分，不變或縮小都是 0 分不扣分，封盤後凍結。歷史命中率見模擬投注回報。</p>
      <div class="cp-meta" id="histIndexGapMeta"></div>
      <div class="index-split">
        <div id="histIndexGapBoard"><p class="empty">選擇賽馬日與場次</p></div>
        <div id="histIndexGapStats"><p class="empty">選擇賽馬日與場次</p></div>
      </div>
    </section>
    <section class="panel" id="histCheckpointPanel" data-section-tab="checkpoint" hidden>
      <h2>歷史檢查點區間資金／排名</h2>
      <p class="hint">按鈕寫封盤前 N 分鐘。每個分頁顯示該區間的排名與全彩池流入，不是累計金額排名。孖寶獨立，不計入。累計只作參考。金額單位：萬。</p>
      <div class="cp-tabs" id="histCpTabs"></div>
      <div class="cp-meta" id="histCpMeta"></div>
      <div id="histCpBoard"><p class="empty">選擇賽馬日與場次</p></div>
    </section>
    <section class="panel" id="histCumPanel" data-section-tab="cum" hidden>
      <h2>歷史累計資金參考</h2>
      <p class="hint">累計全彩池流入只作參考，不是歷史檢查點的排序依據。孖寶獨立，不計入。有組合賠率時包含連贏和位置Q。</p>
      <div class="cp-tabs" id="histCumCpTabs"></div>
      <div class="cp-meta" id="histCumCpMeta"></div>
      <div id="histCumCpBoard"><p class="empty">選擇賽馬日與場次</p></div>
    </section>
    <section class="panel" id="histCurvePanel" data-section-tab="curve" hidden>
      <h2>歷史曲線（累計參考）</h2>
      <canvas id="histCurveCanvas" width="900" height="220"></canvas>
      <div class="legend" id="histCurveLegend"></div>
    </section>
    <section class="panel" id="histCountPanel" data-section-tab="burst" hidden>
      <h2>歷史突發流入指數（參考）</h2>
      <p class="hint">參考用，不是主排名。次數與大額都按該段全彩池流入金額門檻計算。有組合賠率時包含連贏和位置Q；缺少組合賠率時仍按 ΔWIN＋ΔPLA。每格門檻：T-120 前每 5 分鐘 $100,000；T-120 至 T-30 每 2 分鐘 $100,000；T-30 至 T-5 每 30 秒 $40,000；T-5 至 T-3 每 30 秒 $60,000；T-3 至封盤每 30 秒 $675,000。有大額流入時顯示該筆金額。</p>
      <div id="histCountBoard"><p class="empty">選擇賽馬日與場次</p></div>
    </section>
    <section class="panel" id="histConsensusPanel" data-section-tab="consensus" hidden>
      <h2>綜合指數</h2>
      <p class="hint">與臨場相同的加權算法：區間資金指數 30、累計名次指數 15、落飛指數 20、位置追趕指數 20、累計資金 10、突發流入指數 5。按目前選中的賽馬日與場次計算。只列綜合分最高的 6 匹。綜合指數名次按分數排列，市場熱門名次按當時獨贏賠率由熱到冷排列。</p>
      <div id="histConsensusBoard"><p class="empty">選擇賽馬日與場次</p></div>
    </section>
  </section>

  <section class="view" id="view-stats" hidden>
    <p class="hint" id="statsHint">總覽同時列出綜合指數和各指數的臨場前 6 名馬號和即時名次變動，以及模擬投注回報。順序是綜合指數、區間資金指數、落飛指數、位置追趕指數、累計名次指數、突發流入指數。詳細分數和檢查點表留在分頁。綜合指數權重：區間資金指數 30、累計名次指數 15、落飛指數 20、位置追趕指數 20、累計資金 10、突發流入指數 5。名次分第 1 名 6 分到第 6 名 1 分。封盤後節點鎖定。</p>
    <div class="day-nav" id="statsDayNav"></div>
    <div class="scene-nav" id="statsSceneNav" aria-label="統計場次"></div>
    <div class="meta" id="statsMeta"></div>
    <nav class="section-tabs" id="statsSectionTabs" aria-label="統計分頁"></nav>
    <div class="stats-tabs" id="statsBoardTabs" data-section-tab="overview" hidden></div>
    <section class="panel" id="statsOverviewPanel" data-section-tab="overview" hidden>
      <h2>指數總覽</h2>
      <p class="hint">每個指數一列。左邊是指數名稱，右邊由左到右是臨場前 6 名馬號。落飛指數只列正分馬。旁邊的小字是即時名次變動，上升為正。點名稱可看該指數的詳細數字。</p>
      <div class="cp-meta" id="statsOverviewMeta"></div>
      <div id="statsOverview"><p class="empty">載入中…</p></div>
    </section>
    <section class="panel" id="statsBoardPanel" data-section-tab="overview" hidden>
      <h2 id="statsBoardTitle">累計名次指數</h2>
      <p class="hint" id="statsBoardHint">臨場顯示最新值。封盤前 T-N 距最新快照 N 分鐘，封盤後固定為封盤前 N 分鐘。檢查點用該節點時間之前的快照重算並保存。變動是相對上一檢查點：名次上升為正。</p>
      <div class="cp-meta" id="statsBoardMeta"></div>
      <div id="statsBoard"><p class="empty">載入中…</p></div>
    </section>
    <section class="panel" id="statsReturnsPanel" data-section-tab="returns">
      <h2>模擬投注回報</h2>
      <p class="hint" id="statsReturnsHint">可選每個檢查點。封盤（最後一幀）用封盤前最後一對有變動的快照，封盤（前1分鐘）用 T-1 至封盤的區間。未封盤或節點尚未固定的場次不結算。正分榜只取正分馬。綜合指數也列入可選回報。</p>
      <div class="returns-tools">
        <label>彩池
          <select id="statsReturnsPool">
            <option value="WIN" selected>獨贏</option>
            <option value="PLACE">位置</option>
            <option value="QUINELLA">連贏</option>
            <option value="QUINELLA PLACE">位置Q</option>
          </select>
        </label>
        <label>檢查點
          <select id="statsReturnsCheckpoint">
            <option value="" selected>封盤（最後一幀）</option>
            <option value="T-30">T-30</option>
            <option value="T-15">T-15</option>
            <option value="T-10">T-10</option>
            <option value="T-5">T-5</option>
            <option value="T-4">T-4</option>
            <option value="T-3">T-3</option>
            <option value="T-2">T-2</option>
            <option value="T-1">T-1</option>
            <option value="SEALED">封盤（前1分鐘）</option>
          </select>
        </label>
        <label class="returns-check"><input type="checkbox" id="statsReturnsCurrentOnly"/> 只看目前計分版本</label>
        <label class="returns-check"><input type="checkbox" id="statsReturnsExcludeIncomplete"/> 排除資料不完整</label>
      </div>
      <div class="meta" id="statsReturnsMeta"></div>
      <div id="statsReturnsBoard"><p class="empty">載入模擬投注回報…</p></div>
      <h3>入圍率</h3>
      <p class="hint" id="statsPlaceRateHint">獨贏看頭 2 名是否有馬勝出。位置看頭 2 名逐匹是否取得位置派彩。連贏和位置Q 看頭 3 名組合是否中獎。頭 5 名是否包住官方 3 甲，頭 6 名是否包住官方 4 甲。</p>
      <div id="statsPlaceRateBoard"><p class="empty">載入入圍率…</p></div>
      <div id="statsReturnsUnsettled"></div>
    </section>
  </section>

  <section class="view" id="view-ops" hidden>
    <p class="hint">輪詢失誤、間隔缺口與錯誤事件（供協調／代理覆盤，非消費端資訊）</p>
    <div class="ops-grid" id="opsCards"></div>
    <nav class="section-tabs" id="opsSectionTabs" aria-label="運維分頁"></nav>
    <section class="panel" id="opsMonitorPanel" data-section-tab="monitor">
      <h2>數據更新監察</h2>
      <div class="bar"><label>賽日 <select id="fetchMonDay"></select></label></div>
      <div id="fetchMonitor"><p class="empty">載入中…</p></div>
    </section>
    <section class="panel" id="opsGapsPanel" data-section-tab="gaps" hidden>
      <h2>臨場間隔缺口</h2>
      <div id="opsGaps"><p class="empty">載入中…</p></div>
    </section>
    <section class="panel" id="opsEventsPanel" data-section-tab="events" hidden>
      <h2>最近事件</h2>
      <div id="opsEvents"><p class="empty">載入中…</p></div>
    </section>
    <section class="panel" id="opsOverrides" data-section-tab="overrides" hidden>
      <h2>進階覆寫</h2>
      <p class="hint">臨場預設純顯示；此處可暫改視窗／刷新節奏（除錯用，不影響後端 poller）</p>
      <div class="bar">
        <label>視窗
          <select id="window">
            <option value="0" selected>滾動窗</option>
          </select>
        </label>
        <label>自動刷新
          <select id="refreshMode">
            <option value="auto">自動</option>
            <option value="8">8s</option>
            <option value="20">20s</option>
            <option value="off">Off</option>
          </select>
        </label>
        <button type="button" class="action" id="reload">重新載入臨場</button>
      </div>
    </section>
    <button type="button" class="action secondary" id="opsReload">刷新運維</button>
  </section>

  <section class="view" id="view-versions" hidden>
    <p class="hint">這裡列出已進入 main 的版本、日期和變更。未合入的改動另外標為未上線，不代表已經上線。</p>
    <nav class="section-tabs" id="versionsSectionTabs" aria-label="版本分頁"></nav>
    <!--CHANGELOG_SECTION-->
  </section>

  <footer id="disclaimer"></footer>
</main>
<script>
const $ = (id) => document.getElementById(id);
const CURVE_COLORS = ['#3d9a6a','#5b8def','#c9a227','#c45c5c','#9b7bde','#2aa8a0','#e07a3d','#6ec6ff','#d46bb3','#8fbf4a','#d4c36a','#7f8cff','#ef8f8f','#4ecdc4'];
const RANK_CURVE_DEFAULT_N = 6;
const LIFE_ZH = {
  OPEN: '開盤', LATE: '臨場', NEAR: '近開', AT_POST: '開跑',
  SEALED: '封盤', CLOSED: '完賽', SKIP: '—'
};
const state = {
  page: 'live',
  pollerRunning: false,
  lifecycle: null,
  suggestedSec: 20,
  loadSeq: 0,
  sceneStatusAt: 0,
  secondaryAt: 0,
  allowLive: true,
  meetingActive: true,
  timer: null,
  armedSec: null,
  busy: false,
  cfg: null,
  scene: null,
  scenesStatus: [],
  windowSec: 0,
  refreshMode: 'auto',
  lastJumpedFrom: null,
  loadedScene: null,
  sceneSwitching: false,
  sceneSwitchSeq: 0,
  sealedHoldScene: null,
  sealedHoldReturnedAt: 0,
  sealedHoldTimer: null,
  curve: null,
  replayIndex: null,
  checkpoints: null,
  cpLabel: null,
  cpLabelPinned: false,
  cpFetchSeq: 0,
  nodeReplayIndex: 0,
  rankCurveHorses: null,
  histDateId: null,
  histScene: null,
  histCurve: null,
  histCheckpoints: null,
  histCheckpointEmpty: '',
  histCpLabel: null,
  histNodeReplayIndex: 0,
  histTimelineKey: null,
  histRankCurveHorses: null,
  histSceneSeq: 0,
  histFinishText: '',
  histCurveCount: null,
  histMoneyList: null,
  histDays: [],
  histRaceCard: null,
  histCandles: null,
  histCandlePool: 'COMBINED',
  histCandleHorse: null,
  histCandlePick: null,
  histDaysLoaded: false,
  liveMoneyList: null,
  fundSort: { live: { key: 'combined', dir: 'desc' }, hist: { key: 'combined', dir: 'desc' } },
  fundReplayAt: null,
  histFundReplayAt: null,
  histReturnsPool: 'WIN',
  histReturnsFrom: '',
  histReturnsTo: '',
  histReturnsSeq: 0,
  histReturnsCheckpoint: '',
  statsDateId: null,
  statsScene: null,
  statsBoard: 'overview',
  statsPayload: null,
  statsReturnsPool: 'WIN',
  statsReturnsCheckpoint: '',
  statsReturnsSeq: 0,
  statsSceneSeq: 0,
  statsPageSeq: 0,
  statsTimer: null,
  liveDateId: null,
  raceDates: {},
  sectionTab: { live: 'overview', history: 'returns', stats: 'returns', ops: 'monitor', versions: 'current' },
  sectionMoreOpen: {},
  liveBoard: null,
  liveRankPoints: null,
  liveIndexBoards: null,
  liveAnomalies: null,
  liveConsensus: null,
  liveOverviewPrev: {},
};

const SECTION_PAGES = {
  live: {
    nav: 'liveSectionTabs',
    defaultTab: 'overview',
    primary: ['overview', 'money'],
    tabs: [
      { id: 'overview', title: '總覽' },
      { id: 'money', title: '資金表（展示）' },
      { id: 'interval', title: '區間資金指數' },
      { id: 'shorten', title: '落飛指數（參考）' },
      { id: 'gap', title: '位置追趕指數（參考）' },
      { id: 'rankcurve', title: '區間排名曲線' },
      { id: 'checkpoint', title: '檢查點區間資金／排名' },
      { id: 'cum', title: '累計資金參考' },
      { id: 'curve', title: '臨場累積流入曲線（參考）' },
      { id: 'burst', title: '突發流入指數（參考）' },
      { id: 'anomaly', title: '即時流入異常（參考）' },
      { id: 'consensus', title: '綜合指數' },
    ],
  },
  history: {
    nav: 'histSectionTabs',
    defaultTab: 'returns',
    primary: ['returns', 'money'],
    tabs: [
      { id: 'returns', title: '模擬投注回報' },
      { id: 'money', title: '資金表（展示）' },
      { id: 'candles', title: '資金陰陽燭' },
      { id: 'rankcurve', title: '歷史區間排名曲線' },
      { id: 'rank', title: '歷史累計名次指數' },
      { id: 'shorten', title: '歷史落飛指數（參考）' },
      { id: 'gap', title: '歷史位置追趕指數（參考）' },
      { id: 'checkpoint', title: '歷史檢查點區間資金／排名' },
      { id: 'cum', title: '歷史累計資金參考' },
      { id: 'curve', title: '歷史曲線（累計參考）' },
      { id: 'burst', title: '歷史突發流入指數（參考）' },
      { id: 'consensus', title: '綜合指數' },
    ],
  },
  stats: {
    nav: 'statsSectionTabs',
    defaultTab: 'returns',
    primary: ['returns', 'overview'],
    tabs: [
      { id: 'returns', title: '模擬投注回報' },
      { id: 'overview', title: '指數總覽' },
    ],
  },
  ops: {
    nav: 'opsSectionTabs',
    defaultTab: 'monitor',
    primary: ['monitor', 'gaps'],
    tabs: [
      { id: 'monitor', title: '更新監察' },
      { id: 'gaps', title: '臨場間隔缺口' },
      { id: 'events', title: '最近事件' },
      { id: 'overrides', title: '進階覆寫' },
    ],
  },
  versions: {
    nav: 'versionsSectionTabs',
    defaultTab: 'current',
    primary: ['current', 'releases'],
    tabs: [
      { id: 'current', title: '目前線上版本' },
      { id: 'releases', title: '已上線版本' },
      { id: 'merged', title: '已合入尚未部署' },
      { id: 'unreleased', title: '未上線' },
      { id: 'closed', title: '已關閉未合入' },
    ],
  },
};

function versionSectionId(tab) {
  return 'changelog' + String(tab || '').replace(/^./, (ch) => ch.toUpperCase());
}

function sectionTabsFor(page) {
  const spec = SECTION_PAGES[page];
  if (!spec) return [];
  if (page !== 'versions') return spec.tabs;
  return spec.tabs.filter((tab) => $(versionSectionId(tab.id)));
}

function rememberRaceDate(dateId, raceDate) {
  if (dateId == null) return;
  if (raceDate) state.raceDates[String(dateId)] = raceDate;
  else delete state.raceDates[String(dateId)];
}
function rememberRaceDays(rows) {
  (rows || []).forEach((row) => {
    if (row) rememberRaceDate(row.date_id, row.race_date);
  });
}
function raceDayLabel(dateId) {
  if (dateId == null || dateId === '') return '—';
  const day = state.raceDates[String(dateId)];
  return day ? dateId + ' · ' + day : String(dateId);
}
function rememberReturnsDates(data) {
  Object.entries((data && data.race_dates) || {}).forEach(([id, day]) => rememberRaceDate(id, day));
}
function revealActiveDay(nav) {
  if (!nav || !nav.querySelector || nav.scrollWidth <= nav.clientWidth) return;
  const btn = nav.querySelector('button.active');
  if (!btn) return;
  const box = nav.getBoundingClientRect();
  const item = btn.getBoundingClientRect();
  if (item.left < box.left || item.right > box.right) {
    nav.scrollLeft = Math.max(0, nav.scrollLeft + item.left - box.left - 8);
  }
}
function rememberLiveDay(data) {
  if (!data || data.date_id == null) return;
  state.liveDateId = data.date_id;
  rememberRaceDate(data.date_id, data.race_date);
}

function qsParam(name) {
  return new URLSearchParams(location.search).get(name);
}
function setQs(patch) {
  const u = new URL(location.href);
  Object.entries(patch).forEach(([k, v]) => {
    if (v == null || v === '') u.searchParams.delete(k);
    else u.searchParams.set(k, String(v));
  });
  history.replaceState(null, '', u.pathname + u.search);
}

function fmt(n) {
  if (n == null || Number.isNaN(n)) return '—';
  return Number(n).toLocaleString('en-HK', { maximumFractionDigits: 0 });
}
function isoDateValue(raw) {
  const text = String(raw || '').trim();
  const dashed = text.match(/^(\\d{4})-(\\d{2})-(\\d{2})$/);
  if (dashed) return dashed[0];
  const compact = text.match(/^(\\d{4})(\\d{2})(\\d{2})$/);
  if (compact) return compact[1] + '-' + compact[2] + '-' + compact[3];
  return '';
}
function setDateInput(inputId, raw) {
  const input = $(inputId);
  if (!input) return;
  const iso = isoDateValue(raw);
  if (iso) input.value = iso;
}
function paintIsoDate(inputId, labelId) {
  const input = $(inputId);
  const label = $(labelId);
  if (!label) return;
  label.textContent = isoDateValue(input && input.value);
}
const DISCLAIMER_ZH = '金額由彩池和賠率估算，不是官方單馬投注額。';
function fmtOdds(n) {
  if (n == null || n === '' || Number.isNaN(Number(n))) return '—';
  const x = Number(n);
  const rounded = Math.round(x * 100) / 100;
  if (Math.abs(rounded - Math.round(rounded)) < 1e-9) return String(Math.round(rounded));
  return String(rounded);
}
function fmtFundOdds(n) {
  if (n == null || n === '' || Number.isNaN(Number(n))) return '—';
  const rounded = Math.round(Number(n) * 100) / 100;
  if (Math.abs(rounded - Math.round(rounded)) < 1e-9) return rounded.toFixed(1);
  return String(rounded);
}
function pct(n) {
  if (n == null) return '—';
  return (n * 100).toFixed(1) + '%';
}
function shortTime(iso) {
  if (!iso) return '—';
  const m = String(iso).match(/T(\\d{2}:\\d{2}:\\d{2})/);
  return m ? m[1] : iso;
}
function lifeZh(life) {
  if (!life) return '—';
  return LIFE_ZH[life] || life;
}
function cumWin(p, h) {
  if (p.cum_win && p.cum_win[h] != null) return p.cum_win[h];
  return (p.cum && p.cum[h]) || 0;
}
function cumPla(p, h) {
  return (p.cum_pla && p.cum_pla[h]) || 0;
}

function showBanner(text, kind) {
  const el = $('banner');
  if (!text) { el.className = 'banner'; el.textContent = ''; return; }
  el.className = 'banner show ' + (kind || 'info');
  el.textContent = text;
}

function sectionTabOf(page) {
  const spec = SECTION_PAGES[page];
  if (!spec) return null;
  const current = state.sectionTab[page];
  const tabs = sectionTabsFor(page);
  if (tabs.some((tab) => tab.id === current)) return current;
  return spec.defaultTab;
}

function tagVersionSections() {
  sectionTabsFor('versions').forEach((tab) => {
    const el = $(versionSectionId(tab.id));
    if (el) el.setAttribute('data-section-tab', tab.id);
  });
}

function renderSectionTabs(page) {
  const spec = SECTION_PAGES[page];
  const nav = spec && $(spec.nav);
  if (!nav) return;
  const active = sectionTabOf(page);
  const tabs = sectionTabsFor(page);
  const primary = new Set(spec.primary || []);
  const moreTabs = tabs.filter((tab) => !primary.has(tab.id));
  const moreActive = moreTabs.some((tab) => tab.id === active);
  const btn = (tab, moreItem) => {
    const cls = tab.id === active ? 'active' : '';
    const more = moreItem ? ' data-more-item="1"' : '';
    return '<button type="button" data-section="' + tab.id + '" class="' + cls + '"' + more + '>'
      + tab.title + '</button>';
  };
  let html = tabs.map((tab) => btn(tab, !primary.has(tab.id))).join('');
  if (moreTabs.length) {
    html += '<button type="button" class="section-more' + (moreActive ? ' active' : '')
      + '" data-more="1" aria-expanded="' + (state.sectionMoreOpen[page] ? 'true' : 'false')
      + '">更多</button>';
    html += '<div class="section-more-menu">'
      + moreTabs.map((tab) => btn(tab, true)).join('')
      + '</div>';
  }
  nav.innerHTML = html;
  nav.classList.toggle('more-open', !!state.sectionMoreOpen[page]);
  const activeBtn = nav.querySelector ? nav.querySelector('button.active') : null;
  if (activeBtn && activeBtn.scrollIntoView) {
    activeBtn.scrollIntoView({ inline: 'nearest', block: 'nearest' });
  }
}

function redrawSectionCharts(page, tab) {
  syncIndexTabs();
  if (page === 'live' && tab === 'rankcurve') applyNodeReplay(false);
  if (page === 'live' && tab === 'curve') {
    drawCurve('curveCanvas', 'curveLegend', state.curve, state.replayIndex);
  }
  if (page === 'history' && tab === 'rankcurve') applyNodeReplay(true);
  if (page === 'history' && tab === 'curve') {
    drawCurve('histCurveCanvas', 'histCurveLegend', state.histCurve, null);
  }
  if (page === 'history' && tab === 'candles') {
    drawHistCandles();
  }
}

function applySectionTabs(page) {
  const spec = SECTION_PAGES[page];
  if (!spec) return;
  if (page === 'versions') tagVersionSections();
  const active = sectionTabOf(page);
  state.sectionTab[page] = active;
  const view = $('view-' + page);
  if (view) {
    view.querySelectorAll('[data-section-tab]').forEach((el) => {
      if (page === 'stats' && (el.id === 'statsOverviewPanel' || el.id === 'statsBoardPanel')) return;
      el.hidden = el.getAttribute('data-section-tab') !== active;
    });
  }
  if (page === 'history' && $('histRaceChrome')) {
    $('histRaceChrome').hidden = active === 'returns';
  }
  if (page === 'stats') {
    const onOverview = active === 'overview';
    const overview = state.statsBoard === 'overview';
    if ($('statsBoardTabs')) $('statsBoardTabs').hidden = !onOverview;
    if ($('statsOverviewPanel')) $('statsOverviewPanel').hidden = !onOverview || !overview;
    if ($('statsBoardPanel')) $('statsBoardPanel').hidden = !onOverview || overview;
  }
  renderSectionTabs(page);
  redrawSectionCharts(page, active);
  if (page === 'history' && active === 'candles' && histCandlesDue) loadDueHistCandles();
}

function setSectionTab(page, tabId) {
  const spec = SECTION_PAGES[page];
  // 累計名次指數 now sits under 區間資金指數 on the live page.
  const toCum = page === 'live' && tabId === 'rank';
  if (toCum) tabId = 'interval';
  if (!spec || !sectionTabsFor(page).some((tab) => tab.id === tabId)) return;
  state.sectionTab[page] = tabId;
  state.sectionMoreOpen[page] = false;
  applySectionTabs(page);
  if (toCum && $('intervalCum')) $('intervalCum').scrollIntoView({ block: 'start' });
}

function bindSectionTabs() {
  Object.keys(SECTION_PAGES).forEach((page) => {
    const nav = $(SECTION_PAGES[page].nav);
    if (!nav || nav.dataset.bound) return;
    nav.dataset.bound = '1';
    nav.addEventListener('click', (ev) => {
      const more = ev.target.closest('button[data-more]');
      if (more) {
        state.sectionMoreOpen[page] = !state.sectionMoreOpen[page];
        renderSectionTabs(page);
        return;
      }
      const btn = ev.target.closest('button[data-section]');
      if (!btn) return;
      setSectionTab(page, btn.getAttribute('data-section'));
    });
    applySectionTabs(page);
  });
}

function setPage(page) {
  state.page = page;
  ['live', 'history', 'stats', 'ops', 'versions'].forEach((p) => {
    $('view-' + p).hidden = p !== page;
  });
  [...$('pageNav').querySelectorAll('button')].forEach((b) => {
    b.classList.toggle('active', b.getAttribute('data-page') === page);
  });
  setQs({ page: page === 'live' ? null : page });
  applySectionTabs(page);
  if (page === 'history') loadHistory();
  if (page === 'ops') loadOps();
  if (page === 'stats') loadStatsPage();
  if (page === 'live') armTimer();
  else if (state.timer) { clearInterval(state.timer); state.timer = null; }
  if (page !== 'stats' && state.statsTimer) {
    clearInterval(state.statsTimer);
    state.statsTimer = null;
  }
}

function syncSceneNavActive(targetId, selected) {
  const el = $(targetId);
  if (!el) return;
  const want = Number(selected);
  el.querySelectorAll('button[data-scene]').forEach((b) => {
    b.classList.toggle('active', Number(b.getAttribute('data-scene')) === want);
  });
}

function renderSceneNav(targetId, scenes, selected, onPick, statusRows) {
  const el = $(targetId);
  const by = {};
  (statusRows || []).forEach((s) => { by[s.scene_num] = s; });
  el.innerHTML = scenes.map((n) => {
    const st = by[n] || {};
    const life = st.lifecycle;
    const cls = [
      Number(n) === Number(selected) ? 'active' : '',
      life ? ('life-' + String(life).toLowerCase()) : (st.race_state === 'unknown' ? 'life-unknown' : ''),
    ].filter(Boolean).join(' ');
    let tag = lifeZh(life);
    if (st.sealed || life === 'SEALED') tag = '封盤';
    if (!life && st.race_state === 'unknown') tag = '—';
    return '<button type="button" data-scene="' + n + '" class="' + cls + '">'
      + n + '<span class="tag">' + tag + '</span></button>';
  }).join('');
  el.onclick = (ev) => {
    const btn = ev.target.closest('button[data-scene]');
    if (!btn) return;
    const picked = Number(btn.getAttribute('data-scene'));
    syncSceneNavActive(targetId, picked);
    onPick(picked);
  };
  const active = el.querySelector ? el.querySelector('button.active') : null;
  if (active && active.scrollIntoView) active.scrollIntoView({ inline: 'nearest', block: 'nearest' });
}
function raceCardHtml(card) {
  const item = card || {};
  const bits = [];
  if (item.race_day) bits.push('<span>賽日 <strong>' + item.race_day + '</strong></span>');
  if (item.scene != null) bits.push('<span>場次 <strong>' + item.scene + '</strong></span>');
  bits.push('<span>開跑 <strong>' + (item.post_time || '—') + '</strong></span>');
  bits.push('<span>場地 <strong>' + (item.venue || '—') + '</strong></span>');
  bits.push('<span>狀態 <strong>' + (item.status || '—') + '</strong></span>');
  return bits.join('');
}
function paintLiveRaceCard() {
  const box = $('liveRaceCard');
  if (!box) return;
  const row = sceneStatusRow(state.scene) || {};
  const card = row.race_card || {};
  box.innerHTML = raceCardHtml({
    race_day: raceDayLabel(state.liveDateId || row.date_id),
    scene: state.scene,
    post_time: card.post_time,
    venue: card.venue,
    status: row.sealed ? '封盤' : lifeZh(row.lifecycle || state.lifecycle),
  });
}

function syncOverrideControls() {
  const winEl = $('window');
  const modeEl = $('refreshMode');
  if (winEl && [...winEl.options].some((o) => o.value === String(state.windowSec))) {
    winEl.value = String(state.windowSec);
  }
  if (modeEl && [...modeEl.options].some((o) => o.value === state.refreshMode)) {
    modeEl.value = state.refreshMode;
  }
}

function paintLiveTune() {
  const el = $('liveTune');
  if (!el) return;
  const winLabel = '滾動窗';
  const mode = state.refreshMode;
  const armed = effectiveIntervalSec();
  let refreshLabel = 'Off';
  if (mode === 'off') refreshLabel = 'Off';
  else if (state.meetingActive === false) refreshLabel = 'Off（休市）';
  else if (state.lifecycle === 'SEALED' || state.lifecycle === 'CLOSED') {
    refreshLabel = '暫停（' + (state.lifecycle === 'SEALED' ? '封盤' : lifeZh(state.lifecycle)) + '）';
  } else if (mode === 'auto') refreshLabel = '自動 ' + armed + 's';
  else refreshLabel = armed + 's';
  el.innerHTML =
    (state.liveDateId != null
      ? '<span>賽日 <strong>' + raceDayLabel(state.liveDateId) + '</strong></span>' : '') +
    '<span>視窗 <strong>' + winLabel + '</strong></span>' +
    '<span>刷新 <strong>' + refreshLabel + '</strong></span>';
}

async function boot() {
  foldHelpText();
  if (FUND_COMPACT_MQ && FUND_COMPACT_MQ.addEventListener) FUND_COMPACT_MQ.addEventListener('change', syncFundLayout);
  window.addEventListener('orientationchange', () => setTimeout(syncFundLayout, 100));
  window.addEventListener('resize', () => {
    syncFundLayout();
    fitAllFundNameColumns();
    if (state.page === 'history' && state.histCheckpoints) {
      renderHistIntervalRail(state.histCheckpoints, state.histTimelineKey);
    }
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => fitAllFundNameColumns());
  }
  const cfg = await (await fetch('/api/config')).json();
  state.cfg = cfg;
  state.pollerRunning = !!cfg.poller_running;
  state.meetingActive = cfg.meeting_active !== false;
  state.scene = Number(qsParam('scene') || cfg.default_scene || (cfg.scenes || [1])[0]);
  state.windowSec = 0;
  const qWin = qsParam('window');
  if (qWin != null && qWin !== '') state.windowSec = 0;
  state.refreshMode = qsParam('refresh') || cfg.default_refresh_mode || 'auto';
  if (![...$('refreshMode').options].some((o) => o.value === state.refreshMode)) {
    state.refreshMode = 'auto';
  }
  syncOverrideControls();
  paintLiveTune();
  bindSectionTabs();
  bindPoolIndex();
  setInterval(checkDataDelay, 10000);
  $('pageNav').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-page]');
    if (btn) setPage(btn.getAttribute('data-page'));
  });
  $('window').addEventListener('change', () => {
    state.windowSec = Number($('window').value);
    setQs({ window: null });
    paintLiveTune();
    if (state.page === 'live') load(false).then(armTimer);
  });
  $('refreshMode').addEventListener('change', () => {
    state.refreshMode = $('refreshMode').value;
    setQs({ refresh: state.refreshMode === 'auto' ? null : state.refreshMode });
    armTimer();
  });
  $('reload').addEventListener('click', () => {
    if (state.page !== 'live') setPage('live');
    load(false).then(armTimer);
  });
  $('opsReload').addEventListener('click', () => loadOps());
  if ($('offdayHistoryBtn')) $('offdayHistoryBtn').addEventListener('click', () => openLatestHistoryDay());
  if ($('disclaimer')) $('disclaimer').textContent = DISCLAIMER_ZH;
  $('replayMode').addEventListener('change', () => {
    const on = $('replayMode').checked;
    $('replayScrub').disabled = !on || !(state.curve && state.curve.points && state.curve.points.length);
    if (on) {
      armTimer();
      if (state.curve && state.curve.points) {
        const last = state.curve.points.length - 1;
        $('replayScrub').value = String(last);
        scrubReplay(last);
      }
    } else {
      state.replayIndex = null;
      drawCurve('curveCanvas', 'curveLegend', state.curve, null);
      $('replayBoard').innerHTML = '';
      $('replayTime').textContent = '';
      armTimer();
    }
  });
  $('replayScrub').addEventListener('input', () => scrubReplay(Number($('replayScrub').value)));
  $('cpTabs').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-label]');
    if (!btn) return;
    state.cpLabel = btn.getAttribute('data-label');
    state.cpLabelPinned = true;
    renderCheckpoints('cpTabs', 'cpMeta', 'cpBoard', state.checkpoints, state.cpLabel, (l) => { state.cpLabel = l; });
    syncNodeReplayFromLabel(state.checkpoints, state.cpLabel, false);
  });
  $('histCpTabs').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-label]');
    if (!btn) return;
    state.histCpLabel = btn.getAttribute('data-label');
    renderCheckpoints('histCpTabs', 'histCpMeta', 'histCpBoard', state.histCheckpoints, state.histCpLabel, (l) => { state.histCpLabel = l; });
    syncNodeReplayFromLabel(state.histCheckpoints, state.histCpLabel, true);
  });
  if ($('cumCpTabs')) {
    $('cumCpTabs').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-label]');
      if (!btn) return;
      renderCumulativeCheckpoints('cumCpTabs', 'cumCpMeta', 'cumCpBoard', state.checkpoints, btn.getAttribute('data-label'));
    });
  }
  if ($('histCumCpTabs')) {
    $('histCumCpTabs').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-label]');
      if (!btn) return;
      renderCumulativeCheckpoints('histCumCpTabs', 'histCumCpMeta', 'histCumCpBoard', state.histCheckpoints, btn.getAttribute('data-label'));
    });
  }
  $('nodeReplayMode').addEventListener('change', () => {
    const on = $('nodeReplayMode').checked;
    $('nodeReplayScrub').disabled = !on;
    if (on) armTimer();
    applyNodeReplay(false);
  });
  $('nodeReplayScrub').addEventListener('input', () => {
    state.nodeReplayIndex = Number($('nodeReplayScrub').value);
    applyNodeReplay(false);
  });
  if ($('histIntervalRail')) {
    $('histIntervalRail').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-node]');
      if (!btn || btn.disabled) return;
      selectHistTimelineNode(btn.getAttribute('data-node'));
    });
  }
  $('rankCurvePicks').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button');
    if (!btn) return;
    if (btn.getAttribute('data-reset')) resetRankCurveHorses(false);
    else if (btn.getAttribute('data-horse')) toggleRankCurveHorse(false, btn.getAttribute('data-horse'));
  });
  $('histRankCurvePicks').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button');
    if (!btn) return;
    if (btn.getAttribute('data-reset')) resetRankCurveHorses(true);
    else if (btn.getAttribute('data-horse')) toggleRankCurveHorse(true, btn.getAttribute('data-horse'));
  });
  if ($('histReturnsPool')) {
    $('histReturnsPool').addEventListener('change', () => loadHypotheticalReturns());
  }
  if ($('histReturnsFrom')) {
    $('histReturnsFrom').addEventListener('change', () => loadHypotheticalReturns());
  }
  if ($('histReturnsTo')) {
    $('histReturnsTo').addEventListener('change', () => loadHypotheticalReturns());
  }
  if ($('histReturnsCheckpoint')) {
    $('histReturnsCheckpoint').addEventListener('change', () => loadHypotheticalReturns());
  }
  if ($('statsReturnsPool')) {
    $('statsReturnsPool').addEventListener('change', () => loadStatsReturns());
  }
  if ($('statsReturnsCheckpoint')) {
    $('statsReturnsCheckpoint').addEventListener('change', () => loadStatsReturns());
  }
  if ($('histReturnsExcludeIncomplete')) {
    $('histReturnsExcludeIncomplete').addEventListener('change', () => loadHypotheticalReturns());
  }
  if ($('histReturnsCurrentOnly')) {
    $('histReturnsCurrentOnly').addEventListener('change', () => loadHypotheticalReturns());
  }
  if ($('statsReturnsExcludeIncomplete')) {
    $('statsReturnsExcludeIncomplete').addEventListener('change', () => loadStatsReturns());
  }
  if ($('statsReturnsCurrentOnly')) {
    $('statsReturnsCurrentOnly').addEventListener('change', () => loadStatsReturns());
  }
  if ($('statsBoardTabs')) {
    $('statsBoardTabs').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-board]');
      if (!btn) return;
      state.statsBoard = btn.getAttribute('data-board');
      renderStatsBoard();
    });
  }
  if ($('liveOverview')) {
    $('liveOverview').addEventListener('click', (ev) => {
      const copyBtn = ev.target.closest('button[data-copy-live-board]');
      if (copyBtn) {
        copyLivePicksApi(copyBtn);
        return;
      }
      const btn = ev.target.closest('button[data-open-tab]');
      if (!btn) return;
      setSectionTab('live', btn.getAttribute('data-open-tab'));
    });
  }
  if ($('statsOverview')) {
    $('statsOverview').addEventListener('click', (ev) => {
      const copyBtn = ev.target.closest('button[data-copy-board]');
      if (copyBtn) {
        copyStatsPicksApi(copyBtn);
        return;
      }
      const btn = ev.target.closest('button[data-open-board]');
      if (!btn) return;
      state.statsBoard = btn.getAttribute('data-open-board');
      renderStatsBoard();
    });
  }

  const page = qsParam('page') || 'live';
  if (page === 'history' || page === 'ops' || page === 'stats' || page === 'versions') setPage(page);
  else {
    await refreshSceneStatus();
    if (qsParam('scene') != null && qsParam('scene') !== '') {
      const landed = sceneStatusRow(state.scene);
      if (sceneIsSettled(landed)) markSealedHold(state.scene);
    }
    await load(false);
    armTimer();
  }
}

async function refreshSceneStatus() {
  state.sceneStatusAt = Date.now();
  try {
    const data = await (await fetch('/api/scenes')).json();
    state.scenesStatus = data.scenes || [];
    rememberLiveDay(data);
    if (data.meeting_active != null) state.meetingActive = !!data.meeting_active;
    paintLiveTune();
    paintLiveRaceCard();
  } catch (e) {
    state.scenesStatus = [];
  }
  const scenes = (state.scenesStatus && state.scenesStatus.length)
    ? state.scenesStatus.map((s) => s.scene_num)
    : ((state.cfg && state.cfg.scenes) || []);
  if (scenes.length && !scenes.includes(Number(state.scene))) {
    state.scene = scenes[0];
    setQs({ scene: state.scene });
  }
  renderSceneNav('sceneNav', scenes, state.scene, async (n) => {
    const token = beginSceneSwitch();
    state.scene = n;
    state.fundReplayAt = null;
    state.lastJumpedFrom = null;
    await refreshSceneStatus();
    if (Number(state.scene) !== Number(n) || token !== state.sceneSwitchSeq) {
      endSceneSwitch(token);
      return;
    }
    if (sceneIsSettled(sceneStatusRow(n))) markSealedHold(n);
    else clearSealedHold();
    state.rankCurveHorses = null;
    state.loadSeq += 1;
    setQs({ scene: n });
    clearLiveSceneView();
    showBanner(null);
    load(false).then(() => {
      endSceneSwitch(token);
      armTimer();
    });
  }, state.scenesStatus);
}

function beginSceneSwitch() {
  state.sceneSwitchSeq += 1;
  state.sceneSwitching = true;
  state.lifecycle = null;
  state.loadedScene = null;
  return state.sceneSwitchSeq;
}

function endSceneSwitch(token) {
  if (token === state.sceneSwitchSeq) state.sceneSwitching = false;
}

const SEALED_HOLD_MS = 5 * 60 * 1000;

function sceneStatusRow(n) {
  return (state.scenesStatus || []).find((s) => Number(s.scene_num) === Number(n)) || null;
}

function sceneIsSettled(st) {
  if (!st) return false;
  return !!st.sealed || st.race_state === 'sealed' || st.race_state === 'finished'
    || st.lifecycle === 'SEALED' || st.lifecycle === 'CLOSED';
}

function clearSealedHoldTimer() {
  if (state.sealedHoldTimer) {
    clearTimeout(state.sealedHoldTimer);
    state.sealedHoldTimer = null;
  }
}

function markSealedHold(scene) {
  state.sealedHoldScene = Number(scene);
  state.sealedHoldReturnedAt = Date.now();
  clearSealedHoldTimer();
}

function clearSealedHold() {
  state.sealedHoldScene = null;
  state.sealedHoldReturnedAt = 0;
  clearSealedHoldTimer();
}

function sealedHoldDeadline(scene) {
  const st = sceneStatusRow(scene);
  const stamp = st && st.sealed_at;
  const t = stamp ? Date.parse(stamp) : NaN;
  if (!Number.isFinite(t)) return null;
  return t + SEALED_HOLD_MS;
}

function manualSealedHoldActive(scene) {
  if (Number(state.sealedHoldScene) !== Number(scene)) return false;
  const deadline = sealedHoldDeadline(scene);
  // No seal time yet: stay, so a manual return does not bounce away.
  if (deadline == null) return true;
  // Returned after the 5-minute window: stay, do not jump on open.
  if (state.sealedHoldReturnedAt >= deadline) return true;
  return Date.now() < deadline;
}

function scheduleSealedHoldJump(scene) {
  clearSealedHoldTimer();
  if (Number(state.sealedHoldScene) !== Number(scene)) return;
  const deadline = sealedHoldDeadline(scene);
  if (deadline == null) return;
  if (state.sealedHoldReturnedAt >= deadline) return;
  const wait = deadline - Date.now();
  if (wait <= 0) return;
  state.sealedHoldTimer = setTimeout(() => {
    state.sealedHoldTimer = null;
    if (state.page !== 'live') return;
    if (Number(state.scene) !== Number(scene)) return;
    maybeJumpScene();
  }, wait);
}

const SEAL_WATCH_MS = 30 * 1000;
const SEAL_WATCH_WINDOW_MS = 5 * 60 * 1000;

function watchSealedScene(scene, data) {
  const st = data || sceneStatusRow(scene);
  const anchor = (st && st.sealed_at) || null;
  const confirmed = st && st.seal_confirmed_at ? Date.parse(st.seal_confirmed_at) : NaN;
  const since = Number.isFinite(confirmed) ? confirmed : Date.now();
  const until = since + SEAL_WATCH_WINDOW_MS;
  if (Date.now() >= until) return;
  state.sealWatch = { scene: Number(scene), anchor: anchor, until: until };
  if (!state.sealWatchTimer) {
    state.sealWatchTimer = setInterval(checkSealedScene, SEAL_WATCH_MS);
  }
}

function stopSealWatch() {
  if (state.sealWatchTimer) clearInterval(state.sealWatchTimer);
  state.sealWatchTimer = null;
  state.sealWatch = null;
}

async function checkSealedScene() {
  const watch = state.sealWatch;
  if (!watch || Date.now() > watch.until) { stopSealWatch(); return; }
  if (state.page !== 'live' || state.sceneSwitching || state.busy) return;
  await refreshSceneStatus();
  const st = sceneStatusRow(watch.scene);
  if (!st || state.sealWatch !== watch) return;
  const reopened = !sceneIsSettled(st);
  const moved = !reopened && watch.anchor && st.sealed_at
    && Date.parse(st.sealed_at) !== Date.parse(watch.anchor);
  if (!reopened && !moved) return;
  stopSealWatch();
  const viewing = Number(state.scene) === watch.scene;
  const jumpedAway = reopened && Number(state.lastJumpedFrom) === watch.scene;
  if (!viewing && !jumpedAway) return;
  if (jumpedAway) {
    clearSealedHold();
    state.lastJumpedFrom = null;
    state.scene = watch.scene;
    state.rankCurveHorses = null;
    clearLiveSceneView();
    setQs({ scene: watch.scene });
  }
  await load(false);
  armTimer();
  if (reopened) showBanner('第 ' + watch.scene + ' 場彩池再有變動，封盤已解除', 'info');
}

function effectiveIntervalSec() {
  const mode = state.refreshMode;
  if (mode === 'off') return 0;
  if (state.meetingActive === false) return 0;
  const life = state.lifecycle;
  if (life === 'SEALED' || life === 'CLOSED') return 0;
  if (mode === 'auto') {
    const st = (state.scenesStatus || []).find((s) => Number(s.scene_num) === Number(state.scene));
    if (st && st.minutes_to_post != null && Number(st.minutes_to_post) <= 3) {
      return 2;
    }
    const s = Number(state.suggestedSec);
    return (s > 0) ? s : 0;
  }
  const n = Number(mode);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

function armTimer() {
  if (state.timer) { clearInterval(state.timer); state.timer = null; }
  if (state.page !== 'live') {
    paintLiveTune();
    return;
  }
  const sec = effectiveIntervalSec();
  state.armedSec = sec;
  paintLiveTune();
  if (sec <= 0) return;
  state.timer = setInterval(() => { tick(); }, sec * 1000);
}

async function tick() {
  if (state.page !== 'live') return;
  if (state.sceneSwitching) return;
  // Sealed lifecycle belongs to the scene whose board is already on screen.
  // A just-selected next race must not inherit the previous race's seal.
  if (Number(state.loadedScene) !== Number(state.scene)) {
    if (!state.busy) await load(false, { light: true });
    return;
  }
  if (state.lifecycle === 'SEALED' || state.lifecycle === 'CLOSED') {
    if (!state.checkpoints || !state.checkpoints.sealed) {
      await loadCheckpoints(state.loadSeq, state.scene);
    }
    await maybeJumpScene();
    armTimer();
    return;
  }
  const now = Date.now();
  if (now - (state.sceneStatusAt || 0) > 10000) {
    refreshSceneStatus();
  }
  if (state.busy) return;
  const useLive = !state.pollerRunning && state.allowLive !== false;
  await load(useLive, { light: true });
  const next = effectiveIntervalSec();
  if (next !== state.armedSec) armTimer();
}

async function pickNextActiveScene(current) {
  const cur = Number(current);
  let data;
  try { data = await (await fetch('/api/scenes')).json(); }
  catch (e) { return null; }
  if (!data || !Array.isArray(data.scenes)) return null;
  state.scenesStatus = data.scenes;
  rememberLiveDay(data);
  const isActive = (s) =>
    s.race_state === 'open' || ['OPEN', 'LATE', 'NEAR', 'AT_POST'].includes(s.lifecycle);
  const isDead = (s) =>
    s.race_state === 'sealed' || s.race_state === 'finished' ||
    s.lifecycle === 'SEALED' || s.lifecycle === 'CLOSED';
  const active = data.scenes.filter(isActive);
  const after = active.filter((s) => Number(s.scene_num) > cur)
    .sort((a, b) => a.scene_num - b.scene_num);
  if (after.length) return after[0].scene_num;
  if (data.focus_scene != null && Number(data.focus_scene) !== cur) {
    const f = data.scenes.find((s) => Number(s.scene_num) === Number(data.focus_scene));
    if (!f || !isDead(f)) return Number(data.focus_scene);
  }
  const ordered = data.scenes
    .filter((s) => Number(s.scene_num) > cur && !isDead(s))
    .sort((a, b) => a.scene_num - b.scene_num);
  if (ordered.length) return ordered[0].scene_num;
  const other = active.find((s) => Number(s.scene_num) !== cur);
  return other ? other.scene_num : null;
}

async function currentSceneConfirmedSealed(scene) {
  if (Number(state.loadedScene) === Number(scene)
      && (state.lifecycle === 'SEALED' || state.lifecycle === 'CLOSED')) {
    return true;
  }
  let st = sceneStatusRow(scene);
  if (!st) {
    await refreshSceneStatus();
    st = sceneStatusRow(scene);
  }
  return sceneIsSettled(st);
}

async function maybeJumpScene(opts) {
  opts = opts || {};
  // A switch in progress may still jump after the new scene's own board is loaded.
  if (state.sceneSwitching && !opts.afterLoad) return;
  if ($('replayMode') && $('replayMode').checked) return;
  if ($('nodeReplayMode') && $('nodeReplayMode').checked) return;
  const cur = state.scene;
  if (state.lastJumpedFrom === cur) return;
  if (!(await currentSceneConfirmedSealed(cur))) return;
  if (Number(state.scene) !== Number(cur)) return;
  if (state.sceneSwitching && !opts.afterLoad) return;
  if (Number(state.sealedHoldScene) === Number(cur)) {
    const held = sceneStatusRow(cur);
    if (!held || !held.sealed_at) await refreshSceneStatus();
  }
  if (manualSealedHoldActive(cur)) {
    scheduleSealedHoldJump(cur);
    return;
  }
  const next = await pickNextActiveScene(cur);
  if (next == null || Number(next) === Number(cur)) return;
  if (Number(state.scene) !== Number(cur)) return;
  if (state.sceneSwitching && !opts.afterLoad) return;
  const token = beginSceneSwitch();
  clearSealedHold();
  state.lastJumpedFrom = cur;
  state.scene = next;
  state.rankCurveHorses = null;
  clearLiveSceneView();
  setQs({ scene: next });
  showBanner('第 ' + cur + ' 場已封盤／開賽 → 自動切到第 ' + next + ' 場', 'info');
  try {
    await refreshSceneStatus();
    await load(true);
  } finally {
    endSceneSwitch(token);
    armTimer();
  }
}

function drawCurve(canvasId, legendId, series, scrubIndex) {
  const canvas = $(canvasId);
  const legend = $(legendId);
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  legend.innerHTML = '';
  if (!series || !Array.isArray(series.points) || series.points.length < 2) {
    ctx.fillStyle = '#8b9aab';
    ctx.font = '14px sans-serif';
    ctx.fillText('尚無曲線（需要晚窗 ≥2 幀）', 24, H / 2);
    return;
  }
  const horses = series.horses || [];
  const pts = series.points;
  const pad = { l: 48, r: 16, t: 16, b: 28 };
  const times = pts.map((p) => Date.parse(p.t));
  const t0 = times[0], t1 = times[times.length - 1] || t0 + 1;
  let yMax = 1;
  horses.forEach((h) => {
    pts.forEach((p) => { yMax = Math.max(yMax, cumWin(p, h), cumPla(p, h)); });
  });
  const xAt = (i) => pad.l + ((times[i] - t0) / Math.max(1, t1 - t0)) * (W - pad.l - pad.r);
  const yAt = (v) => pad.t + (1 - v / yMax) * (H - pad.t - pad.b);
  ctx.strokeStyle = '#2a3542';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(pad.l, pad.t);
  ctx.lineTo(pad.l, H - pad.b);
  ctx.lineTo(W - pad.r, H - pad.b);
  ctx.stroke();
  ctx.fillStyle = '#8b9aab';
  ctx.font = '11px sans-serif';
  ctx.fillText(moneyWan(yMax), 4, pad.t + 10);
  ctx.fillText('0', 8, H - pad.b);
  ctx.fillText(shortTime(pts[0].t), pad.l, H - 8);
  ctx.fillText(shortTime(pts[pts.length - 1].t), W - pad.r - 48, H - 8);
  function strokeSeries(getter, dashed) {
    horses.forEach((h, hi) => {
      const color = CURVE_COLORS[hi % CURVE_COLORS.length];
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.setLineDash(dashed ? [6, 4] : []);
      ctx.beginPath();
      pts.forEach((p, i) => {
        const v = getter(p, h);
        const x = xAt(i), y = yAt(v);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
    });
    ctx.setLineDash([]);
  }
  strokeSeries(cumWin, false);
  strokeSeries(cumPla, true);
  horses.forEach((h, hi) => {
    const color = CURVE_COLORS[hi % CURVE_COLORS.length];
    legend.innerHTML += '<span><i style="background:' + color + '"></i>馬 ' + h
      + ' WIN</span><span style="opacity:.85"><i style="background:' + color
      + ';outline:1px dashed ' + color + '"></i>馬 ' + h + ' PLA</span>';
  });
  if (scrubIndex != null && scrubIndex >= 0 && scrubIndex < pts.length) {
    const x = xAt(scrubIndex);
    ctx.strokeStyle = '#e8eef4';
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(x, pad.t);
    ctx.lineTo(x, H - pad.b);
    ctx.stroke();
    ctx.setLineDash([]);
  }
}

function liveLoadCurrent(seq, scene) {
  return seq === state.loadSeq && Number(scene) === Number(state.scene);
}

function clearLiveSceneView() {
  if ($('dataDelay')) $('dataDelay').hidden = true;
  resetPoolIndex('live');
  state.fundReplayAt = null;
  $('board').innerHTML = '<p class="empty">載入中…</p>';
  $('meta').innerHTML = '';
  $('flags').innerHTML = '';
  if ($('countBoard')) $('countBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('liveAnomalyBoard')) $('liveAnomalyBoard').innerHTML = '';
  $('moneyListBoard').innerHTML = '<p class="empty">載入中…</p>';
  $('moneyListMeta').textContent = '';
  if ($('indexShortenBoard')) $('indexShortenBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('indexShortenStats')) $('indexShortenStats').innerHTML = '<p class="empty">載入中…</p>';
  if ($('indexShortenMeta')) $('indexShortenMeta').textContent = '';
  if ($('indexGapBoard')) $('indexGapBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('indexGapStats')) $('indexGapStats').innerHTML = '<p class="empty">載入中…</p>';
  if ($('indexGapMeta')) $('indexGapMeta').textContent = '';
  if ($('cpBoard')) $('cpBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('cpTabs')) $('cpTabs').innerHTML = '';
  if ($('cpMeta')) $('cpMeta').textContent = '';
  state.curve = null;
  state.checkpoints = null;
  state.liveBoard = null;
  state.liveRankPoints = null;
  state.liveIndexBoards = null;
  state.liveAnomalies = null;
  state.liveConsensus = null;
  state.liveOverviewPrev = {};
  state.liveOverviewNext = {};
  if ($('liveOverview')) $('liveOverview').innerHTML = '<p class="empty">載入中…</p>';
  if ($('liveOverviewMeta')) $('liveOverviewMeta').textContent = '';
  if ($('livePoolStrip')) $('livePoolStrip').innerHTML = '';
  if ($('liveMoveList')) $('liveMoveList').innerHTML = '<p class="empty">載入中…</p>';
  state.liveMoneyList = null;
  state.cpLabel = null;
  state.cpLabelPinned = false;
  state.cpFetchSeq += 1;
  drawCurve('curveCanvas', 'curveLegend', null, null);
}

async function loadCurve(seq, scene) {
  seq = seq == null ? state.loadSeq : seq;
  scene = scene == null ? state.scene : scene;
  try {
    const res = await fetch('/api/curves?scene=' + encodeURIComponent(scene));
    const data = await res.json();
    if (!liveLoadCurrent(seq, scene)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.curve = data.series || null;
    const n = (state.curve && state.curve.points) ? state.curve.points.length : 0;
    $('replayScrub').max = String(Math.max(0, n - 1));
    if (!$('replayMode').checked) {
      $('replayScrub').disabled = true;
      state.replayIndex = null;
      drawCurve('curveCanvas', 'curveLegend', state.curve, null);
      $('replayBoard').innerHTML = '';
      $('replayTime').textContent = state.curve
        ? ('點數 ' + n + (state.curve.sealed ? ' · 已封盤可重播' : ''))
        : '';
    } else {
      $('replayScrub').disabled = n < 1;
      scrubReplay(n ? Number($('replayScrub').value) : 0);
    }
  } catch (e) {
    if (!liveLoadCurrent(seq, scene)) return;
    state.curve = null;
    drawCurve('curveCanvas', 'curveLegend', null, null);
    $('replayTime').textContent = '';
  }
}

async function scrubReplay(index) {
  state.replayIndex = index;
  drawCurve('curveCanvas', 'curveLegend', state.curve, index);
  try {
    const res = await fetch(
      '/api/replay?scene=' + encodeURIComponent(state.scene) + '&index=' + encodeURIComponent(index)
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    $('replayTime').textContent = shortTime(data.t) + ' · idx ' + data.index;
    const rows = data.leaderboard || [];
    if (!rows.length) {
      $('replayBoard').innerHTML = '<p class="empty">此時間點無正流入</p>';
      return;
    }
    const comboCol = rows.some((e) => e.delta_combo != null);
    let html = '<table><thead><tr><th>#</th><th>馬</th><th>合計</th><th>ΔWIN</th><th>ΔPLA</th>'
      + (comboCol ? '<th>Δ連贏+位置Q</th>' : '') + '<th>賠率</th></tr></thead><tbody>';
    rows.forEach((e) => {
      html += '<tr><td>' + e.rank + '</td><td>' + e.horse + '</td><td>'
        + moneyWan(e.delta_investment_est) + '</td><td>' + moneyWan(e.delta_win)
        + '</td><td>' + moneyWan(e.delta_pla) + '</td>'
        + (comboCol ? '<td>' + moneyWan(e.delta_combo) + '</td>' : '') + '<td>'
        + fmtOdds(e.odds) + '</td></tr>';
    });
    html += '</tbody></table>';
    $('replayBoard').innerHTML = html;
  } catch (e) {
    $('replayBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
  }
}

function histFinish(boardId) {
  return boardId && boardId.indexOf('hist') === 0 && state.histFinish ? state.histFinish : null;
}
function finishHead(fin) { return fin ? '<th>賽果</th>' : ''; }
function finishText(fin, horse) {
  const place = fin.byHorse[String(horse)];
  if (place == null) return '—';
  if (fin.withdrawn.has(String(horse))) return '退出';
  return place;
}
function finishHit(fin, horse) {
  const n = parseInt(fin.byHorse[String(horse)], 10);
  return n >= 1 && n <= 3;
}
function finishCell(fin, horse) {
  if (!fin) return '';
  return '<td' + (finishHit(fin, horse) ? ' class="finish-hit"' : '') + '>' + finishText(fin, horse) + '</td>';
}
function histLoadCurrent(seq, dateId, scene) {
  return seq === state.histSceneSeq
    && Number(state.histDateId) === Number(dateId)
    && Number(state.histScene) === Number(scene);
}
function paintHistMeta() {
  const dateId = state.histDateId;
  const scene = state.histScene;
  const day = (state.histDays || []).find((d) => Number(d.date_id) === Number(dateId)) || {};
  const sceneRow = (day.scenes || []).find((s) => Number(s.scene_num) === Number(scene)) || {};
  const card = sceneRow.race_card || state.histRaceCard || {};
  if ($('histRaceCard')) {
    $('histRaceCard').innerHTML = raceCardHtml({
      race_day: raceDayLabel(dateId),
      scene: scene,
      post_time: card.post_time,
      venue: card.venue,
      status: card.status || (sceneRow.sealed ? '封盤' : '—'),
    });
  }
  if (!$('histMeta')) return;
  let html = '<span>賽馬日 <strong>' + raceDayLabel(dateId) + '</strong></span>'
    + '<span>場次 <strong>' + scene + '</strong></span>';
  if (state.histFinishText) html += state.histFinishText;
  if (state.histCurveCount != null) {
    html += '<span>曲線點 <strong>' + state.histCurveCount + '</strong></span>';
  }
  $('histMeta').innerHTML = html;
}
function clearHistSceneView() {
  resetPoolIndex('hist');
  loadPoolIndex('hist');
  state.histFundReplayAt = null;
  state.histFinish = null;
  state.histFinishText = '';
  state.histCurve = null;
  state.histCurveCount = null;
  state.histCheckpoints = null;
  state.histCpLabel = null;
  state.histMoneyList = null;
  state.histCandles = null;
  state.histCandlePick = null;
  state.histTimelineKey = null;
  paintHistMeta();
  if ($('histPoolStrip')) $('histPoolStrip').innerHTML = '';
  if ($('histMoneyListBoard')) $('histMoneyListBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('histMoneyListMeta')) $('histMoneyListMeta').textContent = '';
  if ($('histCandleMeta')) $('histCandleMeta').textContent = '';
  if ($('histCandleBanner')) { $('histCandleBanner').hidden = true; $('histCandleBanner').textContent = ''; }
  if ($('histCandleReadout')) $('histCandleReadout').textContent = '';
  if ($('histCandlePools')) $('histCandlePools').innerHTML = '';
  if ($('histCandleHorses')) $('histCandleHorses').innerHTML = '';
  drawHistCandles();
  if ($('histCpTabs')) $('histCpTabs').innerHTML = '';
  if ($('histCpMeta')) $('histCpMeta').textContent = '';
  if ($('histCpBoard')) $('histCpBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('histCumCpTabs')) $('histCumCpTabs').innerHTML = '';
  if ($('histCumCpMeta')) $('histCumCpMeta').textContent = '';
  if ($('histCumCpBoard')) $('histCumCpBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('histConsensusBoard')) $('histConsensusBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('histRankPointsBoard')) $('histRankPointsBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('histRankPointsMeta')) $('histRankPointsMeta').textContent = '';
  if ($('histCountBoard')) $('histCountBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('histIndexShortenBoard')) $('histIndexShortenBoard').innerHTML = '<p class="empty">載入中…</p>';
  if ($('histIndexGapBoard')) $('histIndexGapBoard').innerHTML = '<p class="empty">載入中…</p>';
  drawCurve('histCurveCanvas', 'histCurveLegend', null, null);
  renderRankCurvePicks(true, null);
  drawRankCurve('histRankCurveCanvas', 'histRankCurveLegend', null, null, []);
  renderHistIntervalRail(null, null);
}
async function loadHistFinish(dateId, scene, seq) {
  state.histFinish = null;
  state.histFinishText = '';
  try {
    const res = await fetch('/api/results?scene=' + encodeURIComponent(scene)
      + '&date_id=' + encodeURIComponent(dateId));
    const data = await res.json();
    if (!histLoadCurrent(seq, dateId, scene)) return;
    const rows = data.finish || [];
    if (!res.ok || !rows.length) {
      state.histFinishText = '<span>官方賽果 <strong>尚未取得</strong></span>';
      paintHistMeta();
      return;
    }
    const byHorse = {};
    rows.forEach((row) => { byHorse[String(row.horse)] = row.place_zh; });
    state.histFinish = { byHorse, withdrawn: new Set((data.withdrawn || []).map(String)) };
    const top = rows.slice(0, 4).map((row) => '第' + row.place_zh + '名 ' + row.horse + '號').join('、');
    state.histFinishText = '<span>官方賽果 <strong>' + top + '</strong></span>'
      + (data.incomplete ? '<span class="incomplete-note">資料不完整：封盤賠率與官方最終賠率不符</span>' : '');
    paintHistMeta();
  } catch (e) {
    if (!histLoadCurrent(seq, dateId, scene)) return;
    state.histFinish = null;
    state.histFinishText = '';
    paintHistMeta();
  }
}

function renderCountBoard(targetId, rows) {
  const box = $(targetId);
  if (!rows || !rows.length) {
    box.innerHTML = '<p class="empty">尚無突發流入指數（需要較短間隔的連續快照）</p>';
    return;
  }
  const fin = histFinish(targetId);
  let html = '<table><thead><tr><th>#</th><th>馬</th>' + finishHead(fin) + '<th>次數</th><th>大額</th><th>大額金額</th><th>獨贏賠率</th><th>位置賠率</th></tr></thead><tbody>';
  rows.forEach((e) => {
    const largeCount = e.large_count != null ? e.large_count : 0;
    let largeAmt = '—';
    if (largeCount > 0 && e.last_large_amount != null) {
      largeAmt = moneyWan(e.last_large_amount);
      if (largeCount > 1 && e.max_large_amount != null
          && Number(e.max_large_amount) !== Number(e.last_large_amount)) {
        largeAmt += '（最大 ' + moneyWan(e.max_large_amount) + '）';
      }
    }
    html += '<tr><td>' + e.rank + '</td><td>' + e.horse + '</td>' + finishCell(fin, e.horse) + '<td class="mono">'
      + e.event_count + '</td><td class="mono">' + largeCount
      + '</td><td class="mono">' + largeAmt
      + '</td><td>' + (e.odds_win != null ? e.odds_win : '—')
      + '</td><td>' + (e.odds_pla != null ? e.odds_pla : '—') + '</td></tr>';
  });
  html += '</tbody></table>';
  box.innerHTML = html;
}

function renderLiveAnomalies(rows) {
  const box = $('liveAnomalyBoard');
  if (!rows || !rows.length) {
    box.innerHTML = '<p class="empty">最新一段沒有達到突發金額門檻</p>';
    return;
  }
  const comboCol = rows.some((e) => e.delta_combo != null);
  let html = '<table><thead><tr><th>馬</th><th>時間</th><th>合計</th><th>ΔWIN</th><th>ΔPLA</th>'
    + (comboCol ? '<th>Δ連贏+位置Q</th>' : '') + '<th>大額</th><th>獨贏落飛</th></tr></thead><tbody>';
  rows.forEach((e) => {
    html += '<tr><td>' + e.horse + '</td><td>' + shortTime(e.t) + '</td><td class="mono">'
      + moneyWan(e.amount) + '</td><td class="mono">'
      + moneyWan(e.delta_win) + '</td><td class="mono">' + moneyWan(e.delta_pla) + '</td>'
      + (comboCol ? '<td class="mono">' + moneyWan(e.delta_combo) + '</td>' : '') + '<td>'
      + (e.large_inflow ? ('是 ' + moneyWan(e.amount)) : '否') + '</td><td>'
      + (e.win_odds_shortened ? '是' : '否') + '</td></tr>';
  });
  html += '</tbody></table>';
  box.innerHTML = html;
}

function renderRankPoints(boardId, metaId, data) {
  const box = $(boardId);
  const meta = $(metaId);
  if (!box) return;
  const rows = (data && Array.isArray(data.leaderboard)) ? data.leaderboard : [];
  if (meta) {
    if (!data) {
      meta.textContent = '';
    } else {
      const frozen = data.frozen ? ' · 已封盤，分數已凍結' : '';
      meta.textContent = '參考 · 可用間隔 ' + (data.usable_intervals || 0) + frozen;
    }
  }
  if (!rows.length) {
    box.innerHTML = '<p class="empty">尚無累計分數（需要可用間隔）</p>';
    return;
  }
  if (boardId === 'intervalCumBoard') setIndexTop6('intervalCumTop6', rows);
  const fin = histFinish(boardId);
  state.rankSortLate = state.rankSortLate || {};
  const byLate = !!state.rankSortLate[boardId];
  const shown = byLate
    ? rows.slice().sort((a, b) => (b.late_points || 0) - (a.late_points || 0) || a.rank - b.rank)
    : rows;
  let html = '<button type="button" class="sort-toggle" data-rank-sort>'
    + (byLate ? '改回按全日累計排序' : '按 T-30 後排序') + '</button>'
    + '<table><thead><tr><th>#</th><th>馬</th>' + finishHead(fin)
    + '<th>累計分數</th><th>T-30 後</th><th>獨贏</th></tr></thead><tbody>';
  shown.forEach((e) => {
    html += '<tr><td>' + e.rank + '</td><td>' + e.horse + '</td>' + finishCell(fin, e.horse) + '<td class="mono">'
      + (e.points != null ? e.points : '—') + '</td><td class="mono">'
      + (e.late_points || 0) + '</td><td>'
      + fmtOdds(e.odds_win) + '</td></tr>';
  });
  html += '</tbody></table>';
  box.innerHTML = html;
  const toggle = box.querySelector ? box.querySelector('[data-rank-sort]') : null;
  if (toggle) {
    toggle.onclick = () => {
      state.rankSortLate[boardId] = !byLate;
      renderRankPoints(boardId, metaId, data);
    };
  }
}

function moneyMark(mark) {
  if (mark === 'large') return '<span class="ml-mark ml-large">大額</span>';
  if (mark === 'burst') return '<span class="ml-mark ml-burst">突發</span>';
  return '';
}
function moneyWan(n) {
  if (n == null || Number.isNaN(n)) return '—';
  const x = Number(n);
  const wan = Math.round(Math.abs(x) / 1000) / 10;
  if (!wan) return '0';
  const text = wan.toLocaleString('en-HK', { minimumFractionDigits: 0, maximumFractionDigits: 1 });
  return (x < 0 ? '-' : '') + text;
}
function moneyFlow(n) {
  if (n == null) return '—';
  return (Math.round(n) > 0 ? '+' : '') + moneyWan(n);
}
function moneyCell(label, main, sub, cell, extra) {
  const mark = cell && cell.mark;
  return '<td class="ml-cell' + (mark ? ' ml-on-' + mark : '') + (extra ? ' ' + extra : '') + '" data-label="' + label + '">'
    + '<span class="ml-main mono">' + main + '</span>'
    + '<span class="ml-sub mono">' + sub + moneyMark(mark) + '</span></td>';
}
function comboHalfInflow(cell) {
  if (!cell || cell.inflow == null) return null;
  return cell.inflow / 2;
}
function comboCell(label, cell, pool, threshold, largeThreshold) {
  if (!cell || cell.share == null || !pool) return moneyCell(label, '—', '', null);
  const inflow = comboHalfInflow(cell);
  let mark = null;
  if (inflow != null && threshold && inflow >= threshold) {
    mark = largeThreshold && inflow > largeThreshold ? 'large' : 'burst';
  }
  return moneyCell(label, moneyWan(comboMoney(cell, pool)), inflow == null ? '—' : moneyFlow(inflow), { mark });
}
function comboMoney(cell, pool) {
  if (!cell || cell.share == null || !pool) return 0;
  return cell.share / 2 * pool;
}
function horsePoolParts(row, pools) {
  return [
    ['獨贏', 'win', row.win && row.win.money || 0],
    ['位置', 'pla', row.pla && row.pla.money || 0],
    ['連贏', 'qin', comboMoney(row.qin, pools.QIN)],
    ['位置Q', 'qpl', comboMoney(row.qpl, pools.QPL)],
    ['孖寶上', 'up', row.dbl_up && row.dbl_up.money || 0],
    ['孖寶下', 'down', row.dbl_down && row.dbl_down.money || 0],
  ].filter((part) => part[2] > 0);
}
function renderPoolChart(rows, pools) {
  const items = (rows || []).slice().sort((a, b) => Number(a.horse) - Number(b.horse));
  if (!items.length) return '';
  const partsByHorse = items.map((row) => horsePoolParts(row, pools || {}));
  const legend = [];
  partsByHorse.forEach((parts) => parts.forEach((part) => {
    if (!legend.some((item) => item[1] === part[1])) legend.push(part);
  }));
  if (!legend.length) return '';
  let max = 0;
  partsByHorse.forEach((parts) => {
    const total = parts.reduce((sum, part) => sum + part[2], 0);
    if (total > max) max = total;
  });
  if (max <= 0) max = 1;
  let html = '<div class="pool-chart" aria-label="每匹馬一條彩池分布">';
  html += '<div class="pool-chart-legend">' + legend.map((item) => '<span class="pool-key pool-' + item[1] + '">' + item[0] + '</span>').join('') + '</div>';
  html += '<div class="pool-chart-plot">';
  items.forEach((row, index) => {
    const parts = partsByHorse[index];
    const total = parts.reduce((sum, part) => sum + part[2], 0);
    html += '<div class="pool-chart-col"><div class="pool-chart-bars" title="' + row.horse + '">';
    parts.forEach((part) => {
      const h = Math.max(1, Math.round(part[2] / max * 84));
      html += '<i class="pool-bar pool-' + part[1] + '" style="height:' + h + 'px" title="' + part[0] + ' ' + moneyWan(part[2]) + '"></i>';
    });
    html += '</div><span>' + row.horse + '</span><span class="mono">' + moneyWan(total) + '</span></div>';
  });
  return html + '</div></div>';
}
function poolTotalText(label, value) {
  return '<span>' + label + ' <strong>' + (value == null ? '—' : moneyWan(value)) + '</strong></span>';
}
function paintPoolStrip(stripId, data) {
  const box = $(stripId);
  if (!box) return;
  const pools = (data && data.pools) || {};
  const dbl = (data && data.double) || {};
  box.innerHTML = [
    '<span>金額單位：萬</span>',
    poolTotalText('獨贏', pools.WIN),
    poolTotalText('位置', pools.PLA),
    poolTotalText('連贏', pools.QIN),
    poolTotalText('位置Q', pools.QPL),
    poolTotalText('孖寶', pools.DBL != null ? pools.DBL : dbl.up_pool),
  ].join('');
}
function marketRankText(row) {
  return row && row.market_rank != null ? ('市場熱門名次 第 ' + row.market_rank) : '市場熱門名次 —';
}
function fundPoolText(label, value) {
  const text = value == null || Number.isNaN(Number(value))
    ? '—'
    : Math.round(Number(value)).toLocaleString('en-HK');
  return '<span>' + label + ' <b>' + text + '</b></span>';
}
function fundScoreCell(cell) {
  if (!cell) return '<td class="score">—</td>';
  const mark = cell.mark;
  const cls = ['score'];
  if (mark === 'large') cls.push('severe');
  else if (mark === 'burst') cls.push('anom');
  if (mark === 'burst' || mark === 'large') cls.push('burst');
  return '<td class="' + cls.join(' ') + '">' + (cell.score_text || '—') + '</td>';
}
function fundMoveTag(move) {
  if (move === 'fly') return '▲';
  if (move === 'back') return '▼';
  if (move === 'flat') return '-';
  return '';
}
function fundOddsCell(odds, move) {
  const tag = fundMoveTag(move);
  const kind = move === 'fly' || move === 'back' ? move : '';
  const cls = 'fund-odds odds' + (kind ? (' ' + kind) : '');
  const tagCls = move === 'flat' ? 'tag flat' : 'tag';
  return '<td class="' + cls + '">' + (odds == null || odds === '' ? '—' : fmtFundOdds(odds))
    + (tag ? '<span class="' + tagCls + '">' + tag + '</span>' : '') + '</td>';
}
function fundSortState(hist) {
  const key = hist ? 'hist' : 'live';
  if (!state.fundSort) state.fundSort = {};
  if (!state.fundSort[key]) state.fundSort[key] = { key: 'combined', dir: 'desc' };
  return state.fundSort[key];
}
function fundSortValue(row, key) {
  if (key === 'horse') return Number(row.horse);
  if (key === 'name') return row.name || '';
  if (key === 'odds_win') return row.odds_win;
  if (key === 'odds_pla') return row.odds_pla;
  if (key === 'odds_win_ref') return row.odds_win_ref;
  if (key === 'combined_ref') return row.combined_ref && row.combined_ref.score;
  const cell = row[key];
  if (cell && typeof cell === 'object') return cell.score;
  return cell;
}
function fundSortedRows(rows, sort) {
  const key = (sort && sort.key) || 'combined';
  const dir = (sort && sort.dir) === 'asc' ? 1 : -1;
  return rows.slice().sort((a, b) => {
    const av = fundSortValue(a, key);
    const bv = fundSortValue(b, key);
    const aEmpty = av == null || av === '';
    const bEmpty = bv == null || bv === '';
    if (aEmpty && bEmpty) return Number(a.horse) - Number(b.horse);
    if (aEmpty) return 1;
    if (bEmpty) return -1;
    if (typeof av === 'string' || typeof bv === 'string') {
      const cmp = String(av).localeCompare(String(bv), 'zh-Hant');
      return cmp ? cmp * dir : Number(a.horse) - Number(b.horse);
    }
    if (av === bv) return Number(a.horse) - Number(b.horse);
    return av > bv ? dir : -dir;
  });
}
function fundMeasureText(text, style) {
  const canvas = fundMeasureText.canvas || (fundMeasureText.canvas = document.createElement('canvas'));
  const ctx = canvas.getContext('2d');
  const value = String(text || '');
  if (!ctx || !style) return value.length * 14;
  ctx.font = [style.fontStyle, style.fontWeight, style.fontSize, style.fontFamily].filter(Boolean).join(' ');
  return ctx.measureText(value).width;
}
function fitFundNameColumn(table) {
  if (!table || table.classList.contains('compact')) return;
  const bodyCell = table.querySelector('tbody .horse-name');
  const headCell = table.querySelector('thead .horse-name');
  const bodyStyle = getComputedStyle(bodyCell || table);
  const headStyle = getComputedStyle(headCell || bodyCell || table);
  let textW = fundMeasureText(((headCell && headCell.textContent) || '馬名').trim(), headStyle);
  table.querySelectorAll('tbody .horse-name').forEach((cell) => {
    textW = Math.max(textW, fundMeasureText((cell.textContent || '').trim(), bodyStyle));
  });
  const pad = (parseFloat(bodyStyle.paddingLeft) || 0) + (parseFloat(bodyStyle.paddingRight) || 0);
  const border = (parseFloat(bodyStyle.borderLeftWidth) || 0) + (parseFloat(bodyStyle.borderRightWidth) || 0);
  table.style.setProperty('--fund-name-col', Math.ceil(textW + pad + border + 2) + 'px');
}
function fitAllFundNameColumns() {
  document.querySelectorAll('table.funds').forEach((table) => fitFundNameColumn(table));
}
function fundSortHead(label, key, sort, extraClass) {
  const active = sort.key === key;
  const mark = active ? (sort.dir === 'asc' ? ' ↑' : ' ↓') : '';
  return '<th class="' + (extraClass || '') + '"><button type="button" class="fund-sort" data-fund-sort="'
    + key + '">' + label + mark + '</button></th>';
}
function fundPickHtml(item, hasResults, showCount) {
  const horse = item && item.horse != null ? String(item.horse) : '';
  const place = hasResults && item ? item.finish_place : null;
  let cls = 'fund-pick ringed';
  let mark = '';
  if (place === 1) { cls += ' p1'; mark = 'W'; }
  else if (place === 2) { cls += ' p2'; mark = 'P'; }
  else if (place === 3) { cls += ' p3'; mark = 'Q'; }
  else if (place === 4) { cls += ' p4'; }
  const count = showCount && item && item.event_count != null
    ? '<span class="fund-burst-n" title="突發次數">' + item.event_count + '次</span>' : '';
  return '<span class="fund-pick-wrap"><span class="' + cls + '">'
    + (mark ? '<i class="mark">' + mark + '</i>' : '') + horse + '</span>' + count + '</span>';
}
function fundIndexBoards(summary) {
  const boards = (summary && summary.boards) || [];
  if (boards.length) return boards;
  return [
    { key: 'consensus', title: '綜合指數', picks: (summary && summary.consensus) || [] },
    { key: 'shorten', title: '落飛指數', picks: (summary && summary.shorten) || [] },
  ];
}
function fundIndexView(hist) {
  const key = hist ? 'hist' : 'live';
  if (!state.fundIndexView) state.fundIndexView = {};
  if (!state.fundIndexView[key]) state.fundIndexView[key] = { selected: ['consensus'], menu: false };
  return state.fundIndexView[key];
}
function fundIndexChosen(boards, view) {
  const chosen = boards.filter((board) => view.selected.includes(board.key));
  return chosen.length ? chosen : boards.slice(0, 1);
}
const fundRates = { data: null, at: 0, busy: false };
function fundRatesFor(key) {
  return (fundRates.data && fundRates.data.boards && fundRates.data.boards[key]) || null;
}
function fundRatesHtml(key) {
  const cells = fundRatesFor(key);
  if (!cells) return '';
  return '<span class="fund-rates" aria-label="' + fundRates.data.checkpoint + ' 入圍率">'
    + fundRates.data.metrics.map((m) => {
      const c = cells[m.id] || {};
      const has = c.sample > 0 && c.rate != null;
      const tip = m.label_zh + '：' + m.rule_zh + (has ? '（' + c.hits + '/' + c.sample + ' ' + m.unit_zh + '）' : '（沒有數據）');
      return '<span class="fund-rate" title="' + tip + '"><span>' + m.short_zh + '</span><strong>'
        + (has ? Math.round(c.rate * 100) + '%' : '—') + '</strong></span>';
    }).join('') + '</span>';
}
function fundRateNoteHtml() {
  const d = fundRates.data;
  const vers = d.scoring_versions || [];
  const ver = vers.map((v) => 'v' + v.version + (vers.length > 1 ? '（' + v.n_races + '）' : '')).join('、');
  const old = vers.some((v) => v.version !== d.current_scoring_version) ? '，現行 v' + d.current_scoring_version : '';
  const tip = d.metrics.map((m) => m.short_zh + '：' + m.rule_zh).join('；');
  return '<span class="fund-index-note fund-rate-note" title="' + tip + '">' + d.checkpoint + ' 入圍率 · '
    + d.n_races + ' 場 · 計分 ' + ver + old + '<br>獨贏、位置取頭2，連贏、QP取頭3</span>';
}
async function loadFundRates() {
  if (fundRates.busy || Date.now() - fundRates.at < 600000) return;
  fundRates.busy = true;
  fundRates.at = Date.now();
  try {
    const res = await fetch('/api/index-rates');
    if (!res.ok) throw new Error(res.statusText);
    const data = await res.json();
    if (JSON.stringify(data) === JSON.stringify(fundRates.data)) return;
    fundRates.data = data;
    document.querySelectorAll('.fund-summary').forEach((el) => {
      const box = el.parentElement;
      if (!box || !box.fundArgs || !el.querySelector('[data-fund-index-toggle]')) return;
      const hist = box.id === 'histMoneyListBoard';
      patchFundHtml(el, fundSummaryHtml(box.fundArgs[0], hist), true);
      bindFundIndexControls(box, ...box.fundArgs, hist);
    });
  } catch (e) {
    fundRates.at = Date.now() - 540000;
  } finally {
    fundRates.busy = false;
  }
}
function fundSummaryHtml(data, hist) {
  const summary = (data && data.index_summary) || {};
  const hasResults = !!summary.has_results;
  const boards = fundIndexBoards(summary);
  const view = fundIndexView(!!hist);
  const chosen = fundIndexChosen(boards, view);
  const picks = (rows, showCount) => (rows || []).map((item) => fundPickHtml(item, hasResults, showCount)).join('')
    || '<span class="fund-pick">—</span>';
  const scope = hist ? 'hist' : 'live';
  let html = '<div class="fund-summary"><div class="fund-index-bar"><div class="fund-index-pick">'
    + '<button type="button" class="fund-index-btn" data-fund-index-toggle="' + scope + '" aria-expanded="' + !!view.menu + '">'
    + (view.menu ? '完成' : '選擇指數（' + chosen.length + '）') + ' <span class="chev">' + (view.menu ? '▴' : '▾') + '</span></button></div>'
    + (view.menu ? '<span class="fund-index-note">可多選，至少保留一個</span>'
      : chosen.some((board) => fundRatesFor(board.key)) ? fundRateNoteHtml() : '') + '</div>';
  if (view.menu) {
    html += '<div class="fund-index-menu" role="group" aria-label="選擇指數" data-fund-index-menu="' + scope + '">'
      + boards.map((board) => {
        const on = chosen.includes(board);
        return '<button type="button" role="checkbox" aria-checked="' + on + '" data-fund-index="' + board.key + '"'
          + (on ? ' class="active"' : '') + (on && chosen.length === 1 ? ' aria-disabled="true" title="至少保留一個"' : '')
          + '><span class="tick" aria-hidden="true">' + (on ? '✓' : '') + '</span>' + board.title + '</button>';
      }).join('')
      + '</div>';
  }
  chosen.forEach((board) => {
    const rates = fundRatesHtml(board.key);
    html += '<div class="fund-summary-row' + (rates ? ' has-rates' : '') + '" data-fund-board="' + board.key + '">'
      + '<b class="fund-index-label">' + board.title + '</b>'
      + '<span class="fund-picks">' + picks(board.picks, board.key === 'sudden') + '</span>' + rates + '</div>';
  });
  return html + '</div>';
}
function bindFundIndexControls(box, data, boardId, metaId, detailId, hist) {
  const view = fundIndexView(!!hist);
  const repaint = () => renderFundBoard(data, boardId, metaId, detailId, true);
  const toggle = box.querySelector('[data-fund-index-toggle]');
  if (toggle) {
    toggle.onclick = (event) => {
      event.stopPropagation();
      view.menu = !view.menu;
      repaint();
    };
  }
  box.querySelectorAll('[data-fund-index]').forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();
      const key = btn.getAttribute('data-fund-index');
      const now = fundIndexChosen(fundIndexBoards((data && data.index_summary) || {}), view).map((b) => b.key);
      if (!now.includes(key)) view.selected = now.concat(key);
      else if (now.length > 1) view.selected = now.filter((k) => k !== key);
      else return;
      repaint();
    };
  });
}
function fundTimelineState(hist) {
  if (!state.fundTimeline) state.fundTimeline = {};
  const key = hist === 'index' || hist === 'hindex' ? hist : hist ? 'hist' : 'live';
  if (!state.fundTimeline[key]) state.fundTimeline[key] = { node: null, busy: false, again: false, data: null };
  return state.fundTimeline[key];
}
function fundReplayTarget(hist) {
  if (hist === 'index' || hist === 'hindex') return indexFramesOf(hist).at;
  return hist ? state.histFundReplayAt : state.fundReplayAt;
}
function fundTimelineIndex(frames, at) {
  if (!at) return frames.length - 1;
  let idx = 0;
  for (let i = 0; i < frames.length; i++) {
    if (frames[i] <= at) idx = i; else break;
  }
  return idx;
}
function fundTimelineHtml(data, hist) {
  const tl = data && data.timeline;
  const frames = (tl && tl.frames) || [];
  if (!frames.length) return data && !data.sealed ? '<div class="fund-replay">臨場即時更新</div>' : '';
  const nav = fundTimelineState(hist);
  const at = fundReplayTarget(hist);
  const idx = fundTimelineIndex(frames, at);
  const nodes = tl.nodes || [];
  const live = !data.sealed;
  let active = nodes.find((n) => n.key === nav.node && n.fetched_at === frames[idx]);
  if (!active && (at || !live)) {
    const hits = nodes.filter((n) => n.fetched_at === frames[idx]);
    active = hits[hits.length - 1];
  }
  let passed = null;
  if (at || !live) nodes.forEach((n) => { if (n.fetched_at && n.fetched_at <= frames[idx]) passed = n; });
  let html = '<div class="fund-replay" data-fund-replay="' + (hist === 'index' || hist === 'hindex' ? hist : hist ? 'hist' : 'live') + '">'
    + '<div class="fund-nodes">';
  nodes.forEach((n) => {
    const ready = n.status === 'ready';
    const cls = active === n ? ' class="active"' : (passed === n ? ' class="passed"' : '');
    const tip = ready ? shortTime(n.fetched_at) : (n.status === 'pending' ? '尚未到達' : '沒有資料');
    html += '<button type="button" data-fund-node="' + n.key + '"' + cls + ' title="' + tip + '"'
      + ' aria-pressed="' + (active === n) + '"' + (ready ? '' : ' disabled') + '>' + n.label + '</button>';
  });
  html += '</div><div class="fund-step">'
    + '<button type="button" data-fund-step="-1" aria-label="上一幀" title="上一幀"' + (idx <= 0 ? ' disabled' : '') + '>◀</button>'
    + '<div class="fund-now" aria-live="polite"><strong>' + shortTime(frames[idx]) + '</strong>'
    + '<span>' + (active ? active.label + ' · ' : '') + '第 ' + (idx + 1) + '／' + frames.length + ' 幀'
    + (nav.busy ? ' · 載入中' : '') + '</span></div>'
    + '<button type="button" data-fund-step="1" aria-label="下一幀" title="下一幀"' + (idx >= frames.length - 1 ? ' disabled' : '') + '>▶</button>';
  if (live && at) html += '<button type="button" class="fund-live" data-fund-live="1">回到即時</button>';
  html += '</div><div class="fund-replay-note">'
    + (live && !at ? '臨場即時更新 · ' : '')
    + (tl.anchor === 'scheduled' ? '封盤前節點按表定開跑時間 · ' : '')
    + (hist === 'index' ? '棒形圖和區間資金逐幀更新，累計排名只在節點更新'
      : hist === 'hindex' ? '棒形圖逐幀更新，累計排名只在節點更新' : '顯示該時刻的累計投注額和分數') + '</div></div>';
  return html;
}
const FUND_FRAME_CELLS = ['combined_ref', 'combined', 'win', 'pla', 'qin', 'qpl'];
const fundFramesState = { live: { key: '', doc: null, tries: 0, timer: 0 }, hist: { key: '', doc: null, tries: 0, timer: 0 } };
function fundFramesKey(data) {
  return data && data.date_id != null && data.scene_num != null ? data.date_id + ':' + data.scene_num : '';
}
function fundFramesMatch(doc, data) {
  const a = doc && doc.timeline && doc.timeline.frames;
  const b = data && data.timeline && data.timeline.frames;
  return !!(data && data.sealed && a && b && a.length === b.length && a.length === doc.frames.length
    && a[0] === b[0] && a[a.length - 1] === b[b.length - 1]
    && doc.timeline.anchor_at === data.timeline.anchor_at);
}
function fundFramesFor(data, hist) {
  const st = fundFramesState[hist ? 'hist' : 'live'];
  return st.doc && st.key === fundFramesKey(data) && fundFramesMatch(st.doc, data) ? st.doc : null;
}
async function preloadFundFrames(data, hist) {
  const st = fundFramesState[hist ? 'hist' : 'live'];
  const key = data && data.sealed && data.timeline && (data.timeline.frames || []).length > 1 ? fundFramesKey(data) : '';
  const sig = key ? key + '@' + data.timeline.frames.length + '@' + data.timeline.anchor_at : '';
  if (st.sig === sig && (data.replay || st.loading || Date.now() - st.at < 30000)) return;
  clearTimeout(st.timer);
  if (st.sig !== sig) st.doc = null;
  st.key = key; st.sig = sig; st.tries = 0; st.at = Date.now();
  st.token = (st.token || 0) + 1;
  st.loading = false;
  if (key) await fetchFundFrames(st, st.token, data);
}
function requestFundFrames(dateId, scene) {
  return fetch('/api/fund-frames?scene=' + encodeURIComponent(scene) + '&date_id=' + encodeURIComponent(dateId))
    .then((res) => res.ok ? res.json() : null).catch(() => null);
}
function earlyFundFrames(dateId, scene) {
  const st = fundFramesState.hist;
  const key = dateId + ':' + scene;
  if (st.key === key && (st.doc || st.loading)) return;
  st.early = { key: key, p: requestFundFrames(dateId, scene) };
}
function fetchFundFrames(st, sig, data) {
  st.wait = loadFundFrames(st, sig, data);
  return st.wait;
}
async function loadFundFrames(st, sig, data) {
  st.loading = true;
  const early = st.early && st.early.key === fundFramesKey(data) ? st.early.p : null;
  st.early = null;
  const doc = await (early || requestFundFrames(data.date_id, data.scene_num));
  if (st.token !== sig) return;
  st.loading = false;
  if (doc && doc.ready) {
    st.doc = fundFramesMatch(doc, data) ? doc : null;
    const trend = flowTrends[st === fundFramesState.hist ? 'hist' : 'live'];
    if (st.doc && trend && trend.data && trend.el.isConnected) syncFlowTrend(trend.el.parentNode, trend.data, trend.hist, trend.detailId);
    return;
  }
  if (doc) st.doc = null;
  if (doc && !doc.pending) return;
  if (++st.tries > 20) return;
  st.timer = setTimeout(() => { if (st.token === sig) fetchFundFrames(st, sig, data); }, 15000);
}
function unpackFundFrame(doc, idx) {
  const f = doc.frames[idx];
  const replay = idx < doc.frames.length - 1;
  const places = doc.places || {};
  const names = doc.names || {};
  const rows = f[9].map((r) => {
    const row = {
      horse: r[0], name: names[r[0]], odds_win: r[1], odds_pla: r[2], odds_win_ref: r[3],
      odds_win_ref_move: r[4], win_move: r[5], pla_move: r[6],
    };
    FUND_FRAME_CELLS.forEach((k, i) => {
      const c = r[7 + i];
      row[k] = c ? { score: c[0], score_text: c[1], mark: c[2] } : null;
    });
    return row;
  });
  const boards = doc.boards.map((b, i) => ({
    key: b[0], title: b[1],
    picks: f[10][i].map((p) => ({ horse: p[0], event_count: p[1], finish_place: places[p[0]] == null ? null : places[p[0]] })),
  }));
  return {
    date_id: doc.date_id, scene_num: doc.scene_num, sealed: true, score_rule_zh: '1萬＝0.1分',
    timeline: doc.timeline, as_of: f[0], replay: replay, replay_at: f[1], ref_at: f[2], ref_rule_zh: f[3],
    threshold: f[4], window: f[5], has_combos: f[6], empty_reason: f[7],
    pools: { WIN: f[8][0], PLA: f[8][1], QIN: f[8][2], QPL: f[8][3] },
    rows: rows,
    index_summary: { boards: boards, has_results: Object.keys(places).length > 0 },
  };
}
// Bring ``from`` in line with ``to``, touching only what changed.
function patchFundNode(from, to) {
  if (from.id === 'flowTrend' || from.id === 'histFlowTrend') return;
  if (from.nodeType !== to.nodeType || from.nodeName !== to.nodeName) {
    from.replaceWith(to);
    return;
  }
  if (from.nodeType !== 1) {
    if (from.nodeValue !== to.nodeValue) from.nodeValue = to.nodeValue;
    return;
  }
  if (from.isEqualNode(to)) return;
  const moving = from.classList.contains('fund-bar') || (from.parentElement && from.parentElement.classList.contains('fund-bar'));
  for (const attr of Array.from(from.attributes)) {
    if (attr.name === 'style' && (from.nodeName === 'TABLE' || moving)) continue;
    if (!to.hasAttribute(attr.name)) from.removeAttribute(attr.name);
  }
  for (const attr of Array.from(to.attributes)) {
    if (from.getAttribute(attr.name) !== attr.value) from.setAttribute(attr.name, attr.value);
  }
  patchFundChildren(from, to);
}
function patchFundChildren(from, to) {
  const next = Array.from(to.childNodes);
  if (from.nodeName === 'TBODY') {
    const byHorse = new Map();
    Array.from(from.children).forEach((tr) => byHorse.set(tr.getAttribute('data-horse'), tr));
    next.forEach((tr, i) => {
      const old = byHorse.get(tr.getAttribute('data-horse'));
      const here = from.children[i] || null;
      if (old && old !== here) from.insertBefore(old, here);
      else if (!old) from.insertBefore(tr.cloneNode(true), here);
    });
  }
  next.forEach((node, i) => {
    const old = from.childNodes[i];
    if (old) patchFundNode(old, node); else from.appendChild(node);
  });
  while (from.childNodes.length > next.length) from.removeChild(from.lastChild);
}
function patchFundHtml(el, html, outer) {
  const tpl = document.createElement('template');
  tpl.innerHTML = html;
  if (outer) patchFundNode(el, tpl.content.firstChild);
  else patchFundChildren(el, tpl.content);
}
function bindFundTimeline(box, data, hist) {
  const bar = box.querySelector('[data-fund-replay]');
  if (!bar) return;
  const nav = fundTimelineState(hist);
  nav.data = data;
  const tl = data.timeline;
  const frames = tl.frames;
  const repaint = () => {
    const old = box.querySelector('[data-fund-replay]');
    if (!old) return;
    const focused = old.contains(document.activeElement) ? document.activeElement : null;
    const attr = focused && ['data-fund-step', 'data-fund-node'].find((a) => focused.hasAttribute(a));
    const sel = attr ? '[' + attr + '="' + focused.getAttribute(attr) + '"]' : null;
    patchFundHtml(old, fundTimelineHtml(data, hist), true);
    bindFundTimeline(box, data, hist);
    const again = sel && box.querySelector(sel);
    if (again && !again.disabled) again.focus({ preventScroll: true });
  };
  const go = async (idx, node) => {
    const at = idx >= frames.length - 1 ? null : frames[idx];
    nav.node = node || null;
    if (hist === 'index' || hist === 'hindex') { const f = indexFramesOf(hist); f.at = at; showIndexFrame(idx, f); return; }
    if (hist) state.histFundReplayAt = at; else state.fundReplayAt = at;
    if (nav.busy) { nav.again = true; repaint(); return; }
    let doc = fundFramesFor(data, hist);
    const pre = fundFramesState[hist ? 'hist' : 'live'];
    if (!doc && pre.loading && pre.wait && pre.key === fundFramesKey(data)) {
      // Frames are on their way: wait for them before asking the server per frame.
      nav.busy = true;
      repaint();
      await pre.wait;
      nav.busy = false;
      nav.again = false;
      const target = fundReplayTarget(hist);
      idx = fundTimelineIndex(frames, target);
      doc = fundFramesFor(data, hist);
    }
    if (doc) {
      const frame = unpackFundFrame(doc, idx);
      if (hist) {
        if (!histMoneyListCurrent(state.histSceneSeq, state.histDateId, state.histScene)
            || Number(doc.scene_num) !== Number(state.histScene) || Number(doc.date_id) !== Number(state.histDateId)) return;
        renderFundBoard(frame, 'histMoneyListBoard', 'histMoneyListMeta', 'histFundHorseDetail', true);
      } else {
        if (Number(doc.scene_num) !== Number(state.scene)) return;
        state.liveFundBoard = frame;
        renderFundBoard(frame, 'moneyListBoard', 'moneyListMeta', 'fundHorseDetail', true);
      }
      return;
    }
    nav.busy = true;
    repaint();
    try {
      do {
        nav.again = false;
        if (hist) await loadHistMoneyList(state.histSceneSeq, state.histDateId, state.histScene);
        else await loadMoneyList(state.loadSeq, state.scene);
      } while (nav.again);
    } finally {
      nav.busy = false;
      const now = box.querySelector('[data-fund-replay]');
      if (now && nav.data) {
        patchFundHtml(now, fundTimelineHtml(nav.data, hist), true);
        bindFundTimeline(box, nav.data, hist);
      }
    }
  };
  bar.querySelectorAll('[data-fund-node]').forEach((btn) => {
    btn.onclick = () => {
      const node = tl.nodes.find((n) => n.key === btn.getAttribute('data-fund-node'));
      if (node && node.fetched_at) go(fundTimelineIndex(frames, node.fetched_at), node.key);
    };
  });
  bar.querySelectorAll('[data-fund-step]').forEach((btn) => {
    btn.onclick = () => {
      const idx = fundTimelineIndex(frames, fundReplayTarget(hist)) + Number(btn.getAttribute('data-fund-step'));
      if (idx >= 0 && idx < frames.length) go(idx, null);
    };
  });
  const back = bar.querySelector('[data-fund-live]');
  if (back) back.onclick = () => go(frames.length - 1, null);
}
// Compact funds table: touch phones held upright only.
const FUND_COMPACT_MQ = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(max-width: 599px) and (orientation: portrait)') : null;
function fundCompact() {
  if (!FUND_COMPACT_MQ || !FUND_COMPACT_MQ.matches) return false;
  return navigator.maxTouchPoints > 0 || window.matchMedia('(any-pointer: coarse)').matches;
}
function syncFundLayout() {
  const compact = fundCompact();
  document.querySelectorAll('table.funds').forEach((table) => {
    if (table.classList.contains('compact') === compact) return;
    const box = table.closest('.fund-wrap').parentElement;
    if (!box.fundArgs) return;
    const detail = $(box.fundArgs[3] || 'fundHorseDetail');
    const kept = detail && !detail.hidden ? Array.from(detail.childNodes) : null;
    renderFundBoard(...box.fundArgs);
    if (kept) { detail.replaceChildren(...kept); detail.hidden = false; }
  });
}
function fmtFundOddsShort(n) {
  const text = fmtFundOdds(n);
  return Number(n) >= 10 && text.endsWith('.0') ? text.slice(0, -2) : text;
}
function fundCompactHead(label, key, sort) {
  const mark = sort.key === key ? (sort.dir === 'asc' ? '↑' : '↓') : '';
  return '<button type="button" class="fund-sort" data-fund-sort="' + key + '">' + label + mark + '</button>';
}
function fundCompactOdds(odds, move, cls) {
  const tag = fundMoveTag(move);
  const kind = move === 'fly' || move === 'back' ? ' ' + move : '';
  return '<span class="fund-line ' + cls + kind + '">' + fmtFundOddsShort(odds)
    + (tag ? '<span class="fund-tag">' + tag + '</span>' : '') + '</span>';
}
function fundCompactTable(rows, sort, combos) {
  const widths = combos ? [96, 56, 46, 43, 43, 43, 43] : [120, 70, 60, 60, 60];
  const total = widths.reduce((a, b) => a + b, 0);
  const cols = [['賠率', 'odds_win'], ['熱錢', 'combined'], ['獨贏', 'win'], ['位置', 'pla']]
    .concat(combos ? [['連贏', 'qin'], ['QP', 'qpl']] : []);
  let html = '<div class="fund-wrap compact"><table class="funds compact"><colgroup>'
    + widths.map((w) => '<col style="width:' + (w / total * 100).toFixed(2) + '%">').join('')
    + '</colgroup><thead><tr><th><div class="fund-pair">' + fundCompactHead('#', 'horse', sort)
    + fundCompactHead('馬名', 'name', sort) + '</div></th>'
    + cols.map((c) => '<th>' + fundCompactHead(c[0], c[1], sort) + '</th>').join('')
    + '</tr></thead><tbody>';
  rows.forEach((row) => {
    html += '<tr data-horse="' + row.horse + '"><td class="fund-who">'
      + '<button type="button" class="horse-link" data-fund-horse="' + row.horse + '"><b>' + row.horse + '</b><span>'
      + (row.name || '') + '</span></button></td>'
      + '<td>' + fundCompactOdds(row.odds_win, row.win_move, 'win') + fundCompactOdds(row.odds_pla, row.pla_move, 'pla') + '</td>'
      + cols.slice(1).map((c) => fundScoreCell(row[c[1]])).join('') + '</tr>';
  });
  return html + '</tbody></table></div>';
}
function fundScoreText(score) {
  const one = Math.round(Math.abs(score) * 10 + 1e-9) / 10;
  return one < 10 ? one.toFixed(1) : String(Math.round(Math.abs(score)));
}
function fundPctText(v) {
  const p = Math.abs(v) * 100;
  return p < 9.95 ? p.toFixed(1) : String(Math.round(p));
}
function fundSignedText(v) {
  const t = fundPctText(v);
  return t === '0.0' ? '0' : (v > 0 ? '+' : '-') + t;
}
// Share of the segment's inflow against the share held when it began.
function fundSegment(list, seg) {
  if (!seg || !seg.flows) return null;
  const rows = list.filter((row) => row.flow != null);
  const inflow = rows.reduce((a, r) => a + r.flow, 0);
  const held = rows.reduce((a, r) => a + r.held, 0);
  if (inflow <= 0 || held <= 0) return null;
  const by = {};
  let top = 0;
  rows.forEach((r) => {
    const share = r.flow / inflow, base = r.held / held;
    const lean = share - base;
    by[r.horse] = { share: share, base: base, lean: lean, times: base > 0 ? share / base : null, flow: r.flow, horse: r.horse };
    top = Math.max(top, Math.abs(lean));
  });
  return { by: by, inflow: inflow, growth: inflow / held, top: Math.max(top, 0.05) };
}
function fundLeanClass(s) {
  if (!s || Math.abs(s.lean) < 0.005) return '';
  if (s.lean < 0) return ' low';
  return s.times != null && s.times >= 1.5 ? ' hot' : ' high';
}
function fundSegmentSpan(seg) {
  return seg.label + ' → ' + (seg.to || shortTime(seg.end));
}
function fundSegmentHead(seg, sum) {
  if (!seg) return '<div class="fund-seg-head"><b>間隔段流入</b><span>已是時間軸第一幀</span></div>';
  const span = fundSegmentSpan(seg);
  let html = '<div class="fund-seg-head"><b>' + span + ' 流入</b><span>' + shortTime(seg.from) + '–' + shortTime(seg.end);
  if (!sum) return html + '</span><span>這段沒有可用的新增資金</span></div>';
  html += ' · 共 ' + moneyWan(sum.inflow) + ' 萬 · 彩池 +' + (sum.growth * 100).toFixed(1) + '%</span>';
  const weak = sum.growth < 0.03;
  if (weak) html += '<span class="fund-seg-weak">彩池增幅不足 3%，傾向僅供參考</span>';
  const lead = Object.values(sum.by).filter((s) => s.lean >= 0.005).sort((a, b) => b.lean - a.lean).slice(0, 3);
  if (lead.length) {
    html += '<span class="fund-seg-lead">傾向領先 ' + lead.map((s) => '<strong>' + s.horse + '號</strong> ' + fundSignedText(s.lean)
      + (s.times != null ? '（' + s.times.toFixed(1) + '倍）' : '')).join('、') + '</span>';
  }
  return html + '</div>';
}
// Eight even steps that cover the tallest bar.
function fundAxisTop(max) {
  if (max <= 0) return 8;
  const raw = max / 8;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].map((m) => m * mag).find((s) => s >= raw - 1e-9);
  return step * 8;
}
// Three parts that add up to the holding now: up to T30, after T30, and the gain in the window.
// The gain is taken first, so a window reaching back over T30 is counted once.
function fundBarSplit(r, pastT30) {
  const now = Math.max(0, r.combined.score);
  const ref = r.combined_ref ? Math.max(0, r.combined_ref.score) : null;
  const diff = ref == null ? null : now - ref;
  const added = diff != null && diff >= 0.05 ? diff : 0;
  const prior = now - added;
  const pre = pastT30 ? Math.min(prior, Math.max(0, r.t30 || 0)) : prior;
  return { now: now, diff: diff, pre: pre, mid: prior - pre, added: added, capped: !!pastT30 && (r.t30 || 0) - prior >= 0.05 };
}
function fundSplitHtml(data, horse, pool) {
  const r = data.rows.find((x) => String(x.horse) === String(horse) && x.combined);
  if (!r) return '';
  const s = fundBarSplit(r, data.t30At);
  const mark = r.combined.mark === 'large' ? ' severe' : r.combined.mark === 'burst' ? ' anom' : '';
  // Round the running totals so the shown parts add up to the shown total.
  const tenth = (v) => Math.round(v * 10);
  const t1 = tenth(s.pre), t2 = tenth(s.pre + s.mid), t3 = tenth(s.now);
  const part = (cls, text, v, t) => '<span><i class="fund-swatch ' + cls + '"></i>' + text + ' <b>' + (t / 10).toFixed(1) + '</b>（' + moneyWan(v * 100000) + ' 萬）</span>';
  const name = String(r.name || '').replace(/&/g, '&amp;').replace(/</g, '&lt;');
  return '<div class="fund-split"><b>' + r.horse + ' ' + name + '</b>　' + intervalPoolLabel(pool || '') + ' · ' + shortTime(data.as_of)
    + '<div class="fund-split-parts">' + part('fund-bar-base', 'T30 前累計', s.pre, t1) + part('fund-bar-mid', 'T30 後累計', s.mid, t2 - t1)
    + part('fund-bar-add' + mark, '本次流入（' + (data.lookback === 30 ? '近 30 秒' : '近 3 分鐘') + '）', s.added, t3 - t2)
    + '<span>合計 <b>' + (t3 / 10).toFixed(1) + '</b>（' + moneyWan(s.now * 100000) + ' 萬）</span></div>'
    + (!data.t30At ? '<small>此刻尚未過 T30，本次流入以外都算 T30 前累計。</small>'
      : s.capped && data.ref_at && data.ref_at < data.t30At ? '<small>本次流入的對照窗跨越 T30，重疊部分只算在本次流入。</small>'
      : s.capped ? '<small>本次流入之前的累計低於 T30 時的 ' + r.t30.toFixed(1) + '，T30 前累計只計到 ' + s.pre.toFixed(1) + '。</small>' : '')
    + '</div>';
}
// Vertical stacked bars in three parts.
function fundBarsHtml(data, rows, hist, pool) {
  const closed = !!(state.fundBarsClosed && state.fundBarsClosed[hist ? 'hist' : 'live']);
  const span = data.lookback === 30 ? '近 30 秒' : '近 3 分鐘';
  const label = intervalPoolLabel(pool || '');
  const title = pool ? '每匹馬' + label + '資金' : '每匹馬總資金';
  let html = '<div class="fund-bars" data-race="' + fundFramesKey(data) + '" data-bars-pool="' + (pool || '') + '"><div class="fund-bars-head"><b>' + title + '</b>'
    + '<span>' + (data.ref_at ? shortTime(data.ref_at) + ' → ' + shortTime(data.as_of) : '尚無對照幀') + '</span>'
    + (data.segment && !closed ? '<span class="fund-seg-tag">間隔段 ' + fundSegmentSpan(data.segment) + '</span>' : '')
    + '<button type="button" data-fund-bars-toggle aria-expanded="' + !closed + '">' + (closed ? '展開' : '收起') + '</button></div>';
  if (closed) return html + '</div>';
  // Hottest first on every tab.
  const list = rows.filter((row) => row.combined).sort((a, b) =>
    (a.odds == null ? Infinity : a.odds) - (b.odds == null ? Infinity : b.odds) || Number(a.horse) - Number(b.horse));
  if (!list.length) {
    const why = pool === 'QIN' || pool === 'QPL' ? '此刻沒有' + label + '組合賠率，無法拆分每匹馬金額' : '此刻沒有' + label + '資金資料';
    return html + '<div class="fund-bars-note">' + why + '</div></div>';
  }
  const max = fundAxisTop(Math.max(0, ...list.map((row) => row.combined.score)));
  let ticks = '';
  for (let i = 0; i <= 8; i++) ticks += '<span style="bottom:' + i * 12.5 + '%">' + Number((max * i / 8).toPrecision(6)) + '</span>';
  const seg = data.segment || null;
  const sum = fundSegment(list, seg);
  const row = (cls, text) => '<span class="fund-row ' + cls + '">' + text + '</span>';
  html += '<div class="fund-bars-grid"><div class="fund-bars-axis" aria-hidden="true"><span class="fund-bar-track">' + ticks + '</span>'
    + row('fund-row-chg', '增減') + row('fund-bar-no', '馬號') + row('fund-row-odds', '獨贏') + row('fund-bar-name', '馬名')
    + (sum ? row('fund-row-seg', '流入') + row('', '佔比') + '<span class="fund-lean"><span>傾向</span></span>'
      + row('', '超額') + row('', '倍數') : '')
    + '</div><div class="fund-bars-plot' + (sum && sum.growth < 0.03 ? ' weak' : '') + '">';
  list.forEach((r) => {
    const { now, diff, mid, added } = fundBarSplit(r, data.t30At);
    const mark = r.combined.mark === 'large' ? ' severe' : r.combined.mark === 'burst' ? ' anom' : '';
    let change = '<em>—</em>';
    if (added) change = '<em class="up">+' + fundScoreText(added) + '</em>';
    else if (diff != null && diff <= -0.05) change = '<em class="down">-' + fundScoreText(diff) + '</em>';
    else if (diff != null) change = '<em>0</em>';
    const name = String(r.name || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
    const total = r.combined.score_text || '—';
    let extra = '', tip = '';
    if (sum) {
      const s = sum.by[r.horse];
      const cls = fundLeanClass(s);
      const size = (Math.min(1, Math.abs(s.lean) / sum.top) * 50).toFixed(1);
      extra = row('fund-row-seg', fundScoreText(s.flow / 100000)) + row('fund-row-share', fundPctText(s.share))
        + '<span class="fund-lean"><i class="' + (s.lean >= 0 ? 'up' : 'dn') + cls + '" style="height:' + size + '%"></i></span>'
        + row('fund-row-lean' + cls, fundSignedText(s.lean))
        + row('fund-row-times' + cls, s.times == null ? '—' : s.times < 9.95 ? s.times.toFixed(1) : String(Math.round(s.times)));
      tip = '｜原佔 ' + fundPctText(s.base) + '%，這段流入佔 ' + fundPctText(s.share) + '%';
    }
    const tall = (now / max * 100).toFixed(2);
    const numTag = tall >= 10 ? '<span class="fund-bar-total">' : '<span class="fund-bar-total out" style="bottom:' + tall + '%">';
    html += '<button type="button" class="fund-bar-col" data-fund-horse="' + r.horse + '" title="' + r.horse + ' ' + name + tip + '"'
      + ' data-h="' + tall + '" data-a="' + (added ? (added / now * 100).toFixed(2) : '0') + '" data-m="' + (mid > 0 ? (mid / now * 100).toFixed(2) : '0') + '">'
      + '<span class="fund-bar-track">' + numTag + total + '</span>'
      + '<span class="fund-bar' + (added ? mark : '') + '"><i class="fund-bar-base"></i><i class="fund-bar-mid' + (mid > 0 ? '' : ' none') + '"></i>'
      + '<i class="fund-bar-add' + (added ? mark : ' none') + '"></i>'
      + '</span></span>' + row('fund-row-chg', change) + row('fund-bar-no', r.horse)
      + row('fund-row-odds', fmtFundOddsShort(r.odds)) + row('fund-bar-name', name) + extra + '</button>';
  });
  const what = pool ? label + '熱錢（只計' + label + '）' : '總熱錢（獨贏＋位置＋連贏＋QP）';
  return html + '</div></div>' + fundSegmentHead(seg, sum) + '<div class="fund-legend fund-bars-key">'
    + '<span><i class="fund-swatch fund-bar-base"></i>T30 前累計</span>'
    + '<span><i class="fund-swatch fund-bar-mid"></i>T30 後累計</span>'
    + '<span><i class="fund-swatch fund-bar-add"></i>本次流入（' + span + '）</span>'
    + '<span><i class="fund-swatch fund-bar-add anom"></i>異常</span>'
    + '<span><i class="fund-swatch fund-bar-add severe"></i>非常異常</span>'
    + (sum ? '<span><i class="fund-swatch fund-lean-key high"></i>比原佔比多收</span><span><i class="fund-swatch fund-lean-key"></i>達原佔比 1.5 倍</span>' : '') + '</div>'
    + '<div class="fund-bars-note">按當時獨贏賠率由熱到冷排列。棒內數字為' + what + '，1萬＝0.1分。本次流入按 T5 前 3 分鐘、T5 起 30 秒計算，與 T30 重疊的部分只算在本次流入。'
    + (sum ? '流入為這段新增熱錢，佔比為佔全段流入 %，超額＝流入佔比減原佔比（百分點），倍數＝流入佔比÷原佔比。' : '')
    + '點馬號看詳細。</div></div>';
}
function unpackFundBars(packed, cat, names, nodes) {
  const cell = (money, mark) => money == null ? null
    : { score: money / 100000, score_text: fundScoreText(money / 100000), mark: mark || null };
  const cells = packed[4][cat];
  const odds = packed[5] || [];
  const seg = packed[6] || null;
  const flows = seg && seg[2][cat];
  const t30 = packed[7] || null;
  const rows = !cells ? [] : packed[3].map((horse, i) => ({
    horse: horse, name: (names || {})[horse], odds: odds[i],
    combined: cell(cells[0][i], [null, 'burst', 'large'][Number(cells[2][i])]),
    combined_ref: cell(cells[1][i]),
    t30: t30 ? (t30[1][cat][i] || 0) / 100000 : null,
    flow: flows ? flows[0][i] : null, held: flows ? flows[1][i] : null,
  }));
  const end = (nodes || []).filter((n) => n.fetched_at === packed[0]).pop();
  return { as_of: packed[0], ref_at: packed[1], lookback: packed[2], rows: rows, t30At: t30 ? t30[0] : null,
    segment: seg ? { label: seg[0], from: seg[1], end: packed[0], to: end ? end.label : '', flows: !!flows } : null };
}
// Heights live outside the markup so a redraw carries on from where each bar is now.
const fundBarsMotion = {};
function fundBarsCalm() {
  return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}
function fundBarsApply(col, h, a, m) {
  const bar = col.querySelector('.fund-bar');
  m = m || 0;
  bar.style.height = h.toFixed(2) + '%';
  bar.firstElementChild.style.flexGrow = Math.max(0, 100 - a - m).toFixed(2);
  bar.children[1].style.flexGrow = m.toFixed(2);
  bar.lastElementChild.style.flexGrow = a.toFixed(2);
}
function animateFundBars(box, enter) {
  const chart = box && box.querySelector('.fund-bars');
  const plot = chart && chart.querySelector('.fund-bars-plot');
  if (!plot) { delete fundBarsMotion[box.id]; return; }
  if (!plot.offsetParent) { delete fundBarsMotion[box.id]; return; }
  const prev = fundBarsMotion[box.id];
  const race = chart.getAttribute('data-race');
  const fresh = enter || !prev || prev.race !== race;
  const calm = fundBarsCalm();
  const mem = fundBarsMotion[box.id] = { race: race, bars: {} };
  const moves = [];
  Array.from(plot.children).forEach((col, i) => {
    const horse = col.getAttribute('data-fund-horse');
    const h = Number(col.getAttribute('data-h')), a = Number(col.getAttribute('data-a')), m = Number(col.getAttribute('data-m'));
    const bar = col.querySelector('.fund-bar');
    const old = fresh ? null : prev.bars[horse];
    let from = old ? [old.h, old.a, old.m] : [0, a, m];
    if (old && old.el === bar && old.el.isConnected) {
      const track = bar.parentElement.clientHeight - 1;
      const full = bar.getBoundingClientRect().height;
      if (track > 0) from = [full / track * 100, full > 0 && old.a > 0 ? bar.lastElementChild.getBoundingClientRect().height / full * 100 : 0,
        full > 0 ? bar.children[1].getBoundingClientRect().height / full * 100 : 0];
    }
    mem.bars[horse] = { h: h, a: a, m: m, el: bar };
    if (calm) { fundBarsApply(col, h, a, m); return; }
    if (Math.abs(from[0] - h) < 0.01 && Math.abs(from[1] - a) < 0.01 && Math.abs(from[2] - m) < 0.01) { fundBarsApply(col, h, a, m); return; }
    moves.push([col, bar, from, h, a, i, m]);
  });
  moves.forEach(([col, bar, from]) => {
    bar.classList.add('still');
    fundBarsApply(col, from[0], from[1], from[2]);
  });
  if (!moves.length) return;
  void plot.offsetHeight;
  plot.classList.toggle('entering', !!fresh);
  moves.forEach(([col, bar, , h, a, , m]) => {
    bar.classList.remove('still');
    fundBarsApply(col, h, a, m);
  });
}
// 資金趨向指數: light body for base points, darker top for trend points.
function flowTrendHtml(packed, names, src, final) {
  const day = (state.raceDates && state.raceDates[String(src.date_id)]) || (packed ? String(packed[1]).slice(0, 10) : '');
  let html = '<div class="trend-card" data-race="' + fundFramesKey(src) + '"><div class="trend-title">資金趨向指數　' + day + ' 第 ' + src.scene_num + ' 場</div>';
  if (!packed) return html + '<div class="trend-sub">此刻沒有足夠的獨贏和位置賠率</div></div>';
  const [start, end, flags, rows] = packed;
  const has = (c) => flags.indexOf(c) >= 0;
  const row = (cls, text) => '<span class="trend-row ' + cls + '">' + text + '</span>';
  const pct = (v) => (v / 110 * 100).toFixed(2) + '%';
  html += '<div class="trend-sub">' + (final ? '封盤 ' : '') + shortTime(end) + '（香港時間）　'
    + (has('e') ? '開跑前 30 分鐘之前只顯示基礎分' : has('s') ? '趨向由此刻起計，暫只顯示基礎分' : '趨向由 ' + shortTime(start) + ' 起計') + '</div>';
  if (has('w')) html += '<div class="trend-sub trend-warn">有馬匹退出或變動，趨向改由變動後起計</div>';
  if (has('d')) html += '<div class="trend-sub trend-warn">已過表定開跑時間，圓圈改由目前這一幀往回算</div>';
  let ticks = '';
  for (let v = 0; v <= 110; v += 10) ticks += '<span style="bottom:' + pct(v) + '">' + v + '</span>';
  html += '<div class="trend-grid"><div class="trend-axis" aria-hidden="true"><span class="trend-track">' + ticks + '</span>'
    + row('t-no', '馬號') + row('t-odds', '獨贏') + row('t-from', has('w') ? '變動後' : '30分前')
    + '</div><div class="trend-plot">';
  rows.forEach(([horse, odds, before, base, trend, f, rise]) => {
    const value = Math.min(100, base + trend);
    const marks = (f.indexOf('q') >= 0 ? ['Q'] : []).concat(f.indexOf('p') >= 0 ? ['QP'] : []);
    const color = f.indexOf('r') >= 0 ? 'red' : f.indexOf('w') >= 0 ? 'white' : '';
    const name = String((names || {})[horse] || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
    const inside = value >= 7 + marks.length * 6;
    const text = '<span class="trend-text">' + marks.map((m) => '<span>' + m + '</span>').join('') + '<b>' + Math.round(value) + '</b></span>';
    const tip = horse + ' ' + name + '｜基礎 ' + base.toFixed(1) + ' ＋ 趨向 ' + trend.toFixed(1);
    html += '<button type="button" class="trend-col' + (f.indexOf('g') >= 0 ? ' green' : '') + '" data-trend-horse="' + horse + '" title="' + tip + '">'
      + '<span class="trend-track"><span class="trend-bar" style="height:' + pct(value) + '">'
      + '<i class="trend-top" style="flex-grow:' + trend + (trend > 0 ? '' : ';border:0') + '"></i><i class="trend-base" style="flex-grow:' + base + '"></i>'
      + (inside ? text : '') + '</span>'
      + '<span class="trend-over" style="bottom:' + pct(value) + '">'
      + (color ? '<span class="trend-dot ' + color + '">+' + Math.round(rise) + '</span>' : '')
      + (inside ? '' : text) + '</span></span>'
      + row('t-no', horse) + row('t-odds', fmtFundOddsShort(odds))
      + row('t-from', has('e') ? '—' : fmtFundOddsShort(before)) + '</button>';
  });
  const when = (m) => has('d') ? '近 ' + m + ' 分鐘的升幅' : (src.sealed ? '封盤前 ' : '開跑前 ') + m + ' 分鐘起的升幅';
  return html + '</div></div><div class="trend-key">'
    + '<span><i class="trend-k1"></i>棒身：基礎資金份額</span>'
    + '<span><i class="trend-k2"></i>棒頂：持續超額流入</span>'
    + '<span><i class="trend-k3"></i>綠色：趨向分 20 以上</span>'
    + '<span>Q／QP：連贏／位置Q 份額升 25% 以上</span></div><div class="trend-key">'
    + '<span><i class="trend-dot white"></i>' + when(5) + '</span>'
    + '<span><i class="trend-dot red"></i>' + when(2) + '（升 5 分以上才顯示）</span>'
    + '<span class="trend-aside">獨立展示，不計入綜合指數</span></div></div>';
}
// Columns stay with their horse when the order changes, so each bar animates from its own height.
function patchFlowTrend(box, html) {
  const tpl = document.createElement('template');
  tpl.innerHTML = html;
  const next = tpl.content.firstChild;
  const card = box.querySelector('.trend-card');
  const plot = card && card.querySelector('.trend-plot');
  const nextPlot = next.querySelector('.trend-plot');
  if (plot && nextPlot && card.getAttribute('data-race') === next.getAttribute('data-race')) {
    const byHorse = new Map(Array.from(plot.children).map((c) => [c.getAttribute('data-trend-horse'), c]));
    Array.from(nextPlot.children).forEach((col, i) => {
      const old = byHorse.get(col.getAttribute('data-trend-horse'));
      const here = plot.children[i] || null;
      if (old && old !== here) plot.insertBefore(old, here);
      else if (!old) plot.insertBefore(col.cloneNode(true), here);
    });
    const grid = card.querySelector('.trend-grid');
    while (grid.previousSibling && grid.previousSibling !== card.firstChild) grid.previousSibling.remove();
    const nextGrid = next.querySelector('.trend-grid');
    for (let n = next.firstChild.nextSibling; n !== nextGrid; n = n.nextSibling) card.insertBefore(n.cloneNode(true), grid);
    patchFundNode(card, next);
    return;
  }
  box.replaceChildren(next);
  if (!nextPlot || fundBarsCalm() || !nextPlot.offsetParent) return;
  const parts = Array.from(nextPlot.querySelectorAll('.trend-bar, .trend-over')).map((el) => {
    const prop = el.classList.contains('trend-bar') ? 'height' : 'bottom';
    const to = el.style[prop];
    el.style.transition = 'none'; el.style[prop] = '0%';
    return [el, prop, to];
  });
  void nextPlot.offsetHeight;
  parts.forEach(([el, prop, to]) => { el.style.transition = 'height 600ms ease-out, bottom 600ms ease-out'; el.style[prop] = to; });
}
// 資金趨向指數 under the funds-table timeline. The element outlives redraws of the table.
const flowTrends = {};
function flowTrendState(hist) {
  const key = hist ? 'hist' : 'live';
  if (!flowTrends[key]) {
    const el = document.createElement('div');
    el.id = hist ? 'histFlowTrend' : 'flowTrend';
    flowTrends[key] = { el: el, hist: !!hist, race: '', want: '', steps: {}, busy: false, data: null, detailId: '' };
    const st = flowTrends[key];
    el.onclick = (ev) => {
      const col = ev.target.closest('[data-trend-horse]');
      if (!col || !st.data) return;
      openFundHorse(col.getAttribute('data-trend-horse'), st.data, st.detailId);
      const detail = $(st.detailId || 'fundHorseDetail');
      if (detail) detail.scrollIntoView({ block: 'start', behavior: 'smooth' });
    };
  }
  return flowTrends[key];
}
function syncFlowTrend(box, data, hist, detailId) {
  if (typeof document.createElement !== 'function' || !box.querySelector || !box.insertBefore) return;
  const st = flowTrendState(hist);
  const nav = box.querySelector('.fund-replay');
  const next = nav ? nav.nextSibling : box.firstChild;
  if (next !== st.el) box.insertBefore(st.el, next);
  const race = fundFramesKey(data);
  if (race !== st.race) { st.race = race; st.steps = {}; st.el.replaceChildren(); st.el.shown = ''; }
  st.data = data; st.detailId = detailId;
  const at = data.replay ? data.replay_at : '';
  st.want = at ? at : '@' + (data.as_of || '') + (data.sealed ? 's' : '');
  const doc = fundFramesFor(data, hist);
  if (doc && doc.trend) {
    showFlowTrend(st, doc.trend[fundTimelineIndex(doc.timeline.frames, at)]);
    return;
  }
  if (st.want in st.steps) { showFlowTrend(st, st.steps[st.want]); return; }
  loadFlowTrend(st);
}
async function loadFlowTrend(st) {
  if (st.busy) return;
  st.busy = true;
  try {
    while (st.data && !(st.want in st.steps)) {
      const want = st.want, race = st.race, data = st.data;
      let url = '/api/flow-trend?scene=' + encodeURIComponent(data.scene_num);
      if (data.date_id != null) url += '&date_id=' + encodeURIComponent(data.date_id);
      if (data.replay && data.replay_at) url += '&at=' + encodeURIComponent(data.replay_at);
      let got;
      try {
        const res = await fetch(url);
        if (!res.ok) throw new Error(res.statusText);
        got = (await res.json()).trend || null;
      } catch (e) {
        if (race === st.race && !st.el.shown) st.el.innerHTML = '<p class="err">資金趨向指數載入失敗</p>';
        if (race === st.race) return;
        continue;
      }
      if (race !== st.race) continue;
      st.steps[want] = got;
    }
    if (st.data) showFlowTrend(st, st.steps[st.want]);
  } finally { st.busy = false; }
}
function showFlowTrend(st, packed) {
  const data = st.data;
  const names = {};
  (data.rows || []).forEach((r) => { names[r.horse] = r.name; });
  const html = flowTrendHtml(packed, names, data, !!data.sealed && !data.replay);
  if (st.el.shown === html) return;
  st.el.shown = html;
  patchFlowTrend(st.el, html);
}
function renderFundBoard(data, boardId, metaId, detailId, patch) {
  const box = $(boardId || 'moneyListBoard');
  const meta = $(metaId || 'moneyListMeta');
  const detail = $(detailId || 'fundHorseDetail');
  if (!box) return;
  if (detail) { detail.hidden = true; detail.innerHTML = ''; }
  const rows = (data && data.rows) || [];
  const win = data && data.window;
  const pools = (data && data.pools) || {};
  if (meta) {
    meta.textContent = [
      data && data.score_rule_zh ? data.score_rule_zh : '1萬＝0.1分',
      data && data.sealed ? '已封盤' : '臨場',
      data && data.as_of ? '快照 ' + shortTime(data.as_of) : '',
      data && data.ref_at ? '對照 ' + shortTime(data.ref_at) : '',
      data && data.ref_rule_zh ? data.ref_rule_zh : '',
      data && data.replay ? '回放該刻累計' : '',
      data && data.threshold ? '突發門檻沿用現行絕對金額' : '',
      win && !data.threshold ? '間隔過長，不標突發' : '',
      rows.length && !data.has_combos ? '連贏、位置Q 尚無組合賠率，不顯示每匹馬拆分' : '',
    ].filter(Boolean).join(' · ');
  }
  const hist = boardId === 'histMoneyListBoard';
  if (!rows.length) {
    const keepNav = data && data.replay;
    box.innerHTML = (keepNav ? fundTimelineHtml(data, hist) : '')
      + '<p class="empty">' + ((data && data.empty_reason) || '尚無資金資料') + '</p>';
    if (keepNav) bindFundTimeline(box, data, hist);
    box.fundShape = '';
    return;
  }
  const combos = !!data.has_combos;
  const sort = fundSortState(hist);
  const sorted = fundSortedRows(rows, sort);
  let html = fundTimelineHtml(data, hist);
  html += '<div class="fund-pools">'
    + fundPoolText('獨贏', pools.WIN)
    + fundPoolText('位置', pools.PLA)
    + fundPoolText('連贏', pools.QIN)
    + fundPoolText('位置Q', pools.QPL)
    + '<span>分數：1萬＝0.1分</span>'
    + '<span>熱錢＝已有分類估算投注額加總，孖寶先不加</span></div>';
  html += fundSummaryHtml(data, hist);
  const compact = fundCompact();
  if (compact) html += fundCompactTable(sorted, sort, combos);
  else {
  html += '<div class="fund-wrap"><table class="funds"><thead><tr>'
    + fundSortHead('馬號', 'horse', sort, 'fund-horse')
    + fundSortHead('馬名', 'name', sort, 'horse-name')
    + fundSortHead("賠率3'", "odds_win_ref", sort, "fund-odds")
    + fundSortHead('獨贏賠率', 'odds_win', sort, 'fund-odds')
    + fundSortHead('位置賠率', 'odds_pla', sort, 'fund-odds')
    + fundSortHead("熱錢3'", "combined_ref", sort)
    + fundSortHead('熱錢', 'combined', sort)
    + fundSortHead('獨贏分數', 'win', sort)
    + fundSortHead('位置分數', 'pla', sort);
  if (combos) {
    html += fundSortHead('連贏分數', 'qin', sort) + fundSortHead('位置Q分數', 'qpl', sort);
  }
  html += '<th class="fund-dbl">孖寶上</th><th class="fund-dbl">孖寶下</th>';
  html += '</tr></thead><tbody>';
  sorted.forEach((row) => {
    html += '<tr data-horse="' + row.horse + '"><td class="fund-horse">'
      + '<button type="button" class="horse-link" data-fund-horse="' + row.horse + '">' + row.horse + '</button>'
      + '</td>'
      + '<td class="horse-name">' + (row.name || '') + '</td>'
      + fundOddsCell(row.odds_win_ref, row.odds_win_ref_move)
      + fundOddsCell(row.odds_win, row.win_move)
      + fundOddsCell(row.odds_pla, row.pla_move)
      + fundScoreCell(row.combined_ref)
      + fundScoreCell(row.combined)
      + fundScoreCell(row.win)
      + fundScoreCell(row.pla);
    if (combos) html += fundScoreCell(row.qin) + fundScoreCell(row.qpl);
    html += '<td class="fund-dbl"></td><td class="fund-dbl"></td>';
    html += '</tr>';
  });
  html += '</tbody></table></div>';
  }
  html += '<div class="fund-legend">'
    + '<span><i class="fund-swatch green"></i>綠色：異常（升幅和金額都達標）</span>'
    + '<span><i class="fund-swatch brown"></i>棕色：非常異常（升幅至少 80% 且金額達標）</span>'
    + '<span>上三角：落飛</span>'
    + '<span>下三角：回飛</span>'
    + '<span>「-」：持平</span>'
    + '<span>深紅粗體數字：突發</span>'
    + (compact ? '<span>賠率：上為獨贏，下為位置' + (combos ? '。QP 即位置Q' : '') + '</span>'
      : "<span>賠率3'、熱錢3'：對照幀當時的賠率和熱錢</span>")
    + '<span>孖寶上、孖寶下：未有每個節點組合賠率，不顯示、不估算</span></div>';
  const shape = fundFramesKey(data) + '|' + compact + combos + '|' + rows.map((row) => row.horse + '=' + (row.name || '')).join(',');
  if (patch && box.fundShape === shape && box.querySelector('table.funds')) {
    const trendEl = flowTrends[hist ? 'hist' : 'live'];
    if (trendEl && trendEl.el.parentNode === box) {
      // Keep the chart in place so its bars can animate.
      const tpl = document.createElement('template');
      tpl.innerHTML = html;
      const slot = document.createElement('div');
      slot.id = trendEl.el.id;
      tpl.content.insertBefore(slot, tpl.content.childNodes[Array.from(box.childNodes).indexOf(trendEl.el)] || null);
      patchFundChildren(box, tpl.content);
    } else patchFundHtml(box, html, false);
  } else {
    box.innerHTML = html;
    fitFundNameColumn(box.querySelector('table.funds'));
  }
  box.fundShape = shape;
  syncFlowTrend(box, data, hist, detailId);
  box.fundArgs = [data, boardId, metaId, detailId];
  bindFundIndexControls(box, data, boardId, metaId, detailId, hist);
  loadFundRates();
  box.querySelectorAll('[data-fund-horse]').forEach((btn) => {
    btn.onclick = () => openFundHorse(btn.getAttribute('data-fund-horse'), data, detailId);
  });
  box.querySelectorAll('[data-fund-sort]').forEach((btn) => {
    btn.onclick = () => {
      const key = btn.getAttribute('data-fund-sort');
      if (sort.key === key) sort.dir = sort.dir === 'desc' ? 'asc' : 'desc';
      else {
        sort.key = key;
        sort.dir = (key === 'horse' || key === 'name') ? 'asc' : 'desc';
      }
      renderFundBoard(data, boardId, metaId, detailId);
    };
  });
  bindFundTimeline(box, data, hist);
}
function fundDetailScore(cell) {
  if (!cell) return '—';
  return (cell.score_text || '—') + ' / ' + moneyWan(cell.money);
}
async function openFundHorse(horse, board, detailId) {
  const box = $(detailId || 'fundHorseDetail');
  if (!box || !horse) return;
  const scene = board && board.scene_num != null ? board.scene_num : state.scene;
  const dateId = board && board.date_id != null ? board.date_id : null;
  box.hidden = false;
  box.innerHTML = '<p class="empty">載入馬匹詳細…</p>';
  try {
    let url = '/api/fund-horse?scene=' + encodeURIComponent(scene)
      + '&horse=' + encodeURIComponent(horse);
    if (dateId != null) url += '&date_id=' + encodeURIComponent(dateId);
    if (board && board.replay && board.replay_at) url += '&at=' + encodeURIComponent(board.replay_at);
    const res = await fetch(url);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    const rows = data.intervals || [];
    if (!rows.length) {
      box.innerHTML = '<p class="empty">' + (data.empty_reason || '尚無區間') + '</p>';
      return;
    }
    const combos = !!data.has_combos;
    let html = '<h3>馬 ' + horse + (data.name ? ' ' + data.name : '') + ' 分類分數和賠率</h3>';
    html += '<p class="hint">'
      + '檔位 ' + (data.draw || '') + ' · 騎師 ' + (data.jockey || '') + ' · 練馬師 ' + (data.trainer || '')
      + '。分數／原始估算金額（萬）。原始金額只放在此詳細介面。</p>';
    html += '<div class="fund-wrap"><table><thead><tr><th>時間</th><th>獨贏賠率</th><th>位置賠率</th>'
      + '<th>熱錢</th><th>獨贏</th><th>位置</th>';
    if (combos) html += '<th>連贏</th><th>位置Q</th>';
    html += '</tr></thead><tbody>';
    rows.forEach((row) => {
      html += '<tr><td>' + shortTime(row.fetched_at) + '</td><td>' + fmtFundOdds(row.odds_win)
        + '</td><td>' + fmtFundOdds(row.odds_pla) + '</td><td>' + fundDetailScore(row.combined)
        + '</td><td>' + fundDetailScore(row.win) + '</td><td>' + fundDetailScore(row.pla) + '</td>';
      if (combos) html += '<td>' + fundDetailScore(row.qin) + '</td><td>' + fundDetailScore(row.qpl) + '</td>';
      html += '</tr>';
    });
    box.innerHTML = html + '</tbody></table></div>';
  } catch (e) {
    box.innerHTML = '<p class="err">' + (e.message || e) + '</p>';
  }
}
async function loadMoneyList(seq, scene) {
  seq = seq == null ? state.loadSeq : seq;
  scene = scene == null ? state.scene : scene;
  try {
    let boardUrl = '/api/fund-board?scene=' + encodeURIComponent(scene);
    const replayAt = state.fundReplayAt;
    if (replayAt) boardUrl += '&at=' + encodeURIComponent(replayAt);
    const [moneyRes, boardRes] = await Promise.all([
      fetch('/api/money-list?scene=' + encodeURIComponent(scene)),
      fetch(boardUrl),
    ]);
    const money = await moneyRes.json();
    const data = await boardRes.json();
    if (!liveLoadCurrent(seq, scene)) return;
    if (replayAt !== state.fundReplayAt) return;
    if (!moneyRes.ok) throw new Error(money.error || moneyRes.statusText);
    if (!boardRes.ok) throw new Error(data.error || boardRes.statusText);
    state.liveMoneyList = money;
    state.liveFundBoard = data;
    renderFundBoard(data, 'moneyListBoard', 'moneyListMeta', 'fundHorseDetail');
    preloadFundFrames(data, false);
    paintPoolStrip('livePoolStrip', money);
    renderLiveOverview();
  } catch (e) {
    if (!liveLoadCurrent(seq, scene)) return;
    $('moneyListBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
    $('moneyListMeta').textContent = '';
  }
}
function histMoneyListCurrent(seq, dateId, scene) {
  if (seq != null) return histLoadCurrent(seq, dateId, scene);
  return Number(state.histDateId) === Number(dateId)
    && Number(state.histScene) === Number(scene);
}
async function loadHistMoneyList(seq, dateId, scene) {
  const replayAt = state.histFundReplayAt;
  try {
    let q = '?scene=' + encodeURIComponent(scene) + '&date_id=' + encodeURIComponent(dateId);
    if (replayAt) q += '&at=' + encodeURIComponent(replayAt);
    const [moneyRes, boardRes] = await Promise.all([
      histFetch('/api/money-list?scene=' + encodeURIComponent(scene) + '&date_id=' + encodeURIComponent(dateId)),
      histFetch('/api/fund-board' + q),
    ]);
    const money = await moneyRes.json();
    const data = await boardRes.json();
    if (!histMoneyListCurrent(seq, dateId, scene)) return;
    if (replayAt !== state.histFundReplayAt) return;
    if (!moneyRes.ok) throw new Error(money.error || moneyRes.statusText);
    if (!boardRes.ok) throw new Error(data.error || boardRes.statusText);
    state.histMoneyList = money;
    renderFundBoard(data, 'histMoneyListBoard', 'histMoneyListMeta', 'histFundHorseDetail');
    preloadFundFrames(data, true);
    paintPoolStrip('histPoolStrip', money);
  } catch (e) {
    if (!histMoneyListCurrent(seq, dateId, scene)) return;
    if ($('histMoneyListBoard')) $('histMoneyListBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
    if ($('histMoneyListMeta')) $('histMoneyListMeta').textContent = '';
  }
}

function candlePoolSpec(data, poolId) {
  return data && data.pools ? data.pools[poolId] : null;
}

function renderHistCandleControls(data) {
  const poolBox = $('histCandlePools');
  const horseBox = $('histCandleHorses');
  if (!poolBox || !horseBox) return;
  const pools = [
    ['COMBINED', '綜合'], ['WIN', '獨贏'], ['PLA', '位置'], ['DBL_UP', '孖寶上'], ['DBL_DOWN', '孖寶下'],
    ['QIN', '連贏'], ['QPL', '位置Q'],
  ];
  if (!state.histCandlePool) state.histCandlePool = 'COMBINED';
  poolBox.innerHTML = pools.map(([id, label]) => {
    const spec = candlePoolSpec(data, id);
    const disabled = data && data.ready && spec && spec.per_horse === false
      && !(spec.pool_totals && spec.pool_totals.length);
    const cls = id === state.histCandlePool ? 'active' : '';
    return '<button type="button" data-pool="' + id + '" class="' + cls + '"'
      + (disabled ? ' disabled' : '') + '>' + label + '</button>';
  }).join('');
  poolBox.onclick = (ev) => {
    const btn = ev.target.closest('button[data-pool]');
    if (!btn || btn.disabled) return;
    state.histCandlePool = btn.getAttribute('data-pool');
    state.histCandlePick = null;
    if ($('histCandleReadout')) $('histCandleReadout').textContent = '';
    renderHistCandleControls(state.histCandles);
    drawHistCandles();
  };
  const spec = candlePoolSpec(data, state.histCandlePool);
  const horses = (data && data.horses) || [];
  if (!spec || spec.per_horse === false) {
    horseBox.innerHTML = '<span class="pick-label">此彩池只顯示總額</span>';
    return;
  }
  if (state.histCandleHorse == null || !horses.includes(state.histCandleHorse)) {
    state.histCandleHorse = horses[0] || null;
  }
  horseBox.innerHTML = '<span class="pick-label">馬</span>' + horses.map((h) => {
    const on = h === state.histCandleHorse ? ' on' : '';
    return '<button type="button" class="rank-pick' + on + '" data-horse="' + h + '">' + h + '</button>';
  }).join('');
  horseBox.onclick = (ev) => {
    const btn = ev.target.closest('button[data-horse]');
    if (!btn) return;
    state.histCandleHorse = btn.getAttribute('data-horse');
    state.histCandlePick = null;
    if ($('histCandleReadout')) $('histCandleReadout').textContent = '';
    renderHistCandleControls(state.histCandles);
    drawHistCandles();
  };
}

function candleMarkZh(mark) {
  if (mark === 'large') return '大額';
  if (mark === 'burst') return '突發';
  if (mark === 'ordinary') return '普通流入';
  return '';
}
function candlePct(v) {
  if (v == null || Number.isNaN(v)) return '—';
  return (Number(v) * 100).toFixed(1) + '%';
}
function candleStatusZh(row, perHorse) {
  if (!row) return '—';
  if (row.gap) return '缺幀';
  if (row.blank) return '留空';
  if (!perHorse) return '彩池總額';
  return candleMarkZh(row.mark) || '普通流入';
}
function candleDetailText(row, spec, horse, perHorse) {
  if (!row) return '';
  const pool = (spec && spec.label_zh) || '—';
  const horseText = perHorse && horse ? horse : '—';
  const rel = perHorse ? candlePct(row.rel_pct != null ? row.rel_pct : row.close) : '—';
  const horseIn = perHorse ? moneyWan(row.horse_inflow) : '—';
  const poolIn = moneyWan(perHorse ? row.pool_inflow : row.inflow);
  return '時間 ' + shortTime(row.t)
    + ' · 彩池 ' + pool
    + ' · 馬 ' + horseText
    + ' · 開 ' + (perHorse ? candlePct(row.open) : '—')
    + ' · 高 ' + (perHorse ? candlePct(row.high) : '—')
    + ' · 低 ' + (perHorse ? candlePct(row.low) : '—')
    + ' · 收 ' + (perHorse ? candlePct(row.close) : '—')
    + ' · 相對百分比 ' + rel
    + ' · 該馬流入 ' + horseIn
    + ' · 彩池流入 ' + poolIn
    + ' · ' + candleStatusZh(row, perHorse);
}

function drawHistCandles() {
  const canvas = $('histCandleCanvas');
  const legend = $('histCandleLegend');
  const meta = $('histCandleMeta');
  const banner = $('histCandleBanner');
  const readout = $('histCandleReadout');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  let W = canvas.clientWidth || canvas.width;
  let H = canvas.clientHeight || canvas.height;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (legend) legend.innerHTML = '';
  const data = state.histCandles;
  if (!data || !data.ready) {
    ctx.fillStyle = '#8b9aab';
    ctx.font = '14px sans-serif';
    ctx.fillText((data && data.message_zh) || '尚無燭圖', 24, H / 2);
    if (meta) meta.textContent = (data && data.message_zh) || '';
    return;
  }
  const spec = candlePoolSpec(data, state.histCandlePool || 'COMBINED');
  if (banner) {
    const notes = [];
    if (data.density_note_zh) notes.push(data.density_note_zh);
    if (spec && spec.missing_zh) notes.push(spec.missing_zh);
    const note = notes.join(' ');
    banner.hidden = !note;
    banner.textContent = note;
  }
  if (!spec) {
    if (meta) meta.textContent = '此彩池尚無燭圖';
    return;
  }
  const perHorse = spec.per_horse !== false;
  const horse = state.histCandleHorse;
  const rows = perHorse && horse && spec.horses ? (spec.horses[horse] || []) : (spec.pool_totals || []);
  if (meta) {
    meta.textContent = (spec.label_zh || '') + (perHorse && horse ? (' · 馬 ' + horse) : ' · 彩池總額')
      + ' · 30 秒一格 · 金額單位：萬';
  }
  if (!rows.length) {
    ctx.fillStyle = '#8b9aab';
    ctx.font = '14px sans-serif';
    ctx.fillText('此彩池沒有可畫的格子', 24, H / 2);
    return;
  }
  const scroller = $('histCandleScroll');
  const viewW = Math.max(280, Math.floor((scroller && scroller.clientWidth) || canvas.clientWidth || canvas.width));
  const narrow = viewW < 640;
  const cssW = narrow
    ? Math.max(viewW, Math.ceil(64 + 28 + rows.length * 12))
    : Math.max(280, viewW);
  canvas.style.width = narrow ? (cssW + 'px') : '100%';
  const cssH = Math.max(240, Math.floor(canvas.clientHeight || canvas.height));
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.floor(cssW * dpr) || canvas.height !== Math.floor(cssH * dpr)) {
    canvas.width = Math.floor(cssW * dpr);
    canvas.height = Math.floor(cssH * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);
  W = cssW;
  H = cssH;
  const keepScroll = scroller ? scroller.scrollLeft : 0;
  const pad = { l: narrow ? 64 : 58, r: narrow ? 28 : 22, t: 72, b: 100 };
  let yMin = 0, yMax = 0.01;
  const bodyVals = [];
  const allBodyVals = [];
  rows.forEach((row) => {
    if (perHorse) {
      if (row.blank || row.gap) return;
      ['open', 'close'].forEach((k) => {
        if (row[k] == null) return;
        allBodyVals.push(row[k]);
        // Axis follows ordinary candle bodies. A negative outlier stays labeled, not scaled in.
        if (row.mark !== 'burst' && row.mark !== 'large' && row[k] >= 0 && row[k] <= 1.05) {
          bodyVals.push(row[k]);
        }
      });
    } else if (row.inflow != null && !row.blank) {
      bodyVals.push(row.inflow / 10000);
    }
  });
  const scaleVals = (bodyVals.length ? bodyVals : allBodyVals).slice().sort((a, b) => a - b);
  if (scaleVals.length) {
    const at = (p) => {
      const i = (scaleVals.length - 1) * p;
      const lo = Math.floor(i), hi = Math.ceil(i);
      return scaleVals[lo] + (scaleVals[hi] - scaleVals[lo]) * (i - lo);
    };
    // Follow the bulk of ordinary opens and closes. A single outlier stays labeled, not scaled in.
    yMin = at(0.02);
    yMax = at(0.98);
    if (yMax - yMin < 0.08) {
      yMin -= 0.04;
      yMax += 0.04;
    }
  }
  const span = Math.max(0.08, yMax - yMin);
  yMin -= span * 0.10;
  yMax += span * 0.10;
  const xAt = (i) => pad.l + ((i + 0.5) / rows.length) * (W - pad.l - pad.r);
  const yAt = (v) => {
    const clipped = Math.max(yMin, Math.min(yMax, v));
    return pad.t + (1 - (clipped - yMin) / (yMax - yMin)) * (H - pad.t - pad.b);
  };
  ctx.strokeStyle = '#2a3542';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(pad.l, pad.t);
  ctx.lineTo(pad.l, H - pad.b);
  ctx.lineTo(W - pad.r, H - pad.b);
  ctx.stroke();
  if (yMin < 0 && yMax > 0) {
    ctx.strokeStyle = '#3a4654';
    ctx.beginPath();
    ctx.moveTo(pad.l, yAt(0));
    ctx.lineTo(W - pad.r, yAt(0));
    ctx.stroke();
  }
  ctx.fillStyle = '#8b9aab';
  ctx.font = '12px sans-serif';
  ctx.textAlign = 'right';
  ctx.fillText(perHorse ? ((yMax * 100).toFixed(0) + '%') : moneyWan(yMax * 10000), pad.l - 6, pad.t + 4);
  ctx.fillText(perHorse ? ((yMin * 100).toFixed(0) + '%') : moneyWan(yMin * 10000), pad.l - 6, H - pad.b);
  const slot = (W - pad.l - pad.r) / rows.length;
  const minLabelGap = narrow ? 40 : 42;
  const labelEvery = Math.max(1, Math.ceil(minLabelGap / Math.max(slot, 1)));
  const picked = (state.histCandlePick != null && state.histCandlePick >= 0 && state.histCandlePick < rows.length)
    ? state.histCandlePick : null;
  const labeled = [];
  const farEnough = (i, gap) => labeled.every((j) => Math.abs(xAt(i) - xAt(j)) >= gap);
  labeled.push(0);
  for (let i = labelEvery; i < rows.length - 1; i += labelEvery) {
    if (picked != null && Math.abs(xAt(i) - xAt(picked)) < minLabelGap) continue;
    if (farEnough(i, minLabelGap)) labeled.push(i);
  }
  const last = rows.length - 1;
  if (picked !== last && (picked == null || Math.abs(xAt(last) - xAt(picked)) >= minLabelGap)) {
    for (let k = labeled.length - 1; k >= 0; k -= 1) {
      if (labeled[k] !== 0 && labeled[k] !== picked && Math.abs(xAt(last) - xAt(labeled[k])) < minLabelGap) labeled.splice(k, 1);
    }
    if (!labeled.includes(last)) labeled.push(last);
  }
  if (picked != null && !labeled.includes(picked)) labeled.push(picked);
  ctx.font = '10px sans-serif';
  rows.forEach((row, i) => {
    const x = xAt(i);
    ctx.strokeStyle = picked === i ? '#e8eef4' : '#3a4654';
    ctx.beginPath();
    ctx.moveTo(x, H - pad.b);
    ctx.lineTo(x, H - pad.b + (picked === i ? 7 : 4));
    ctx.stroke();
  });
  labeled.forEach((i) => {
    const selected = picked === i;
    const label = selected ? shortTime(rows[i].t) : shortTime(rows[i].t).slice(0, 5);
    ctx.save();
    ctx.fillStyle = selected ? '#e8eef4' : '#8b9aab';
    ctx.font = selected ? '11px sans-serif' : '10px sans-serif';
    ctx.translate(xAt(i), H - 48);
    ctx.rotate(-Math.PI / 4);
    ctx.textAlign = 'right';
    ctx.fillText(label, 0, 0);
    ctx.restore();
  });
  ctx.fillStyle = '#8b9aab';
  ctx.textAlign = 'left';
  if (state.histCandlePick != null && state.histCandlePick >= 0 && state.histCandlePick < rows.length) {
    const x = xAt(state.histCandlePick);
    ctx.strokeStyle = '#e8eef4';
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x, pad.t);
    ctx.lineTo(x, H - pad.b);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  const bodyW = Math.max(6, Math.min(16, ((W - pad.l - pad.r) / rows.length) * 0.68));
  if (perHorse) {
    ctx.strokeStyle = 'rgba(91, 141, 239, 0.85)';
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    let started = false;
    rows.forEach((row, i) => {
      if (row.share == null || row.gap) { started = false; return; }
      const x = xAt(i), y = yAt(row.share);
      if (!started) { ctx.moveTo(x, y); started = true; }
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }
  const pctLabels = [];
  rows.forEach((row, i) => {
    const x = xAt(i);
    if (row.gap) {
      ctx.strokeStyle = '#c9a227';
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(x, pad.t);
      ctx.lineTo(x, H - pad.b);
      ctx.stroke();
      ctx.setLineDash([]);
      return;
    }
    if (perHorse) {
      if (row.blank || row.open == null || row.close == null) return;
      const color = row.mark === 'large' ? '#f0c14b' : (row.mark === 'burst' ? '#e08a3c' : '#3d9a6a');
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = row.mark === 'burst' || row.mark === 'large' ? 2 : 1.4;
      const high = row.high == null ? Math.max(row.open, row.close) : row.high;
      const low = row.low == null ? Math.min(row.open, row.close) : row.low;
      const topVal = Math.max(row.open, row.close);
      const botVal = Math.min(row.open, row.close);
      const top = yAt(topVal);
      const bot = yAt(botVal);
      const rawH = Math.max(0, bot - top);
      const differs = Math.abs(row.close - row.open) > 0.004;
      const h = differs ? Math.max(4, rawH) : Math.max(2, rawH);
      const bodyTop = top - (h - rawH) / 2;
      const bodyBot = bodyTop + h;
      ctx.beginPath();
      ctx.moveTo(x, yAt(high));
      ctx.lineTo(x, bodyTop);
      ctx.moveTo(x, bodyBot);
      ctx.lineTo(x, yAt(low));
      ctx.stroke();
      if (!differs) {
        ctx.beginPath();
        ctx.moveTo(x - bodyW / 2, bodyTop);
        ctx.lineTo(x + bodyW / 2, bodyTop);
        ctx.stroke();
      } else if (row.close > row.open) {
        ctx.strokeRect(x - bodyW / 2, bodyTop, bodyW, h);
      } else {
        ctx.fillRect(x - bodyW / 2, bodyTop, bodyW, h);
      }
      const closeOut = row.close > yMax + 1e-9 || row.close < yMin - 1e-9;
      if (closeOut || row.mark === 'burst' || row.mark === 'large') {
        const label = ((row.close || 0) * 100).toFixed(1) + '%';
        const above = (row.close || 0) >= yMax;
        pctLabels.push({ text: label, x, above });
        if ((row.mark === 'burst' || row.mark === 'large' || closeOut) && high > yMax + 1e-9 && Math.abs(high - row.close) > 0.01) {
          pctLabels.push({ text: '高 ' + (high * 100).toFixed(1) + '%', x, above: true });
        }
        if ((row.mark === 'burst' || row.mark === 'large' || closeOut) && low < yMin - 1e-9 && Math.abs(low - row.close) > 0.01) {
          pctLabels.push({ text: '低 ' + (low * 100).toFixed(1) + '%', x, above: false });
        }
      }
    } else if (row.inflow != null && !row.blank) {
      const v = row.inflow / 10000;
      ctx.fillStyle = v >= 0 ? '#3d9a6a' : '#c45c5c';
      const y0 = yAt(0);
      const y1 = yAt(v);
      ctx.fillRect(x - bodyW / 2, Math.min(y0, y1), bodyW, Math.max(2, Math.abs(y1 - y0)));
    }
  });
  ctx.font = '11px sans-serif';
  ctx.textAlign = 'center';
  ctx.fillStyle = '#e8eef4';
  const placed = [];
  const labelStep = 18;
  const topStart = 14;
  const botStart = H - pad.b + 16;
  const boxOf = (x, y, w) => ({ left: x - w / 2, right: x + w / 2, top: y - 12, bottom: y + 3 });
  const boxesOverlap = (a, b) => (
    a.left < b.right + 6 && a.right + 6 > b.left
    && a.top < b.bottom + 3 && a.bottom + 3 > b.top
  );
  pctLabels.forEach((item) => {
    const w = ctx.measureText(item.text).width;
    const baseX = Math.min(W - 8 - w / 2, Math.max(pad.l + 8 + w / 2, item.x));
    let chosen = null;
    const rowsToTry = item.above ? 3 : 2;
    const nudges = [0, 18, -18, 36, -36];
    for (let row = 0; row < rowsToTry && !chosen; row += 1) {
      const y = item.above ? topStart + row * labelStep : botStart + row * labelStep;
      if (item.above && y > pad.t - 10) break;
      if (!item.above && y > H - 58) break;
      for (const dx of nudges) {
        const x = Math.min(W - 8 - w / 2, Math.max(pad.l + 8 + w / 2, baseX + dx));
        const box = boxOf(x, y, w);
        if (!placed.some((p) => boxesOverlap(box, p))) {
          chosen = { x, y, box };
          break;
        }
      }
    }
    if (!chosen) {
      const y = item.above ? Math.min(pad.t - 12, topStart + 2 * labelStep) : botStart;
      const x = Math.min(W - 8 - w / 2, Math.max(pad.l + 8 + w / 2, baseX));
      chosen = { x, y, box: boxOf(x, y, w) };
    }
    placed.push(chosen.box);
    ctx.fillText(item.text, chosen.x, chosen.y);
  });
  ctx.textAlign = 'left';
  if (scroller) scroller.scrollLeft = keepScroll;
  if (legend) {
    legend.innerHTML = perHorse
      ? '<span><i class="hollow"></i>空心：收市高於開市</span>'
        + '<span><i style="background:#3d9a6a"></i>實心：收市低於開市</span>'
        + '<span><i style="background:#e08a3c"></i>突發</span>'
        + '<span><i style="background:#f0c14b"></i>大額</span>'
        + '<span><i style="background:#5b8def"></i>持份參考</span>'
        + '<span>黃虛線：缺幀</span>'
      : '<span>彩池總額流入</span><span>黃虛線：缺幀</span>';
  }
  function nearestCandle(clientX) {
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    let best = 0, bestD = 1e9;
    rows.forEach((row, i) => {
      const d = Math.abs(xAt(i) - x);
      if (d < bestD) { bestD = d; best = i; }
    });
    return best;
  }
  function showCandleDetail(index) {
    if (!readout || index == null || !rows[index]) return;
    readout.textContent = candleDetailText(rows[index], spec, horse, perHorse);
  }
  if (state.histCandlePick != null) showCandleDetail(state.histCandlePick);
  canvas.onmousemove = (ev) => {
    if (state.histCandlePick != null) return;
    showCandleDetail(nearestCandle(ev.clientX));
  };
  canvas.onpointerdown = (ev) => {
    canvas.dataset.downX = String(ev.clientX);
  };
  canvas.onclick = (ev) => {
    const downX = Number(canvas.dataset.downX);
    if (Number.isFinite(downX) && Math.abs(ev.clientX - downX) > 8) return;
    state.histCandlePick = nearestCandle(ev.clientX);
    drawHistCandles();
  };
}

async function loadHistCandles(seq, dateId, scene) {
  try {
    const res = await fetch('/api/candles?scene=' + encodeURIComponent(scene)
      + '&date_id=' + encodeURIComponent(dateId));
    const data = await res.json();
    if (!histLoadCurrent(seq, dateId, scene)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.histCandles = data;
    renderHistCandleControls(data);
    drawHistCandles();
  } catch (e) {
    if (!histLoadCurrent(seq, dateId, scene)) return;
    state.histCandles = { ready: false, message_zh: '燭圖載入失敗：' + (e.message || e) };
    renderHistCandleControls(state.histCandles);
    drawHistCandles();
  }
}

const POOL_INDEX_TABS = [['', '合併'], ['WIN', '獨贏'], ['PLA', '位置'], ['QIN', '連贏'], ['QPL', '位置Q']];
const INTERVAL_POOL_TABS = POOL_INDEX_TABS.map(([key, label]) => [key, key === 'QPL' ? 'QP' : label]);
function intervalPoolLabel(pool) {
  return (INTERVAL_POOL_TABS.find(([key]) => key === pool) || ['', ''])[1];
}
const POOL_INDEX_VIEWS = [
  { scope: 'live', kind: 'interval', panel: 'intervalTopPanel', prefix: 'poolInterval' },
  { scope: 'hist', kind: 'rank', panel: 'histRankPointsPanel', prefix: 'histPoolRank' },
];
const poolIndexState = {
  live: { pool: '', data: null, key: '', error: '', req: 0 },
  hist: { pool: '', data: null, key: '', error: '', req: 0 },
};
function poolIndexKey(scope) {
  return scope === 'hist' ? state.histDateId + ':' + state.histScene : String(state.scene);
}
function bindPoolIndex() {
  POOL_INDEX_VIEWS.forEach((view) => {
    const panel = $(view.panel);
    if (!panel || panel.querySelector('.pool-switch')) return;
    const cum = view.kind === 'interval' ? $('intervalCum') : null;
    if (cum) cum.remove();
    const base = document.createElement('div');
    base.id = view.prefix + 'Base';
    while (panel.children.length > 1) base.appendChild(panel.children[1]);
    const bar = document.createElement('div');
    bar.className = 'pool-switch';
    bar.setAttribute('role', 'group');
    bar.setAttribute('aria-label', '彩池切換');
    bar.innerHTML = (cum ? INTERVAL_POOL_TABS : POOL_INDEX_TABS).map(([key, label]) =>
      '<button type="button" data-pool="' + key + '">' + label + '</button>').join('');
    bar.onclick = (ev) => {
      const btn = ev.target.closest('button[data-pool]');
      if (!btn) return;
      const st = poolIndexState[view.scope];
      st.pool = btn.getAttribute('data-pool');
      renderPoolIndex(view.scope);
      if (st.pool && (!st.data || st.key !== poolIndexKey(view.scope))) loadPoolIndex(view.scope);
    };
    const alt = document.createElement('div');
    alt.id = view.prefix + 'Alt';
    alt.className = 'pool-index';
    alt.innerHTML = '<p class="pool-note" id="' + view.prefix + 'Hint"></p><div class="cp-meta" id="'
      + view.prefix + 'Meta"></div><div id="' + view.prefix + 'Board"></div>';
    if (cum) {
      const nav = document.createElement('div');
      nav.id = 'indexTimeline';
      const top = document.createElement('div');
      top.className = 'fund-summary';
      top.id = 'intervalCumTop6';
      panel.append(bar, nav, top, ...bindIndexBars(indexFrames), base, alt, cum);
    } else {
      const nav = document.createElement('div');
      nav.id = 'histIndexTimeline';
      panel.append(bar, nav, ...bindIndexBars(histIndexFrames), base, alt);
    }
  });
  syncIndexTabs();
  renderPoolIndex('live');
  renderPoolIndex('hist');
}
function resetPoolIndex(scope) {
  const st = poolIndexState[scope];
  st.data = null; st.key = ''; st.error = ''; st.req += 1;
  if (scope === 'live') {
    state.liveRankPoints = null; st.baseError = false; resetIndexFrames();
    indexPlaces.key = ''; indexPlaces.places = {};
  } else {
    resetIndexFrames(histIndexFrames);
    histIndexFrames.rankMoved = false;
  }
  renderPoolIndex(scope);
}
async function loadPoolIndex(scope) {
  const st = poolIndexState[scope];
  if (!st.pool) return;
  const hist = scope === 'hist';
  if (hist && (state.histDateId == null || state.histScene == null)) return;
  const key = poolIndexKey(scope);
  const req = ++st.req;
  let url = '/api/pool-index?scene=' + encodeURIComponent(hist ? state.histScene : state.scene);
  if (hist) url += '&date_id=' + encodeURIComponent(state.histDateId);
  try {
    const res = await fetch(url);
    const data = await res.json();
    if (req !== st.req || key !== poolIndexKey(scope)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    st.data = data; st.key = key; st.error = '';
  } catch (e) {
    if (req !== st.req || key !== poolIndexKey(scope)) return;
    st.data = null; st.key = key; st.error = String(e.message || e);
  }
  renderPoolIndex(scope);
}
// One timeline per page: 區間資金指數 (live) and 歷史累計名次指數 (hist).
function newIndexFrames(scope, nav, prefix) {
  return { scope: scope, nav: nav, prefix: prefix, bound: false, sig: '', doc: null, latest: null, steps: {},
    at: null, view: null, shownAt: null, pending: false, tries: 0, timer: 0, token: 0, loading: false, error: '', rank: null };
}
const indexFrames = newIndexFrames('live', 'index', 'index');
const histIndexFrames = newIndexFrames('hist', 'hindex', 'histIndex');
function indexFramesOf(key) {
  return key === 'hist' || key === 'hindex' ? histIndexFrames : indexFrames;
}
function resetIndexFrames(f) {
  f = f || indexFrames;
  clearTimeout(f.timer);
  f.token += 1;
  f.sig = ''; f.doc = null; f.latest = null; f.steps = {}; f.at = null; f.view = null; f.shownAt = null;
  f.pending = false; f.tries = 0; f.loading = false; f.error = ''; f.rank = null;
  const nav = fundTimelineState(f.nav);
  nav.node = null; nav.busy = false; nav.again = false;
  paintIndexTimeline(f);
  closeIndexHorse(f);
  paintIndexBars(f);
}
function indexNodeNote(f) {
  f = f || indexFrames;
  if (f.view) return f.view.nodeNote;
  const nodes = f.doc && f.doc.raw.nodes;
  const last = nodes && nodes[nodes.length - 1];
  return last ? last[0] + ' 節點（' + shortTime(last[1]) + '）' : '';
}
function indexReplayFrame(f) {
  return (f || indexFrames).view;
}
function indexTabOpen(f) {
  if (!f.bound) return false;
  return f.scope === 'hist'
    ? state.page === 'history' && sectionTabOf('history') === 'rank'
    : (state.page || 'live') === 'live' && sectionTabOf('live') === 'interval';
}
function indexStepUrl(f, at) {
  let url = '/api/index-step?scene=' + encodeURIComponent(f.scope === 'hist' ? state.histScene : state.scene);
  if (f.scope === 'hist') url += '&date_id=' + encodeURIComponent(state.histDateId);
  else if (at && f.latest && f.latest.date_id != null) url += '&date_id=' + encodeURIComponent(f.latest.date_id);
  return at ? url + '&at=' + encodeURIComponent(at) : url;
}
async function getIndexStep(url) {
  const res = await fetch(url);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
// Latest bars and timeline. Only fetched while the tab is open.
async function loadIndexLatest(f) {
  if (!indexTabOpen(f) || f.loading || f.doc) return;
  if (f.scope === 'hist' && (state.histDateId == null || state.histScene == null)) return;
  if (f.latest && f.latest.sealed) return;
  const token = f.token;
  f.loading = true;
  try {
    const data = await getIndexStep(indexStepUrl(f));
    if (f.token !== token) return;
    f.latest = data; f.error = '';
  } catch (e) {
    if (f.token !== token) return;
    if (!f.latest) f.error = '資金棒形圖載入失敗';
  }
  f.loading = false;
  if (f.doc) return;
  if (f.scope === 'hist' && f.latest && f.latest.sealed && f.latest.timeline.frames.length > 1 && !f.sig) {
    f.sig = f.latest.date_id + ':' + f.latest.scene_num;
    fetchIndexFrames(f.token, f.latest.scene_num, f.latest.date_id, f);
  }
  paintIndexTimeline(f);
  paintIndexBars(f);
}
function syncIndexFrames() {
  const f = indexFrames;
  const rp = state.liveRankPoints;
  const sig = rp && rp.frozen && rp.date_id != null && Number(rp.scene_num) === Number(state.scene)
    ? rp.date_id + ':' + rp.scene_num + ':' + rp.snapshot_count + ':' + rp.first_seal_at : '';
  if (sig === f.sig) return;
  // Frames stepped through before 封盤 keep their place.
  const kept = f.latest && f.latest.sealed ? f.latest : null;
  const at = f.at, view = f.view, shownAt = f.shownAt;
  resetIndexFrames();
  f.sig = sig;
  f.at = at; f.view = view; f.shownAt = shownAt;
  f.latest = kept;
  paintIndexTimeline(f);
  paintIndexBars(f);
  loadIndexLatest(f);
  renderPoolIndex('live');
  if (sig) fetchIndexFrames(f.token, rp.scene_num, rp.date_id);
}
async function fetchIndexFrames(token, scene, dateId, f) {
  f = f || indexFrames;
  let doc = null;
  try {
    const res = await fetch('/api/index-frames?scene=' + encodeURIComponent(scene) + '&date_id=' + encodeURIComponent(dateId));
    if (res.ok) doc = await res.json();
  } catch (e) { doc = null; }
  if (f.token !== token) return;
  if (doc && doc.ready) {
    f.doc = { timeline: doc.timeline, sealed: true, raw: doc };
    f.pending = false;
    f.steps = {};
    if (f.at) {
      const frames = doc.timeline.frames;
      const idx = fundTimelineIndex(frames, f.at);
      f.at = idx >= frames.length - 1 ? null : frames[idx];
      showIndexFrame(idx, f);
      return;
    }
    paintIndexTimeline(f);
    paintIndexBars(f);
    if (f.scope === 'live') renderIntervalCum();
    return;
  }
  f.pending = !!(doc && doc.pending) && ++f.tries <= 20;
  paintIndexTimeline(f);
  if (f.pending) f.timer = setTimeout(() => fetchIndexFrames(token, scene, dateId, f), 15000);
}
function indexNavData(f) {
  if (f.doc) return f.doc;
  return f.latest && f.latest.timeline && f.latest.timeline.frames.length ? f.latest : null;
}
function paintIndexTimeline(f) {
  f = f || indexFrames;
  const box = $(f.prefix + 'Timeline');
  if (!box) return;
  const data = indexNavData(f);
  if (data) {
    const html = fundTimelineHtml(data, f.nav);
    const old = box.querySelector('[data-fund-replay]');
    if (old) patchFundHtml(old, html, true); else box.innerHTML = html;
    bindFundTimeline(box, data, f.nav);
  } else {
    box.innerHTML = f.pending ? '<div class="fund-replay">時間軸準備中，稍後自動出現</div>' : '';
  }
}
function unpackIndexFrame(doc, idx) {
  const frame = doc.frames[idx];
  const node = frame[0] == null ? null : doc.nodes[frame[0]];
  const out = unpackIndexView(doc, node, frame[1].map((i) => doc.intervals[i]));
  out.bars = doc.bars ? doc.bars[idx] : null;
  out.names = doc.names;
  return out;
}
function unpackIndexView(doc, node, intervals) {
  const ready = (doc.timeline.nodes || []).find((n) => n.fetched_at);
  const first = doc.nodes && doc.nodes.length ? doc.nodes[0][0] : (ready ? ready.label : 'T30');
  const out = {};
  out.nodeNote = node ? node[0] + ' 節點（' + shortTime(node[1]) + '）' : '';
  doc.categories.forEach((cat, c) => {
    const iv = intervals[c];
    const rp = node ? node[2][c] : [0, false, '累計排名由 ' + first + ' 節點開始顯示', []];
    out[cat] = {
      interval: {
        window: iv[0] ? { t1: iv[0], t2: iv[1] } : null, delta_pool: iv[2], empty_reason: iv[3],
        leaderboard: iv[5].map((r, i) => {
          const row = { rank: i + 1 };
          r.forEach((v, k) => { row[doc.interval_keys[k]] = v; });
          row.rate_per_sec = row.delta_investment_est == null ? null : row.delta_investment_est / iv[4];
          return row;
        }),
      },
      rank_points: {
        usable_intervals: rp[0], frozen: rp[1], empty_reason: rp[2],
        leaderboard: rp[3].map((r, i) => ({ rank: i + 1, horse: r[0], points: r[1], late_points: r[2], odds_win: r[3] })),
      },
    };
  });
  return out;
}
async function showIndexFrame(idx, f) {
  f = f || indexFrames;
  const nav = fundTimelineState(f.nav);
  if (f.doc || !f.at || f.steps[f.at]) {
    f.view = !f.at ? null : f.doc ? unpackIndexFrame(f.doc.raw, idx) : f.steps[f.at];
    f.shownAt = f.at;
    paintIndexView(f);
    return;
  }
  paintIndexTimeline(f);
  if (nav.busy) return;
  const token = f.token;
  nav.busy = true;
  paintIndexTimeline(f);
  while (f.at && !f.doc && !f.steps[f.at]) {
    const at = f.at;
    try {
      const data = await getIndexStep(indexStepUrl(f, at));
      if (f.token !== token) return;
      if (f.doc) break;
      const view = unpackIndexView(data, data.node, data.intervals);
      view.bars = data.bars; view.names = data.names;
      f.steps[at] = view;
    } catch (e) {
      if (f.token !== token) return;
      if (!f.doc) f.at = f.shownAt;
      break;
    }
  }
  nav.busy = false;
  if (f.doc) { paintIndexTimeline(f); return; }
  f.view = f.at ? f.steps[f.at] : null;
  f.shownAt = f.at;
  paintIndexView(f);
}
function paintIndexView(f) {
  closeIndexHorse(f);
  paintIndexTimeline(f);
  if (f.scope === 'live') paintLiveInterval();
  renderPoolIndex(f.scope);
}
function closeIndexHorse(f) {
  const box = f.bound && $(f.prefix + 'Horse');
  if (box && !box.hidden) { box.hidden = true; box.innerHTML = ''; box.horse = null; }
  const split = f.bound && $(f.prefix + 'Split');
  if (split) split.innerHTML = '';
}
function paintIndexBars(f) {
  const box = f.bound && $(f.prefix + 'Bars');
  if (!box) return;
  const src = f.doc ? f.doc.raw : f.latest;
  if (!src) {
    box.innerHTML = f.error ? '<p class="err">' + f.error + '</p>' : '';
    box.shown = '';
    delete fundBarsMotion[box.id];
    return;
  }
  const packed = f.view ? f.view.bars : f.doc ? (src.bars || [])[src.frames.length - 1] : src.bars;
  const pool = poolIndexState[f.scope].pool;
  let html;
  f.bars = null;
  if (packed) {
    const data = unpackFundBars(packed, src.categories.indexOf(pool), (f.view && f.view.names) || src.names, src.timeline && src.timeline.nodes);
    data.date_id = src.date_id; data.scene_num = src.scene_num;
    f.bars = data;
    html = fundBarsHtml(data, data.rows, f.scope === 'hist', pool);
  } else {
    html = '<div class="fund-bars"><div class="fund-bars-note">' + (src.empty_reason || '此刻沒有資金資料') + '</div></div>';
  }
  const split = $(f.prefix + 'Split'), open = $(f.prefix + 'Horse');
  if (split && open && open.horse) split.innerHTML = f.bars ? fundSplitHtml(f.bars, open.horse, pool) : '';
  if (box.shown === html) return;
  box.shown = html;
  patchFundHtml(box, html, false);
  animateFundBars(box, false);
}
function bindIndexBars(f) {
  const box = document.createElement('div');
  box.id = f.prefix + 'Bars';
  const detail = document.createElement('div');
  detail.id = f.prefix + 'Horse';
  detail.className = 'fund-detail fund-bars-detail';
  detail.hidden = true;
  box.onclick = (ev) => {
    if (ev.target.closest('[data-fund-bars-toggle]')) {
      if (!state.fundBarsClosed) state.fundBarsClosed = {};
      state.fundBarsClosed[f.scope] = !state.fundBarsClosed[f.scope];
      closeIndexHorse(f);
      paintIndexBars(f);
      return;
    }
    const col = ev.target.closest('[data-fund-horse]');
    const src = f.doc ? f.doc.raw : f.latest;
    if (!col || !src) return;
    const horse = col.getAttribute('data-fund-horse');
    if (detail.horse === horse) { closeIndexHorse(f); return; }
    detail.horse = horse;
    if (f.bars) split.innerHTML = fundSplitHtml(f.bars, horse, poolIndexState[f.scope].pool);
    openFundHorse(horse, { date_id: src.date_id, scene_num: src.scene_num, replay: !!f.shownAt, replay_at: f.shownAt }, detail.id);
  };
  const split = document.createElement('div');
  split.id = f.prefix + 'Split';
  f.bound = true;
  return [box, split, detail];
}
function syncIndexTabs() {
  [indexFrames, histIndexFrames].forEach((f) => {
    if (!f.bound) return;
    const box = $(f.prefix + 'Bars');
    const chart = box.querySelector('.fund-bars');
    if (!chart || !chart.offsetParent) delete fundBarsMotion[box.id];
    else if (!fundBarsMotion[box.id]) animateFundBars(box, true);
    if (indexTabOpen(f) && !f.latest) loadIndexLatest(f);
  });
}
function paintHistRank() {
  const f = histIndexFrames;
  const box = $('histRankPointsBoard');
  if (!f.bound || !box || poolIndexState.hist.pool) return;
  if (f.view) {
    const part = f.view[''].rank_points;
    renderRankPoints('histRankPointsBoard', 'histRankPointsMeta', part);
    if (!part.leaderboard.length) box.innerHTML = '<p class="empty">' + (part.empty_reason || '尚無資料') + '</p>';
    $('histRankPointsMeta').textContent = [f.view.nodeNote, $('histRankPointsMeta').textContent].filter(Boolean).join(' · ');
    f.rankMoved = true;
  } else if (f.rankMoved) {
    f.rankMoved = false;
    if (f.rank) renderRankPoints('histRankPointsBoard', 'histRankPointsMeta', f.rank);
    else { box.innerHTML = '<p class="empty">尚無累計分數</p>'; $('histRankPointsMeta').textContent = ''; }
  }
}
function paintLiveInterval() {
  const frame = indexReplayFrame();
  if (frame) paintIntervalBoard(frame[''].interval, true);
  else if (state.liveBoard) paintIntervalBoard(state.liveBoard, false);
}
const indexPlaces = { key: '', places: {}, at: 0, rows: { intervalCumTop6: null } };
function loadIndexPlaces() {
  const src = state.liveRankPoints || state.liveBoard;
  if (!src || src.date_id == null || Number(src.scene_num) !== Number(state.scene)) return;
  const key = src.date_id + ':' + src.scene_num;
  if (key === indexPlaces.key) {
    if (Object.keys(indexPlaces.places).length || Date.now() - indexPlaces.at < 30000) return;
  } else indexPlaces.places = {};
  indexPlaces.key = key; indexPlaces.at = Date.now();
  fetch('/api/results?scene=' + encodeURIComponent(src.scene_num) + '&date_id=' + encodeURIComponent(src.date_id))
    .then((res) => res.ok ? res.json() : null)
    .then((data) => {
      if (!data || indexPlaces.key !== key) return;
      indexPlaces.places = data.places || {};
      paintIndexTop6('intervalCumTop6');
    }).catch(() => {});
}
// Same picks as the funds table: first six with positive 累計名次 points.
function setIndexTop6(id, rows) {
  indexPlaces.rows[id] = rows && rows.length ? rows : null;
  paintIndexTop6(id);
}
function paintIndexTop6(id) {
  const box = $(id);
  if (!box) return;
  const rows = indexPlaces.rows[id];
  const frame = indexReplayFrame();
  const part = frame && frame[poolIndexState.live.pool];
  if (!rows) {
    box.innerHTML = part && !frame.nodeNote
      ? '<div class="fund-summary-row"><span class="index-node-note">' + part.rank_points.empty_reason + '</span></div>' : '';
    return;
  }
  const places = indexPlaces.places;
  const has = Object.keys(places).length > 0;
  const label = intervalPoolLabel(poolIndexState.live.pool);
  const picks = rows.filter((r) => r && r.horse != null && Number(r.points) > 0).slice(0, 6)
    .map((r) => fundPickHtml({ horse: r.horse, finish_place: places[String(r.horse)] }, has, false)).join('')
    || '<span class="fund-pick">—</span>';
  box.innerHTML = '<div class="fund-summary-row"><span class="fund-index-btn index-top6-tag">' + label
    + '排名指數</span><span class="fund-picks">' + picks + '</span>'
    + (indexNodeNote() ? '<span class="index-node-note">' + indexNodeNote() + '</span>' : '') + '</div>';
}
function renderIntervalCum() {
  paintIntervalCum();
  const meta = $('intervalCumMeta');
  const note = indexNodeNote();
  if (meta && note && meta.textContent) meta.textContent = note + ' · ' + meta.textContent;
}
function paintIntervalCum() {
  setIndexTop6('intervalCumTop6', null);
  const box = $('intervalCumBoard');
  if (!box) return;
  const st = poolIndexState.live;
  const label = intervalPoolLabel(st.pool);
  $('intervalCumTitle').textContent = '（' + label + '）';
  $('intervalCumMeta').textContent = '';
  const frame = indexReplayFrame();
  if (!frame && !st.pool) {
    if (state.liveRankPoints) renderRankPoints('intervalCumBoard', 'intervalCumMeta', state.liveRankPoints);
    else box.innerHTML = st.baseError ? '<p class="err">累計名次指數載入失敗</p>' : '<p class="empty">載入中…</p>';
    return;
  }
  if (!frame && st.key !== poolIndexKey('live')) { box.innerHTML = '<p class="empty">載入中…</p>'; return; }
  if (!frame && st.error) { box.innerHTML = '<p class="err">累計名次指數載入失敗</p>'; return; }
  const part = (frame ? frame[st.pool] : st.data.pools[st.pool]).rank_points;
  if (!(part.leaderboard || []).length) {
    box.innerHTML = '<p class="empty">' + (part.empty_reason || '尚無資料') + '</p>';
    return;
  }
  renderRankPoints('intervalCumBoard', 'intervalCumMeta', part);
  const meta = $('intervalCumMeta');
  if (st.pool) meta.textContent = meta.textContent.replace('參考', '展示');
}
function renderPoolIndex(scope) {
  const st = poolIndexState[scope];
  if (scope === 'live') renderIntervalCum(); else paintHistRank();
  paintIndexBars(indexFramesOf(scope));
  POOL_INDEX_VIEWS.filter((view) => view.scope === scope).forEach((view) => {
    const base = $(view.prefix + 'Base');
    if (!base) return;
    $(view.panel).querySelectorAll('.pool-switch button').forEach((btn) => {
      const on = btn.getAttribute('data-pool') === st.pool;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    base.hidden = !!st.pool;
    $(view.prefix + 'Alt').hidden = !st.pool;
    if (!st.pool) return;
    const boardId = view.prefix + 'Board', metaId = view.prefix + 'Meta';
    const box = $(boardId), meta = $(metaId), hint = $(view.prefix + 'Hint');
    meta.textContent = '';
    hint.textContent = '';
    if (scope === 'hist' && (state.histDateId == null || state.histScene == null)) {
      box.innerHTML = '<p class="empty">選擇賽馬日與場次</p>';
      return;
    }
    const frame = indexReplayFrame(indexFramesOf(scope));
    if (!frame && st.key !== poolIndexKey(scope)) { box.innerHTML = '<p class="empty">載入中…</p>'; return; }
    if (!frame && st.error) { box.innerHTML = '<p class="err"></p>'; box.firstChild.textContent = st.error; return; }
    const pool = scope === 'live'
      ? { ...(frame ? frame[st.pool] : st.data.pools[st.pool]), label: intervalPoolLabel(st.pool) }
      : { ...(frame ? frame[st.pool] : st.data.pools[st.pool]), label: (POOL_INDEX_TABS.find(([key]) => key === st.pool) || ['', ''])[1] };
    const combo = st.pool === 'QIN' || st.pool === 'QPL';
    hint.textContent = '只計' + pool.label + (st.pool === 'WIN' ? '（不含孖寶）' : combo ? '（每個組合兩匹馬平分）' : '')
      + '，只作展示，不計入綜合指數。';
    const part = view.kind === 'rank' ? pool.rank_points : pool.interval;
    const rows = part.leaderboard || [];
    if (!rows.length) {
      box.innerHTML = '<p class="empty">' + (part.empty_reason || '尚無資料') + '</p>';
      return;
    }
    if (view.kind === 'rank') {
      renderRankPoints(boardId, metaId, part);
      meta.textContent = pool.label + ' · ' + meta.textContent.replace('參考', '展示');
      if (frame && frame.nodeNote) meta.textContent = frame.nodeNote + ' · ' + meta.textContent;
      return;
    }
    meta.textContent = pool.label + ' · 滾動窗 ' + shortTime(part.window.t1) + ' → ' + shortTime(part.window.t2)
      + ' · 金額單位：萬 · 區間ΔP ' + moneyWan(part.delta_pool);
    let html = '<table><thead><tr><th>#</th><th>馬</th><th>' + pool.label + '流入</th><th>佔 ΔP</th><th>$/s</th><th>'
      + (combo ? '獨贏賠率' : '賠率') + '</th></tr></thead><tbody>';
    rows.forEach((e) => {
      const move = oddsMove(e.odds_t1, e.odds_t2);
      const odds = combo ? fmtOdds(e.odds_t2)
        : fmtOdds(e.odds_t1) + '→<span class="' + move.cls + '">' + fmtOdds(e.odds_t2) + '</span>';
      html += '<tr><td>' + e.rank + '</td><td>' + e.horse + '</td><td class="mono">' + moneyWan(e.delta_investment_est)
        + '</td><td>' + pct(e.share_of_delta_pool) + '</td><td class="mono">' + fmt(e.rate_per_sec)
        + '</td><td>' + odds + '</td></tr>';
    });
    box.innerHTML = html + '</tbody></table>';
  });
}

async function loadRankPoints(seq, scene) {
  loadPoolIndex('live');
  loadIndexLatest(indexFrames);
  seq = seq == null ? state.loadSeq : seq;
  scene = scene == null ? state.scene : scene;
  try {
    const res = await fetch('/api/rank-points?scene=' + encodeURIComponent(scene));
    const data = await res.json();
    if (!liveLoadCurrent(seq, scene)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.liveRankPoints = data;
    poolIndexState.live.baseError = false;
    loadIndexPlaces();
    syncIndexFrames();
    if (!poolIndexState.live.pool) renderIntervalCum();
    renderLiveOverview();
  } catch (e) {
    if (!liveLoadCurrent(seq, scene)) return;
    state.liveRankPoints = null;
    poolIndexState.live.baseError = true;
    if (!poolIndexState.live.pool) renderIntervalCum();
    renderLiveOverview();
  }
}

function fmtRatio(n) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  return Number(n).toFixed(2);
}
function fmtScore(n) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  const pts = Number(n) * 100;
  const digits = Math.abs(pts) < 1 && pts !== 0 ? 2 : 1;
  return pts.toFixed(digits);
}

function renderIndexRank(boardId, rows, showRatio) {
  const box = $(boardId);
  if (!box) return;
  if (!rows || !rows.length) {
    box.innerHTML = '<p class="empty">尚無累計分數</p>';
    return;
  }
  const fin = histFinish(boardId);
  let html = '<table><thead><tr><th>#</th><th>馬</th>' + finishHead(fin) + '<th>分數（點）</th>'
    + (showRatio ? '<th>比值</th>' : '')
    + '<th>前6</th><th>獨贏</th></tr></thead><tbody>';
  rows.forEach((e) => {
    html += '<tr class="' + (e.in_top6 ? 'top6' : '') + '"><td>'
      + (e.rank == null ? '—' : e.rank) + '</td><td>' + e.horse
      + '</td>' + finishCell(fin, e.horse) + '<td class="mono">' + fmtScore(e.score) + '</td>'
      + (showRatio ? ('<td class="mono">' + fmtRatio(e.ratio) + '</td>') : '')
      + '<td>' + (e.in_top6 ? '<span class="top6-tag">前6</span>' : '')
      + '</td><td>' + fmtOdds(e.odds_win) + '</td></tr>';
  });
  html += '</tbody></table>';
  box.innerHTML = html;
}

function renderIndexStats(statsId, rows) {
  const box = $(statsId);
  if (!box) return;
  if (!rows || !rows.length) {
    box.innerHTML = '<p class="empty">尚無累計分數</p>';
    return;
  }
  const fin = histFinish(statsId);
  let html = '<table><thead><tr><th>#</th><th>馬</th>' + finishHead(fin) + '<th>累計分數（點）</th><th>正分前6次數</th></tr></thead><tbody>';
  rows.forEach((e) => {
    html += '<tr><td>' + (e.rank == null ? '—' : e.rank) + '</td><td>' + e.horse
      + '</td>' + finishCell(fin, e.horse) + '<td class="mono">' + fmtScore(e.cum_score) + '</td><td class="mono">'
      + (e.pick_count != null ? e.pick_count : '—') + '</td></tr>';
  });
  html += '</tbody></table>';
  box.innerHTML = html;
}

function renderIndexBoard(metaId, boardId, statsId, block, data, valueKey, valueLabel) {
  const meta = $(metaId);
  if (meta) {
    if (!data || !block) {
      meta.textContent = '';
    } else {
      const frozen = data.frozen ? ' · 已封盤，已凍結' : '';
      const firstAt = block.first_at
        ? (' · 基準 ' + shortTime(block.first_at) + (data.baseline_fallback ? '（T-30 後備）' : ''))
        : '';
      const sealedNow = !!(data && (data.frozen || data.race_state === 'sealed' || data.lifecycle === 'SEALED'));
      const nowAt = block.now_at ? ((sealedNow ? '封盤時間 ' : '現在 ') + shortTime(block.now_at)) : '';
      meta.textContent = '參考 · ' + nowAt + firstAt
        + ' · 抽幀 ' + (block.sampled_frames || 0) + '/' + (block.scoring_snapshot_count || data.scoring_snapshot_count || 0)
        + '（固定時間格）'
        + ' · 分數以點顯示，1 點＝1%'
        + frozen;
    }
  }
  if (!block || block.empty) {
    const reason = (block && block.empty_reason)
      ? block.empty_reason
      : '尚無累計分數';
    if ($(boardId)) $(boardId).innerHTML = '<p class="empty">' + reason + '</p>';
  } else {
    renderIndexRank(boardId, block.leaderboard || [], valueKey === 'ratio');
  }
  renderIndexStats(statsId, (block && block.stats) || []);
}

function renderIndexBoards(data, hist) {
  const shorten = data && data.shorten;
  const gap = data && data.gap_widen;
  renderIndexBoard(
    hist ? 'histIndexShortenMeta' : 'indexShortenMeta',
    hist ? 'histIndexShortenBoard' : 'indexShortenBoard',
    hist ? 'histIndexShortenStats' : 'indexShortenStats',
    shorten, data, 'ratio', '比值'
  );
  renderIndexBoard(
    hist ? 'histIndexGapMeta' : 'indexGapMeta',
    hist ? 'histIndexGapBoard' : 'indexGapBoard',
    hist ? 'histIndexGapStats' : 'indexGapStats',
    gap, data, 'score', '分數'
  );
}

async function loadIndexBoards(seq, scene) {
  seq = seq == null ? state.loadSeq : seq;
  scene = scene == null ? state.scene : scene;
  try {
    const res = await fetch('/api/index-boards?scene=' + encodeURIComponent(scene));
    const data = await res.json();
    if (!liveLoadCurrent(seq, scene)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.liveIndexBoards = data;
    renderIndexBoards(data, false);
    renderLiveOverview();
  } catch (e) {
    if (!liveLoadCurrent(seq, scene)) return;
    state.liveIndexBoards = null;
    if ($('indexShortenBoard')) $('indexShortenBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
    if ($('indexGapBoard')) $('indexGapBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
    if ($('indexShortenMeta')) $('indexShortenMeta').textContent = '';
    if ($('indexGapMeta')) $('indexGapMeta').textContent = '';
    renderLiveOverview();
  }
}

function renderConsensus(boardId, data) {
  const box = $(boardId);
  if (!box) return;
  const rows = (data && Array.isArray(data.horses)) ? data.horses : [];
  if (!rows.length) {
    box.innerHTML = '<p class="empty">尚無綜合指數</p>';
    return;
  }
  const rankLabels = [
    ['interval', '區間'],
    ['rank_points', '累計分'],
    ['shorten', '落飛'],
    ['gap', '位置'],
    ['cumulative', '累計金'],
    ['sudden', '突發'],
  ];
  const fin = histFinish(boardId);
  const prevOverlap = box.querySelector ? box.querySelector('details.overlap') : null;
  const overlapOpen = !!(prevOverlap && prevOverlap.open);
  box.innerHTML = '<div class="consensus-nums">' + rows.map((row) => {
    const ranks = row.ranks || {};
    const rankText = rankLabels.map((pair) => {
      const got = ranks[pair[0]];
      return pair[1] + ' ' + (got == null ? '—' : got);
    }).join('<br>');
    return '<div class="consensus-num"><span class="ord">#' + row.rank
      + '</span><span class="horse">' + row.horse + '</span>'
      + '<span class="odds">獨贏 ' + fmtOdds(row.odds_win)
      + '<br>位置 ' + fmtOdds(row.odds_pla)
      + '<br>市場熱門名次 ' + (row.market_rank == null ? '—' : '第 ' + row.market_rank)
      + (fin ? '<br><span' + (finishHit(fin, row.horse) ? ' class="finish-hit"' : '') + '>賽果 '
        + finishText(fin, row.horse) + '</span>' : '')
      + '</span>'
      + '<span class="ranks">所獲名次<br>' + rankText + '</span></div>';
  }).join('') + '</div>' + overlapHtml(data.overlap, rankLabels, overlapOpen);
}

function overlapHtml(overlap, rankLabels, open) {
  const rows = (overlap && overlap.rows) || [];
  if (!rows.length) return '';
  const short = Object.fromEntries(rankLabels);
  let html = '<details class="overlap"' + (open ? ' open' : '') + '><summary>各指數頭 3 名重疊</summary>'
    + '<p class="hint">每格是兩個指數頭 3 名中相同的匹數。市場熱門對照頭 3 名：'
    + ((overlap.market || []).join('、') || '—') + '。</p>'
    + '<div class="returns-scroll"><table class="overlap-table"><thead><tr><th>指數</th><th>頭 3 名</th><th>市場熱門對照</th>'
    + rows.map((row) => '<th>' + (short[row.id] || row.label_zh) + '</th>').join('')
    + '</tr></thead><tbody>';
  rows.forEach((row) => {
    html += '<tr><td>' + row.label_zh + '</td><td>' + ((row.horses || []).join('、') || '—') + '</td>'
      + '<td class="mono">' + row.market + '</td>'
      + rows.map((other) => '<td class="mono">'
        + (other.id === row.id ? '—' : ((row.with || {})[other.id] ?? '—')) + '</td>').join('')
      + '</tr>';
  });
  return html + '</tbody></table></div></details>';
}

async function loadConsensus(seq, scene) {
  seq = seq == null ? state.loadSeq : seq;
  scene = scene == null ? state.scene : scene;
  try {
    const res = await fetch('/api/consensus?scene=' + encodeURIComponent(scene));
    const data = await res.json();
    if (!liveLoadCurrent(seq, scene)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.liveConsensus = data;
    renderConsensus('consensusBoard', data);
    renderLiveOverview();
  } catch (e) {
    if (!liveLoadCurrent(seq, scene)) return;
    state.liveConsensus = null;
    if ($('consensusBoard')) {
      $('consensusBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
    }
    renderLiveOverview();
  }
}

async function loadHistConsensus(dateId, scene, seq) {
  if (!$('histConsensusBoard')) return;
  try {
    const res = await histFetch(
      '/api/consensus?scene=' + encodeURIComponent(scene)
      + '&date_id=' + encodeURIComponent(dateId)
    );
    const data = await res.json();
    if (seq != null && !histLoadCurrent(seq, dateId, scene)) return;
    if (seq == null && (state.histDateId !== dateId || state.histScene !== scene)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    renderConsensus('histConsensusBoard', data);
  } catch (e) {
    if (seq != null && !histLoadCurrent(seq, dateId, scene)) return;
    if (seq == null && (state.histDateId !== dateId || state.histScene !== scene)) return;
    $('histConsensusBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
  }
}

async function loadAnomalies(seq, scene) {
  seq = seq == null ? state.loadSeq : seq;
  scene = scene == null ? state.scene : scene;
  try {
    const res = await fetch('/api/anomalies?scene=' + encodeURIComponent(scene));
    const data = await res.json();
    if (!liveLoadCurrent(seq, scene)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.liveAnomalies = data;
    renderCountBoard('countBoard', data.count_board || []);
    renderLiveAnomalies(data.live_board || []);
    renderLiveOverview();
  } catch (e) {
    if (!liveLoadCurrent(seq, scene)) return;
    state.liveAnomalies = null;
    $('countBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
    $('liveAnomalyBoard').innerHTML = '<p class="empty">即時異常載入失敗</p>';
    renderLiveOverview();
  }
}

function checkpointUsesSealAxis(board, history) {
  if (history) return true;
  return !!(board && (board.sealed || board.anchor === 'sealed'));
}

function checkpointMinutes(label) {
  if (!label || String(label).indexOf('T-') !== 0) return null;
  const minutes = Number(String(label).slice(2));
  return Number.isFinite(minutes) ? minutes : null;
}

function checkpointTimingZh(board) {
  if (!board) return '';
  if (board.sealed || board.anchor === 'sealed') return '按鈕＝封盤前 N 分鐘';
  if (board.anchor === 'provided') return '按鈕＝指定時間前 N 分鐘';
  return '按鈕＝最新快照前 N 分鐘（未固定）';
}

function labelZh(label) {
  return label === 'SEALED' ? '封盤' : label;
}

function checkpointButtonLabel(label, board, history) {
  if (label === 'SEALED') return '封盤';
  const minutes = checkpointMinutes(label);
  if (minutes == null) return labelZh(label);
  return (checkpointUsesSealAxis(board, history) ? '封盤前 ' : '最新快照前 ')
    + minutes + ' 分鐘';
}

function checkpointClockZh(frame) {
  const when = checkpointSampleTime(frame);
  return when ? shortTime(when) : '';
}

function checkpointButtonHtml(frame, board, history) {
  const name = checkpointButtonLabel(frame.label, board, history);
  const clock = checkpointClockZh(frame);
  return name + (clock ? ('<span class="cp-tab-time">' + clock + '</span>') : '');
}

function checkpointPeriodZh(frame, board, history) {
  const name = checkpointButtonLabel(frame.label, board, history);
  const clock = checkpointClockZh(frame);
  const fromLabel = frame && frame.interval_from;
  const fromName = (!fromLabel || fromLabel === 'late_window_start')
    ? (history ? '開始賠率' : '晚窗起點')
    : checkpointButtonLabel(fromLabel, board, history);
  return name + (clock ? (' · ' + clock) : '')
    + ' · 區間 ' + fromName + ' → ' + name;
}

const HIST_TIMELINE_NODES = [
  { key: 'start', label: '開始賠率', minutes: null },
  { key: 'T-30', label: '封盤前 30 分鐘', minutes: 30 },
  { key: 'T-15', label: '封盤前 15 分鐘', minutes: 15 },
  { key: 'T-10', label: '封盤前 10 分鐘', minutes: 10 },
  { key: 'T-5', label: '封盤前 5 分鐘', minutes: 5 },
  { key: 'T-4', label: '封盤前 4 分鐘', minutes: 4 },
  { key: 'T-3', label: '封盤前 3 分鐘', minutes: 3 },
  { key: 'T-2', label: '封盤前 2 分鐘', minutes: 2 },
  { key: 'T-1', label: '封盤前 1 分鐘', minutes: 1 },
  { key: 'SEALED', label: '封盤', minutes: 0 },
];

function histAxisZh(label) {
  if (label === 'late_window_start' || label === 'start') return '開始賠率';
  if (label === 'SEALED') return '封盤';
  const minutes = checkpointMinutes(label);
  if (minutes != null) return '封盤前 ' + minutes + ' 分鐘';
  return labelZh(label);
}

function intervalFromZh(frame, board, history) {
  const from = frame && frame.interval_from;
  if (!from || from === 'late_window_start') return '晚窗起點';
  return checkpointButtonLabel(from, board, history);
}

function histIntervalFromZh(frame) {
  const from = frame && frame.interval_from;
  if (!from || from === 'late_window_start') return '開始賠率';
  return histAxisZh(from);
}

function rankCurveAxisZh(label, board, history) {
  if (label === 'late_window_start' || label === 'start') return '開始';
  if (label === 'SEALED') return '封盤';
  const minutes = checkpointMinutes(label);
  if (minutes == null) return labelZh(label);
  return (checkpointUsesSealAxis(board, history) ? '封' : '前') + minutes + '分';
}

function histHasStartOdds(board) {
  if (!board) return false;
  const frames = board.frames || [];
  if (!frames.length) return false;
  const first = frames[0];
  const rows = first.leaderboard || [];
  if (rows.some((row) => row && row.odds_t0 != null)) return true;
  return !!(board.late_window_start || first.interval_from_t);
}

function histStartOddsRows(board) {
  const first = board && board.frames && board.frames[0];
  const rows = (first && first.leaderboard) || [];
  return rows
    .filter((row) => row && row.odds_t0 != null)
    .map((row) => ({ horse: row.horse, odds: row.odds_t0 }))
    .sort((a, b) => {
      if (a.odds !== b.odds) return a.odds - b.odds;
      return Number(a.horse) - Number(b.horse);
    });
}

function availableHistTimelineNodes(board) {
  const frames = (board && board.frames) || [];
  const labels = new Set(frames.map((f) => f.label));
  return HIST_TIMELINE_NODES.filter((node) => {
    if (node.key === 'start') return histHasStartOdds(board);
    return labels.has(node.key);
  });
}

function renderHistStartOdds(board) {
  const rows = histStartOddsRows(board);
  const when = board && (board.late_window_start || ((board.frames || [])[0] || {}).interval_from_t);
  if (!rows.length) {
    return '<p class="empty">此場沒有已存的開始賠率</p>';
  }
  let html = '<p class="cp-meta">開始賠率'
    + (when ? (' · ' + when) : '')
    + ' · 只列已存獨贏賠率，不補缺</p>';
  html += '<table><thead><tr><th>#</th><th>馬</th><th>獨贏</th></tr></thead><tbody>';
  rows.forEach((row, i) => {
    html += '<tr><td>' + (i + 1) + '</td><td>' + row.horse + '</td><td>'
      + fmtOdds(row.odds) + '</td></tr>';
  });
  html += '</tbody></table>';
  return html;
}

function renderHistIntervalRail(board, selectedKey) {
  const rail = $('histIntervalRail');
  if (!rail) return;
  const nodes = availableHistTimelineNodes(board);
  if (!nodes.length) {
    rail.innerHTML = '';
    return;
  }
  const selectedIdx = Math.max(0, nodes.findIndex((node) => node.key === selectedKey));
  const fracAt = (i) => (nodes.length === 1 ? 0 : i / (nodes.length - 1));
  const fillPct = fracAt(selectedIdx) * 100;
  let html = '<div class="interval-rail-inner"><div class="interval-rail-track">'
    + '<div class="interval-rail-fill" style="width:' + fillPct + '%"></div></div>';
  nodes.forEach((node, i) => {
    const frac = fracAt(i);
    const left = 'calc(1.15rem + (100% - 2.3rem) * ' + frac + ')';
    const cls = [
      'interval-node',
      node.key === 'start' ? 'start' : '',
      i < selectedIdx ? 'passed' : '',
      node.key === selectedKey ? 'on' : '',
    ].filter(Boolean).join(' ');
    html += '<button type="button" class="' + cls + '" data-node="' + node.key
      + '" role="tab" aria-selected="' + (node.key === selectedKey ? 'true' : 'false')
      + '" style="left:' + left + '"><span class="interval-node-label">'
      + node.label + '</span><span class="interval-node-dot"></span></button>';
  });
  html += '</div>';
  rail.innerHTML = html;
}

function selectHistTimelineNode(key) {
  const board = state.histCheckpoints;
  if (!board || !board.frames || !board.frames.length) return;
  const nodes = availableHistTimelineNodes(board);
  if (!nodes.some((node) => node.key === key)) return;
  state.histTimelineKey = key;
  if (key !== 'start') {
    const idx = board.frames.findIndex((f) => f.label === key);
    if (idx >= 0) state.histNodeReplayIndex = idx;
    if (state.histCpLabel !== key) {
      state.histCpLabel = key;
      renderCheckpoints('histCpTabs', 'histCpMeta', 'histCpBoard', board, key, (l) => { state.histCpLabel = l; });
    }
  }
  applyNodeReplay(true);
}

function foldHelpText() {
  const skipIds = {
    histHint: true,
    histNodeReplayLabel: true,
    nodeReplayLabel: true,
    replayTime: true,
  };
  document.querySelectorAll('p.hint, p.sub').forEach((el) => {
    if (el.dataset.helpFolded) return;
    if (el.id && skipIds[el.id]) return;
    if (el.classList.contains('incomplete-note')) return;
    if (!String(el.textContent || '').trim()) return;
    el.dataset.helpFolded = '1';
    el.classList.add('help-body');
    el.hidden = true;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'help-q';
    btn.textContent = '?';
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-label', '說明');
    btn.addEventListener('click', () => {
      const open = el.hidden;
      el.hidden = !open;
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    const heading = helpHeadingFor(el);
    if (heading) heading.appendChild(btn);
    else el.parentNode.insertBefore(btn, el);
  });
}

function helpHeadingFor(el) {
  const panel = el.closest('.panel, .ver-card, .top > div, .view');
  if (!panel) return null;
  if (el.classList.contains('sub')) return panel.querySelector('h1');
  const headings = panel.querySelectorAll('h2, h3');
  let found = null;
  headings.forEach((h) => {
    if (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) found = h;
  });
  return found;
}

function renderIntervalTable(rows, emptyText, fin) {
  if (!rows || !rows.length) {
    return '<p class="empty">' + (emptyText || '此區間尚無可用賠率馬匹') + '</p>';
  }
  const comboCol = rows.some((e) => e.delta_combo != null);
  let html = '<table><thead><tr><th>#</th><th>馬</th>' + finishHead(fin) + '<th>區間合計</th><th>ΔWIN</th><th>ΔPLA</th>'
    + (comboCol ? '<th>Δ連贏+位置Q</th>' : '') + '<th>佔區間ΔP</th><th>累計參考</th><th>賠率</th></tr></thead><tbody>';
  rows.forEach((e) => {
    html += '<tr><td>' + e.rank + '</td><td>' + e.horse + '</td>' + finishCell(fin, e.horse) + '<td class="mono">'
      + moneyWan(e.delta_investment_est) + '</td><td class="mono">' + moneyWan(e.delta_win)
      + '</td><td class="mono">' + moneyWan(e.delta_pla) + '</td>'
      + (comboCol ? '<td class="mono">' + moneyWan(e.delta_combo) + '</td>' : '') + '<td>' + pct(e.share_of_delta_pool)
      + '</td><td class="mono">' + moneyWan(e.cum_combined) + '</td><td>'
      + fmtOdds(e.odds) + '</td></tr>';
  });
  html += '</tbody></table>';
  return html;
}

function frameByLabel(board, label) {
  if (!board || !board.frames) return null;
  return board.frames.find((f) => f.label === label) || board.frames[board.frames.length - 1];
}

function renderLiveIntervalBoard() {
  /* Live board is painted from the rolling-window leaderboard, not checkpoint nodes. */
}

function rankingHorses(frame) {
  return (frame && frame.leaderboard ? frame.leaderboard : []).map((r) => String(r.horse));
}

function defaultRankCurveHorses(frame) {
  return rankingHorses(frame).slice(0, RANK_CURVE_DEFAULT_N);
}

function selectedRankCurveHorses(history, frame, curveHorses) {
  const pick = history ? state.histRankCurveHorses : state.rankCurveHorses;
  const field = rankingHorses(frame);
  const allowed = new Set((field.length ? field : (curveHorses || []).map(String)));
  const source = pick == null ? defaultRankCurveHorses(frame) : pick.map(String);
  return source.filter((h) => allowed.has(h));
}

function horseCurveColor(horse) {
  const n = parseInt(horse, 10);
  const idx = Number.isFinite(n) && n > 0 ? n - 1 : 0;
  return CURVE_COLORS[idx % CURVE_COLORS.length];
}

function renderRankCurvePicks(history, frame) {
  const box = $(history ? 'histRankCurvePicks' : 'rankCurvePicks');
  if (!box) return;
  const ranked = rankingHorses(frame);
  if (!ranked.length) {
    box.innerHTML = '';
    return;
  }
  const selected = new Set(selectedRankCurveHorses(history, frame, ranked));
  const pickOn = history ? state.histRankCurveHorses != null : state.rankCurveHorses != null;
  box.innerHTML = '<span class="pick-label">曲線顯示</span>'
    + ranked.map((h) => {
      const on = selected.has(h) ? ' on' : '';
      return '<button type="button" class="rank-pick' + on + '" data-horse="' + h
        + '" aria-pressed="' + (selected.has(h) ? 'true' : 'false') + '">'
        + '<span class="pick-name">馬 ' + h + '</span>'
        + '<i class="pick-swatch" style="background:' + horseCurveColor(h) + '"></i>'
        + '</button>';
    }).join('')
    + (pickOn ? '<button type="button" class="reset" data-reset="1">前 6</button>' : '');
}

function toggleRankCurveHorse(history, horse) {
  const board = history ? state.histCheckpoints : state.checkpoints;
  if (!board || !board.frames || !board.frames.length) return;
  let idx = history ? state.histNodeReplayIndex : state.nodeReplayIndex;
  idx = Math.max(0, Math.min(idx, board.frames.length - 1));
  const frame = (history && state.histTimelineKey === 'start') ? board.frames[0] : board.frames[idx];
  const current = selectedRankCurveHorses(history, frame, rankingHorses(frame));
  const next = new Set(current);
  if (next.has(String(horse))) next.delete(String(horse));
  else next.add(String(horse));
  const ranked = rankingHorses(frame);
  const chosen = ranked.filter((h) => next.has(h));
  if (history) state.histRankCurveHorses = chosen;
  else state.rankCurveHorses = chosen;
  applyNodeReplay(history);
}

function resetRankCurveHorses(history) {
  if (history) state.histRankCurveHorses = null;
  else state.rankCurveHorses = null;
  applyNodeReplay(history);
}

function drawRankCurve(canvasId, legendId, board, selectedIndex, visibleHorses) {
  const canvas = $(canvasId);
  const legend = $(legendId);
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  if (legend) legend.innerHTML = '';
  const curve = board && board.rank_curve;
  if (!curve || !curve.points || curve.points.length < 1 || !(curve.horses || []).length) {
    canvas.removeAttribute('data-visible-horses');
    ctx.fillStyle = '#8b9aab';
    ctx.font = '14px sans-serif';
    ctx.fillText('尚無區間排名曲線', 24, H / 2);
    return;
  }
  const allHorses = curve.horses.map(String);
  const horses = (visibleHorses || []).map(String).filter((h) => allHorses.includes(h));
  canvas.setAttribute('data-visible-horses', horses.join(','));
  const pts = curve.points;
  if (!horses.length) {
    ctx.fillStyle = '#8b9aab';
    ctx.font = '14px sans-serif';
    ctx.fillText('請點選要顯示的馬', 24, H / 2);
    return;
  }
  let maxRank = 1;
  allHorses.forEach((h) => {
    pts.forEach((p) => {
      if (p.ranks && p.ranks[h] != null) maxRank = Math.max(maxRank, p.ranks[h]);
    });
  });
  const pad = { l: 40, r: 58, t: 18, b: 32 };
  const xAt = (i) => pad.l + (pts.length === 1 ? 0 : (i / (pts.length - 1)) * (W - pad.l - pad.r));
  const yAt = (rank) => pad.t + ((rank - 1) / Math.max(1, maxRank - 1)) * (H - pad.t - pad.b);
  ctx.strokeStyle = '#2a3542';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(pad.l, pad.t);
  ctx.lineTo(pad.l, H - pad.b);
  ctx.lineTo(W - pad.r, H - pad.b);
  ctx.stroke();
  ctx.fillStyle = '#8b9aab';
  ctx.font = '11px sans-serif';
  ctx.fillText('1', 18, pad.t + 4);
  ctx.fillText(String(maxRank), 12, H - pad.b);
  const historyAxis = canvasId === 'histRankCurveCanvas';
  pts.forEach((p, i) => {
    const axisText = rankCurveAxisZh(p.label, board, historyAxis);
    const tw = ctx.measureText(axisText).width;
    ctx.fillText(axisText, xAt(i) - tw / 2, H - 8);
  });
  horses.forEach((h) => {
    const color = horseCurveColor(h);
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    let started = false;
    pts.forEach((p, i) => {
      const rank = p.ranks ? p.ranks[h] : null;
      if (rank == null) return;
      const x = xAt(i), y = yAt(rank);
      if (!started) { ctx.moveTo(x, y); started = true; }
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    pts.forEach((p, i) => {
      const rank = p.ranks ? p.ranks[h] : null;
      if (rank == null) return;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(xAt(i), yAt(rank), 3, 0, Math.PI * 2);
      ctx.fill();
    });
  });
  const sel = selectedIndex != null ? selectedIndex : pts.length - 1;
  if (sel >= 0 && sel < pts.length) {
    const x = xAt(sel);
    ctx.strokeStyle = '#e8eef4';
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(x, pad.t);
    ctx.lineTo(x, H - pad.b);
    ctx.stroke();
    ctx.setLineDash([]);
    const p = pts[sel];
    horses.forEach((h) => {
      const rank = p.ranks ? p.ranks[h] : null;
      const amt = p.amounts ? p.amounts[h] : null;
      if (rank == null) return;
      ctx.fillStyle = horseCurveColor(h);
      ctx.font = '10px sans-serif';
      const text = moneyWan(amt);
      const tw = ctx.measureText(text).width;
      const leftSide = sel >= pts.length - 1 || (xAt(sel) + 8 + tw) > (W - 4);
      const tx = leftSide ? (xAt(sel) - 8 - tw) : (xAt(sel) + 6);
      ctx.fillText(text, tx, yAt(rank) - 4);
    });
  }
  if (legend) {
    const p = (sel >= 0 && sel < pts.length) ? pts[sel] : null;
    horses.forEach((h) => {
      const color = horseCurveColor(h);
      const rank = p && p.ranks ? p.ranks[h] : null;
      const amt = p && p.amounts ? p.amounts[h] : null;
      legend.innerHTML += '<span><i style="background:' + color + '"></i>馬 ' + h
        + (rank != null ? (' · #' + rank) : '')
        + (amt != null ? (' · ' + moneyWan(amt)) : '') + '</span>';
    });
  }
}

function syncNodeReplayFromLabel(board, label, history) {
  if (!board || !board.frames) return;
  const idx = board.frames.findIndex((f) => f.label === label);
  if (idx < 0) return;
  if (history) {
    state.histNodeReplayIndex = idx;
    state.histTimelineKey = label;
  } else {
    state.nodeReplayIndex = idx;
    if ($('nodeReplayScrub')) $('nodeReplayScrub').value = String(idx);
  }
  applyNodeReplay(history);
}

function applyNodeReplay(history) {
  const board = history ? state.histCheckpoints : state.checkpoints;
  const canvasId = history ? 'histRankCurveCanvas' : 'rankCurveCanvas';
  const legendId = history ? 'histRankCurveLegend' : 'rankCurveLegend';
  const labelId = history ? 'histNodeReplayLabel' : 'nodeReplayLabel';
  const boardId = history ? 'histNodeReplayBoard' : 'nodeReplayBoard';
  const scrub = history ? null : $('nodeReplayScrub');
  if (!board || !board.frames || !board.frames.length) {
    renderRankCurvePicks(history, null);
    drawRankCurve(canvasId, legendId, null, null, []);
    if ($(labelId)) $(labelId).textContent = '';
    if ($(boardId)) $(boardId).innerHTML = '';
    if (history) renderHistIntervalRail(null, null);
    return;
  }
  if (history) {
    applyHistNodeReplay(board);
    return;
  }
  if (scrub) scrub.max = String(board.frames.length - 1);
  let idx = state.nodeReplayIndex;
  const replayOn = $('nodeReplayMode') && $('nodeReplayMode').checked;
  if (!replayOn) {
    const latest = board.latest_label || board.frames[board.frames.length - 1].label;
    idx = Math.max(0, board.frames.findIndex((f) => f.label === latest));
  }
  idx = Math.max(0, Math.min(idx, board.frames.length - 1));
  state.nodeReplayIndex = idx;
  if (scrub) scrub.value = String(idx);
  const frame = board.frames[idx];
  const visible = selectedRankCurveHorses(
    false,
    frame,
    (board.rank_curve && board.rank_curve.horses) || []
  );
  renderRankCurvePicks(false, frame);
  drawRankCurve(canvasId, legendId, board, idx, visible);
  if ($(labelId)) {
    $(labelId).textContent = checkpointPeriodZh(frame, board, false);
  }
  if ($(boardId)) {
    $(boardId).innerHTML = renderIntervalTable(frame.leaderboard || [], null, histFinish(boardId));
  }
}

function applyHistNodeReplay(board) {
  const nodes = availableHistTimelineNodes(board);
  const latest = board.latest_label || board.frames[board.frames.length - 1].label;
  let key = state.histTimelineKey;
  if (!key || !nodes.some((node) => node.key === key)) {
    key = nodes.some((node) => node.key === latest) ? latest : (nodes[nodes.length - 1] || {}).key;
  }
  state.histTimelineKey = key || null;
  renderHistIntervalRail(board, state.histTimelineKey);
  if (state.histTimelineKey === 'start') {
    const frame = board.frames[0];
    const visible = selectedRankCurveHorses(
      true,
      frame,
      (board.rank_curve && board.rank_curve.horses) || []
    );
    renderRankCurvePicks(true, frame);
    drawRankCurve('histRankCurveCanvas', 'histRankCurveLegend', board, -1, visible);
    if ($('histNodeReplayLabel')) {
      $('histNodeReplayLabel').textContent = '開始賠率'
        + (board.late_window_start ? (' · ' + board.late_window_start) : '');
    }
    if ($('histNodeReplayBoard')) {
      $('histNodeReplayBoard').innerHTML = renderHistStartOdds(board);
    }
    return;
  }
  let idx = board.frames.findIndex((f) => f.label === state.histTimelineKey);
  if (idx < 0) idx = Math.max(0, board.frames.findIndex((f) => f.label === latest));
  idx = Math.max(0, Math.min(idx, board.frames.length - 1));
  state.histNodeReplayIndex = idx;
  const frame = board.frames[idx];
  const visible = selectedRankCurveHorses(
    true,
    frame,
    (board.rank_curve && board.rank_curve.horses) || []
  );
  renderRankCurvePicks(true, frame);
  drawRankCurve('histRankCurveCanvas', 'histRankCurveLegend', board, idx, visible);
  if ($('histNodeReplayLabel')) {
    $('histNodeReplayLabel').textContent = checkpointPeriodZh(frame, board, true);
  }
  if ($('histNodeReplayBoard')) {
    $('histNodeReplayBoard').innerHTML = renderIntervalTable(frame.leaderboard || [], null, histFinish('histNodeReplayBoard'));
  }
}

function liveCheckpointCurrent(fetchId, scene) {
  return fetchId === state.cpFetchSeq && Number(scene) === Number(state.scene);
}

function checkpointSampleTime(frame) {
  return frame && frame.t ? frame.t : (frame && frame.target_t) || null;
}

async function loadCheckpoints(seq, scene) {
  seq = seq == null ? state.loadSeq : seq;
  scene = scene == null ? state.scene : scene;
  const fetchId = ++state.cpFetchSeq;
  try {
    const res = await fetch('/api/checkpoints?scene=' + encodeURIComponent(scene));
    const data = await res.json();
    if (!liveCheckpointCurrent(fetchId, scene)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.checkpoints = data.board || null;
    if (state.checkpoints && state.checkpoints.frames && state.checkpoints.frames.length) {
      const labels = state.checkpoints.frames.map((f) => f.label);
      const latest = state.checkpoints.latest_label
        || (labels.includes('SEALED') ? 'SEALED' : labels[labels.length - 1]);
      if (state.checkpoints.sealed) {
        if (!state.cpLabelPinned || !state.cpLabel || !labels.includes(state.cpLabel)) {
          state.cpLabel = labels.includes('SEALED') ? 'SEALED' : latest;
        }
      } else if (!state.cpLabelPinned || !state.cpLabel || !labels.includes(state.cpLabel)) {
        state.cpLabel = latest;
      }
    } else state.cpLabel = null;
    renderCheckpoints('cpTabs', 'cpMeta', 'cpBoard', state.checkpoints, state.cpLabel, (l) => { state.cpLabel = l; });
    renderCumulativeCheckpoints('cumCpTabs', 'cumCpMeta', 'cumCpBoard', state.checkpoints, state.cpLabel);
    renderLiveIntervalBoard();
    applyNodeReplay(false);
    renderLiveOverview();
  } catch (e) {
    if (!liveCheckpointCurrent(fetchId, scene)) return;
    state.checkpoints = null;
    renderLiveOverview();
    $('cpTabs').innerHTML = '';
    $('cpMeta').textContent = '';
    $('cpBoard').innerHTML = '<p class="empty">尚無檢查點資料</p>';
    renderRankCurvePicks(false, null);
    drawRankCurve('rankCurveCanvas', 'rankCurveLegend', null, null, []);
  }
}

function staleSampleZh(frame) {
  if (!frame || !(frame.flags || []).includes('stale_sample') || frame.lag_sec == null) return '';
  return '快照落後 ' + Math.round(Number(frame.lag_sec)) + ' 秒';
}

function returnsTableHtml(data) {
  const metric = data.hit_metric || {};
  const unit = metric.unit_zh || '場';
  const diff = (v) => v == null ? '—' : ((v > 0 ? '+' : '') + (v * 100).toFixed(1) + ' 點');
  const line = (row, base) => '<tr' + (base ? ' class="returns-baseline"' : '') + '><td>'
    + (row.board_zh || row.board) + '</td>'
    + '<td class="mono">' + fmtRate(row.hit_rate) + '</td>'
    + '<td class="mono">' + (row.hit_sample ? row.hit_count + '/' + row.hit_sample + ' ' + unit : '—') + '</td>'
    + '<td class="mono">' + (base ? '—' : fmtRate(row.baseline_hit_rate)) + '</td>'
    + '<td class="mono">' + (base ? '—' : diff(row.vs_baseline)) + '</td>'
    + '<td class="mono">' + fmtMoney(row.net) + '</td>'
    + '<td class="mono">' + fmtRate(row.return_rate) + '</td>'
    + '<td class="mono">' + (row.n_races ?? '—') + '</td>'
    + '<td class="mono">' + fmtMoney(row.cost) + '</td>'
    + '<td class="mono">' + fmtMoney(row.payout) + '</td>'
    + '<td class="mono">' + (row.hits ?? '—') + '</td>'
    + '<td class="mono">' + (row.refunds || 0) + '</td>'
    + '<td class="mono">' + (row.n_valid ?? '—') + '</td></tr>';
  let html = '<table><thead><tr><th>榜</th><th>' + (metric.label_zh || '命中率') + '</th>'
    + '<th>樣本</th><th>同場對照</th><th>較對照</th>'
    + '<th>累計回報</th><th>累計回報率</th><th>場次</th><th>成本</th><th>派彩</th>'
    + '<th>中獎注數</th><th>退回注數</th><th>有效場次</th></tr></thead><tbody>';
  (data.rows || []).forEach((row) => { html += line(row, false); });
  if (data.baseline) html += line(data.baseline, true);
  return html + '</tbody></table>';
}

function placeRateTableHtml(data) {
  const pack = data.place_rates || {};
  const metrics = pack.metrics || [];
  const rows = pack.rows || [];
  if (!metrics.length || !rows.length) return '';
  const cell = (metric) => {
    if (!metric || !metric.hit_sample) return '—';
    return fmtRate(metric.hit_rate) + ' · ' + metric.hit_count + '/' + metric.hit_sample;
  };
  const line = (row, base) => {
    let html = '<tr' + (base ? ' class="returns-baseline"' : '') + '><td>'
      + (row.board_zh || row.board) + '</td>';
    metrics.forEach((metric) => {
      html += '<td class="mono">' + cell((row.metrics || {})[metric.id]) + '</td>';
    });
    return html + '</tr>';
  };
  let html = '<table><thead><tr><th>榜</th>';
  metrics.forEach((metric) => { html += '<th>' + (metric.label_zh || metric.id) + '</th>'; });
  html += '</tr></thead><tbody>';
  rows.forEach((row) => { html += line(row, false); });
  if (pack.baseline) html += line(pack.baseline, true);
  return html + '</tbody></table>';
}

function incompleteHtml(data) {
  const rows = data.incomplete || [];
  if (!rows.length) return '';
  const list = rows.map((r) => '日 ' + raceDayLabel(r.date_id) + ' 第 ' + r.scene_num + ' 場（'
    + r.mismatched + '/' + r.checked + ' 匹賠率不符）').join('、');
  return '<p class="hint incomplete-note">' + (data.exclude_incomplete ? '已排除資料不完整：' : '資料不完整：')
    + list + '。封盤獨贏賠率與官方最終賠率不符。</p>';
}

function legacyScoringHtml(data) {
  return incompleteHtml(data) + legacyOnlyHtml(data);
}

function legacyOnlyHtml(data) {
  const rows = data.legacy_scoring || [];
  if (!rows.length) return '';
  if (data.current_only) {
    return '<p class="hint">已隱藏舊版計分 ' + rows.length + ' 場。</p>';
  }
  return '<p class="hint">舊版計分：'
    + rows.map((r) => '日 ' + raceDayLabel(r.date_id) + ' 第 ' + r.scene_num + ' 場').join('、')
    + '。</p>';
}

function renderCheckpoints(tabsId, metaId, boardId, board, selectedLabel, onLabel) {
  const tabs = $(tabsId);
  const meta = $(metaId);
  const box = $(boardId);
  const history = String(tabsId || '').indexOf('hist') === 0;
  if (!board || !board.frames || !board.frames.length) {
    tabs.innerHTML = '';
    meta.textContent = '';
    box.innerHTML = '<p class="empty">' + (state.histCheckpointEmpty || '需要 ≥2 幀快照才可建立檢查點') + '</p>';
    return;
  }
  tabs.innerHTML = board.frames.map((f) => {
    const active = f.label === selectedLabel ? ' active' : '';
    return '<button type="button" class="' + active.trim() + '" data-label="'
      + f.label + '">' + checkpointButtonHtml(f, board, history) + '</button>';
  }).join('');
  const frame = board.frames.find((f) => f.label === selectedLabel) || board.frames[board.frames.length - 1];
  const off = frame.offset_sec != null
    ? ('偏移 ' + (frame.offset_sec >= 0 ? '+' : '') + Number(frame.offset_sec).toFixed(0) + 's')
    : '';
  meta.textContent = [
    checkpointTimingZh(board),
    checkpointPeriodZh(frame, board, history),
    '實際時間 ' + shortTime(checkpointSampleTime(frame)),
    off,
    staleSampleZh(frame),
    board.scoring_version && board.scoring_version !== 5 ? '舊版計分' : '',
    '金額單位：萬',
    '區間ΔP ' + moneyWan(frame.delta_pool),
    '累計ΔP參考 ' + moneyWan(frame.cum_delta_pool),
  ].filter(Boolean).join(' · ');
  box.innerHTML = renderIntervalTable(frame.leaderboard || [], null, histFinish(boardId));
}

function renderCumulativeCheckpoints(tabsId, metaId, boardId, board, selectedLabel) {
  const tabs = $(tabsId);
  const meta = $(metaId);
  const box = $(boardId);
  const history = String(tabsId || '').indexOf('hist') === 0;
  if (!tabs || !meta || !box) return;
  if (!board || !board.frames || !board.frames.length) {
    tabs.innerHTML = '';
    meta.textContent = '';
    box.innerHTML = '<p class="empty">尚無累計參考</p>';
    return;
  }
  tabs.innerHTML = board.frames.map((f) => {
    const active = f.label === selectedLabel ? ' active' : '';
    return '<button type="button" class="' + active.trim() + '" data-label="'
      + f.label + '">' + checkpointButtonHtml(f, board, history) + '</button>';
  }).join('');
  const frame = board.frames.find((f) => f.label === selectedLabel) || board.frames[board.frames.length - 1];
  meta.textContent = '累計參考 · 金額單位：萬 · ' + checkpointTimingZh(board) + ' · '
    + checkpointButtonLabel(frame.label, board, history)
    + (checkpointClockZh(frame) ? (' · ' + checkpointClockZh(frame)) : '')
    + ' · 累計ΔP ' + moneyWan(frame.cum_delta_pool);
  const rows = frame.cumulative_leaderboard || [];
  if (!rows.length) {
    box.innerHTML = '<p class="empty">尚無累計參考</p>';
    return;
  }
  const fin = histFinish(boardId);
  const comboCol = rows.some((e) => e.delta_combo != null || e.cum_combo != null);
  let html = '<table><thead><tr><th>#</th><th>馬</th>' + finishHead(fin) + '<th>累計合計</th><th>ΔWIN</th><th>ΔPLA</th>'
    + (comboCol ? '<th>連贏+位置Q</th>' : '') + '</tr></thead><tbody>';
  rows.forEach((e) => {
    html += '<tr><td>' + e.rank + '</td><td>' + e.horse + '</td>' + finishCell(fin, e.horse) + '<td>'
      + moneyWan(e.delta_investment_est) + '</td><td>' + moneyWan(e.delta_win)
      + '</td><td>' + moneyWan(e.delta_pla) + '</td>'
      + (comboCol ? '<td>' + moneyWan(e.cum_combo != null ? e.cum_combo : e.delta_combo) + '</td>' : '')
      + '</tr>';
  });
  html += '</tbody></table>';
  box.innerHTML = html;
}

async function load(live, opts) {
  opts = opts || {};
  const scene = state.scene;
  const windowSec = state.windowSec;
  const seq = ++state.loadSeq;
  syncSceneNavActive('sceneNav', scene);
  state.busy = true;
  if ($('reload')) $('reload').disabled = true;
  try {
    let data;
    if (live === true) {
      const url = '/api/refresh?scene=' + encodeURIComponent(scene)
        + '&window=' + encodeURIComponent(windowSec);
      const res = await fetch(url, { method: 'POST' });
      data = await res.json();
      if (!res.ok) {
        const fallback = await fetch(
          '/api/leaderboard?scene=' + encodeURIComponent(scene)
          + '&window=' + encodeURIComponent(windowSec)
        );
        const fb = await fallback.json();
        if (fallback.ok && (fb.race_state === 'sealed' || fb.race_state === 'finished'
            || fb.lifecycle === 'SEALED' || fb.lifecycle === 'CLOSED')) {
          data = fb;
        } else {
          throw new Error(data.error || res.statusText);
        }
      }
    } else {
      const res = await fetch(
        '/api/leaderboard?scene=' + encodeURIComponent(scene)
        + '&window=' + encodeURIComponent(windowSec)
      );
      data = await res.json();
      if (!res.ok) throw new Error(data.error || res.statusText);
    }
    if (!liveLoadCurrent(seq, scene)) return;
    render(data);
    if (!opts.light) {
      await loadMoneyList(seq, scene);
      await loadRankPoints(seq, scene);
      await loadIndexBoards(seq, scene);
      await loadAnomalies(seq, scene);
      await loadCurve(seq, scene);
      await loadCheckpoints(seq, scene);
      await loadConsensus(seq, scene);
      renderLiveOverview();
      state.secondaryAt = Date.now();
    } else {
      // Keep checkpoint nodes on the latest live sample while the race is open.
      loadCheckpoints(seq, scene);
      loadMoneyList(seq, scene);
      loadRankPoints(seq, scene);
      loadIndexBoards(seq, scene);
      if (Date.now() - (state.secondaryAt || 0) > 8000) {
        state.secondaryAt = Date.now();
        loadAnomalies(seq, scene);
        loadCurve(seq, scene);
      }
      await loadConsensus(seq, scene);
    }
    if (!liveLoadCurrent(seq, scene)) return;
    if (data.race_state === 'sealed' || data.race_state === 'finished'
        || data.lifecycle === 'SEALED' || data.lifecycle === 'CLOSED') {
      await loadCheckpoints(seq, scene);
      await loadConsensus(seq, scene);
      if (data.lifecycle !== 'CLOSED' && data.race_state !== 'finished') {
        watchSealedScene(scene, data);
      }
      if (state.curve && state.curve.points && state.curve.points.length) {
        $('replayScrub').disabled = !$('replayMode').checked;
      }
      await maybeJumpScene({ afterLoad: true });
    } else {
      state.lastJumpedFrom = null;
    }
  } catch (e) {
    if (!liveLoadCurrent(seq, scene)) return;
    if (state.lifecycle === 'SEALED' || state.lifecycle === 'CLOSED') {
      showBanner('已開賽／已封盤（已暫停自動刷新）', 'sealed');
      $('board').innerHTML = '<p class="empty">本場已封盤，彩池靜止。可點上方場次切換。</p>';
    } else if (state.meetingActive === false) {
      showBanner('休市／非賽馬日 — Live 已暫停。可到「歷史」查看保留賽馬日。', 'offday');
      $('board').innerHTML = '<p class="empty">休市中，無即時榜面。</p>';
    } else {
      showBanner(null);
      $('board').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
      $('meta').innerHTML = '';
      $('flags').innerHTML = '';
    }
  } finally {
    if (seq === state.loadSeq) {
      commitLiveOverviewRanks();
      state.busy = false;
      if ($('reload')) $('reload').disabled = false;
    }
  }
}

function oddsMove(t1, t2) {
  const a = Number(t1), b = Number(t2);
  if (!(a > 0) || !(b > 0)) return { zh: '—', cls: 'move-flat' };
  if (b < a) return { zh: '落飛', cls: 'move-short' };
  if (b > a) return { zh: '回飛', cls: 'move-long' };
  return { zh: '持平', cls: 'move-flat' };
}

function overviewTopRows(rows, opts) {
  const positiveOnly = !!(opts && opts.positiveOnly);
  const valueOf = (opts && opts.valueOf) || ((row) => row.rank);
  return (rows || [])
    .filter((row) => row && row.horse != null)
    .filter((row) => Number(row.rank) >= 1 && Number(row.rank) <= 6)
    .filter((row) => !positiveOnly || Number(valueOf(row)) > 0)
    .slice()
    .sort((a, b) => {
      const ar = a.rank == null ? 99 : Number(a.rank);
      const br = b.rank == null ? 99 : Number(b.rank);
      return ar - br || Number(a.horse) - Number(b.horse);
    })
    .slice(0, 6);
}

function overviewChange(boardId, horse, rank) {
  const prev = ((state.liveOverviewPrev || {})[boardId] || {})[String(horse)];
  if (prev == null || rank == null) return '';
  const delta = Number(prev) - Number(rank);
  if (!delta) return '';
  return '<span class="chg ' + (delta > 0 ? 'chg-up' : 'chg-down') + '">'
    + (delta > 0 ? '+' : '') + delta + '</span>';
}

function rememberOverviewRanks(boardId, rows) {
  const next = {};
  (rows || []).forEach((row) => {
    if (row && row.horse != null && row.rank != null) next[String(row.horse)] = Number(row.rank);
  });
  state.liveOverviewNext = state.liveOverviewNext || {};
  state.liveOverviewNext[boardId] = next;
}

function commitLiveOverviewRanks() {
  if (state.liveOverviewNext) state.liveOverviewPrev = state.liveOverviewNext;
  state.liveOverviewNext = {};
}

function currentWinOdds(horse) {
  const key = String(horse);
  const rows = [];
  if (state.liveBoard && Array.isArray(state.liveBoard.leaderboard)) rows.push(...state.liveBoard.leaderboard);
  if (state.liveRankPoints && Array.isArray(state.liveRankPoints.leaderboard)) rows.push(...state.liveRankPoints.leaderboard);
  const boards = state.liveIndexBoards || {};
  if (boards.shorten && Array.isArray(boards.shorten.leaderboard)) rows.push(...boards.shorten.leaderboard);
  if (boards.gap_widen && Array.isArray(boards.gap_widen.leaderboard)) rows.push(...boards.gap_widen.leaderboard);
  if (state.liveConsensus && Array.isArray(state.liveConsensus.horses)) rows.push(...state.liveConsensus.horses);
  if (state.liveAnomalies && Array.isArray(state.liveAnomalies.count_board)) rows.push(...state.liveAnomalies.count_board);
  for (const row of rows) {
    if (!row || String(row.horse) !== key) continue;
    const odds = row.odds_win != null ? row.odds_win : row.odds_t2;
    const n = Number(odds);
    if (Number.isFinite(n) && n > 1 && n < 999) return n;
  }
  return null;
}

function winHeatBand(odds) {
  const n = Number(odds);
  if (!Number.isFinite(n) || n <= 1 || n >= 999) return '';
  if (n <= 5) return 'heat-hot';
  if (n <= 12) return 'heat-mid';
  return 'heat-cold';
}

function liveCumulativeRows() {
  const board = state.checkpoints;
  if (!board || !board.frames || !board.frames.length) return [];
  const label = state.cpLabel || board.latest_label || board.frames[board.frames.length - 1].label;
  const frame = board.frames.find((f) => f.label === label) || board.frames[board.frames.length - 1];
  return (frame && frame.cumulative_leaderboard) || [];
}

function jumpToMoneyHorse(horse) {
  setSectionTab('live', 'money');
  const row = document.querySelector('#moneyListBoard tr[data-horse="' + horse + '"]');
  if (!row) return;
  document.querySelectorAll('#moneyListBoard tr.ml-focus').forEach((el) => el.classList.remove('ml-focus'));
  row.classList.add('ml-focus');
  if (row.scrollIntoView) row.scrollIntoView({ block: 'center' });
}
function renderLiveMoves() {
  const box = $('liveMoveList');
  if (!box) return;
  const events = ((state.liveAnomalies && state.liveAnomalies.events) || []).slice(0, 12);
  const moves = [];
  events.forEach((ev) => {
    const kind = ev.large_inflow ? '大額' : '突發';
    const odds = (ev.odds_win_t1 != null && ev.odds_win_t2 != null)
      ? (fmtOdds(ev.odds_win_t1) + '→' + fmtOdds(ev.odds_win_t2) + ' ' + oddsMove(ev.odds_win_t1, ev.odds_win_t2).zh)
      : '';
    moves.push({
      horse: ev.horse,
      text: shortTime(ev.t) + ' · ' + ev.horse + '號 · 全彩池 · ' + moneyWan(ev.amount)
        + ' · ' + kind + (odds ? ' · 獨贏 ' + odds : ''),
    });
  });
  ((state.liveBoard && state.liveBoard.leaderboard) || []).forEach((row) => {
    const move = oddsMove(row.odds_t1, row.odds_t2);
    if (move.zh !== '落飛' && move.zh !== '回飛') return;
    if (events.some((ev) => String(ev.horse) === String(row.horse))) return;
    const when = (state.liveBoard.window && state.liveBoard.window.t2) || '';
    moves.push({
      horse: row.horse,
      text: shortTime(when) + ' · ' + row.horse + '號 · 獨贏 · ' + moneyWan(row.delta_win)
        + ' · ' + move.zh + ' ' + fmtOdds(row.odds_t1) + '→' + fmtOdds(row.odds_t2),
    });
  });
  if (!moves.length) {
    box.innerHTML = '<p class="empty">這一段沒有突發、大額或獨贏落飛／回飛</p>';
    return;
  }
  box.innerHTML = moves.slice(0, 16).map((item) =>
    '<button type="button" data-horse="' + item.horse + '">' + item.text + '</button>'
  ).join('');
  box.onclick = (ev) => {
    const btn = ev.target.closest('button[data-horse]');
    if (btn) jumpToMoneyHorse(btn.getAttribute('data-horse'));
  };
}
async function openLatestHistoryDay() {
  try {
    const data = await (await fetch('/api/history')).json();
    const days = data.days || [];
    if (days.length) {
      state.histDateId = days[0].date_id;
      state.histScene = null;
    }
  } catch (e) {}
  setPage('history');
  setSectionTab('history', 'money');
}
function renderLiveOverview() {
  const box = $('liveOverview');
  if (!box) return;
  renderLiveMoves();
  if ($('offdayHistoryLink')) $('offdayHistoryLink').hidden = state.meetingActive !== false;
  const shorten = state.liveIndexBoards && state.liveIndexBoards.shorten;
  const gap = state.liveIndexBoards && state.liveIndexBoards.gap_widen;
  const boards = [
    {
      id: 'consensus', tab: 'consensus', title: '綜合指數',
      rows: overviewTopRows((state.liveConsensus && state.liveConsensus.horses) || []),
      num: (row) => row.score == null ? '—' : String(row.score),
    },
    {
      id: 'interval', tab: 'interval', title: '區間資金指數',
      rows: overviewTopRows((state.liveBoard && state.liveBoard.leaderboard) || []),
      num: (row) => moneyWan(row.delta_investment_est),
    },
    {
      id: 'rank', tab: 'rank', title: '累計名次指數',
      rows: overviewTopRows((state.liveRankPoints && state.liveRankPoints.leaderboard) || []),
      num: (row) => row.points == null ? '—' : String(row.points),
    },
    {
      id: 'shorten', tab: 'shorten', title: '落飛指數',
      rows: overviewTopRows((shorten && shorten.leaderboard) || [], { positiveOnly: true, valueOf: (row) => row.score }),
      num: (row) => fmtScore(row.score),
    },
    {
      id: 'gap', tab: 'gap', title: '位置追趕指數',
      rows: overviewTopRows((gap && gap.leaderboard) || [], { positiveOnly: true, valueOf: (row) => row.score }),
      num: (row) => fmtScore(row.score),
    },
    {
      id: 'cum', tab: 'cum', title: '累計資金參考',
      rows: overviewTopRows(liveCumulativeRows()),
      num: (row) => moneyWan(row.delta_investment_est),
    },
    {
      id: 'burst', tab: 'burst', title: '突發流入指數',
      rows: overviewTopRows(((state.liveAnomalies && state.liveAnomalies.count_board) || [])
        .filter((row) => Number(row.event_count) > 0)),
      num: (row) => (row.event_count == null ? '—' : String(row.event_count)),
    },
    {
      id: 'anomaly', tab: 'anomaly', title: '即時流入異常',
      rows: overviewTopRows(((state.liveAnomalies && state.liveAnomalies.live_board) || [])
        .map((row, i) => Object.assign({ rank: i + 1 }, row))),
      num: (row) => moneyWan(row.amount),
    },
  ];
  const ready = state.liveBoard || state.liveConsensus || state.liveRankPoints;
  if (!ready) {
    box.innerHTML = '<p class="empty">載入中…</p>';
    return;
  }
  if ($('liveOverviewMeta')) {
    const life = state.lifecycle ? lifeZh(state.lifecycle) : '';
    $('liveOverviewMeta').textContent = (state.scene != null ? ('場次 ' + state.scene) : '')
      + (life ? (' · ' + life) : '')
      + ' · 只列目前靠前馬號和數字 · 金額以萬 · 落飛和位置追趕以點，1 點＝1%';
  }
  let html = '<div class="live-overview-rows">';
  boards.forEach((board) => {
    html += '<div class="live-overview-row">'
      + '<button type="button" class="live-overview-label" data-open-tab="' + board.tab + '">'
      + board.title + '</button>';
    if (!board.rows.length) {
      html += '<p class="empty">尚無靠前馬號</p>';
    } else {
      html += '<div class="live-overview-picks">';
      board.rows.forEach((row) => {
        const heat = winHeatBand(currentWinOdds(row.horse));
        html += '<span class="live-overview-pick"><span class="horse' + (heat ? (' ' + heat) : '') + '">' + row.horse + '</span>'
          + '<span class="num">' + board.num(row) + '</span>'
          + overviewChange(board.id, row.horse, row.rank)
          + '</span>';
      });
      html += '</div>';
    }
    html += '<button type="button" class="live-overview-copy" data-copy-live-board="'
      + board.id + '" data-label="複製" title="複製此策略的 API 地址">複製</button>';
    html += '</div>';
    rememberOverviewRanks(board.id, board.rows);
  });
  html += '</div>';
  box.innerHTML = html;
}

function render(data) {
  state.liveBoard = data;
  const rows = Array.isArray(data.leaderboard) ? data.leaderboard : [];
  if (data.scene_num != null) state.loadedScene = Number(data.scene_num);
  else state.loadedScene = Number(state.scene);
  state.lifecycle = data.lifecycle || null;
  state.suggestedSec = data.suggested_refresh_sec != null
    ? data.suggested_refresh_sec : state.suggestedSec;
  state.meetingActive = data.meeting_active !== false;
  state.allowLive = data.allow_live_refresh !== false && state.meetingActive;
  if (data.poller_running != null) state.pollerRunning = !!data.poller_running;
  paintLiveTune();
  paintLiveRaceCard();

  if (state.meetingActive === false) {
    showBanner(data.message || '休市／非賽馬日 — 自動刷新已暫停。可到「歷史」查看過去賽馬日。', 'offday');
  } else if (data.race_state === 'sealed' || data.lifecycle === 'SEALED') {
    showBanner(data.message || '已開賽／已封盤（彩池已靜止）', 'sealed');
  } else if (data.race_state === 'finished' || data.lifecycle === 'CLOSED') {
    showBanner(data.message || '已完賽', 'sealed');
  } else if (data.message && (data.skipped_live || data.fetch_note)) {
    showBanner(data.message, 'info');
  } else if (!(state.lastJumpedFrom && $('banner').classList.contains('show'))) {
    showBanner(null);
  }

  const lifeLabel = lifeZh(data.lifecycle);
  $('meta').innerHTML =
    '<span>狀態 <strong>' + lifeLabel + '</strong></span>' +
    '<span>金額單位：萬</span>' +
    '<span>Δ合計 <strong class="mono">' + moneyWan(data.delta_pool) + '</strong></span>' +
    (data.delta_pool_win != null ? '<span>ΔWIN <strong class="mono">' + moneyWan(data.delta_pool_win) + '</strong></span>' : '') +
    (data.delta_pool_pla != null ? '<span>ΔPLA <strong class="mono">' + moneyWan(data.delta_pool_pla) + '</strong></span>' : '');
  // Consumer board: hide flags that are pure tech noise; keep meaningful ones
  const noisy = new Set(['need_more_snapshots']);
  const flags = (data.flags || []).filter((f) => !noisy.has(f));
  $('flags').innerHTML = flags.length
    ? flags.map((f) => '<span>' + f + '</span>').join('')
    : '';
  $('disclaimer').textContent = DISCLAIMER_ZH;
  loadIndexPlaces();
  paintLiveInterval();
  renderLiveOverview();
}
function paintIntervalBoard(data, replay) {
  const rows = Array.isArray(data.leaderboard) ? data.leaderboard : [];
  const boardBox = $('board');
  const metaBox = $('liveIntervalMeta');
  const win = data.window || {};
  if (metaBox) {
    if (win.t1 && win.t2) {
      metaBox.textContent = '滾動窗 ' + shortTime(win.t1) + ' → ' + shortTime(win.t2)
        + ' · 金額單位：萬 · 區間ΔP ' + moneyWan(data.delta_pool);
    } else {
      metaBox.textContent = '';
    }
  }
  if (!rows.length) {
    if (boardBox) {
      if (replay) {
        boardBox.innerHTML = '<p class="empty">該時刻尚無區間排名</p>';
      } else if (state.meetingActive === false) {
        boardBox.innerHTML = '<p class="empty">休市中。切換至「歷史」可查看保留賽馬日曲線與數字。</p>';
      } else if (data.race_state === 'sealed' || data.lifecycle === 'SEALED') {
        boardBox.innerHTML = '<p class="empty">封盤前最後一個間隔尚無可用排名。</p>';
      } else {
        boardBox.innerHTML = '<p class="empty">尚無區間排名（需要 ≥2 幀快照）</p>';
      }
    }
    return;
  }
  const comboCol = rows.some((e) => e.delta_combo != null);
  let html = '<table><thead><tr>'
    + '<th>#</th><th>馬</th><th>區間合計</th><th>ΔWIN</th><th>ΔPLA</th>'
    + (comboCol ? '<th>Δ連贏+位置Q</th>' : '')
    + '<th>$/s</th><th>佔 ΔP</th><th>賠率</th><th>賠率動向</th>'
    + '</tr></thead><tbody>';
  rows.forEach((e) => {
    const odds = (e.odds_t1 != null && e.odds_t2 != null)
      ? (e.odds_t1 + '→' + e.odds_t2) : '—';
    const move = oddsMove(e.odds_t1, e.odds_t2);
    const rate = (e.rate_per_sec != null) ? fmt(e.rate_per_sec) : '—';
    const mark = e.shortened ? ' <span class="short">落飛</span>' : '';
    html += '<tr>'
      + '<td>' + e.rank + '</td>'
      + '<td>' + e.horse + mark + '</td>'
      + '<td class="mono">' + moneyWan(e.delta_investment_est) + '</td>'
      + '<td class="mono">' + moneyWan(e.delta_win) + '</td>'
      + '<td class="mono">' + moneyWan(e.delta_pla) + '</td>'
      + (comboCol ? '<td class="mono">' + moneyWan(e.delta_combo) + '</td>' : '')
      + '<td class="mono">' + rate + '</td>'
      + '<td>' + pct(e.share_of_delta_pool) + '</td>'
      + '<td>' + odds + '</td>'
      + '<td class="' + move.cls + '">' + move.zh + '</td>'
      + '</tr>';
  });
  html += '</tbody></table>';
  if (boardBox) boardBox.innerHTML = html;
}

function fmtMoney(n) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  return Number(n).toLocaleString('en-HK', { minimumFractionDigits: 1, maximumFractionDigits: 2 });
}
function fmtRate(n) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  return (Number(n) * 100).toFixed(1) + '%';
}

function renderHypotheticalReturns(data) {
  const board = $('histReturnsBoard');
  const meta = $('histReturnsMeta');
  const unsettledBox = $('histReturnsUnsettled');
  if (!board) return;
  if (!data) {
    board.innerHTML = '<p class="empty">尚無模擬投注回報</p>';
    if (meta) meta.innerHTML = '';
    if (unsettledBox) unsettledBox.innerHTML = '';
    return;
  }
  if (data.hint_zh && $('histReturnsHint')) $('histReturnsHint').textContent = data.hint_zh;
  const meetings = data.meetings || [];
  rememberReturnsDates(data);
  const fromEl = $('histReturnsFrom');
  const toEl = $('histReturnsTo');
  const available = data.available_dates || [];
  if (fromEl && !isoDateValue(fromEl.value) && available.length) setDateInput('histReturnsFrom', available[0]);
  if (toEl && !isoDateValue(toEl.value) && available.length) setDateInput('histReturnsTo', available[available.length - 1]);
  if (fromEl) state.histReturnsFrom = isoDateValue(fromEl.value);
  if (toEl) state.histReturnsTo = isoDateValue(toEl.value);
  paintIsoDate('histReturnsFrom', 'histReturnsFromIso');
  paintIsoDate('histReturnsTo', 'histReturnsToIso');
  const period = (isoDateValue(data.date_from) || state.histReturnsFrom || '—')
    + ' 至 ' + (isoDateValue(data.date_to) || state.histReturnsTo || '—');
  const bits = [
    '<span>期間 <strong>' + period + '</strong></span>',
    '<span>彩池 <strong>' + (data.pool_zh || data.pool || '—') + '</strong></span>',
    '<span>每注 <strong>$' + (data.unit_stake || 10) + '</strong></span>',
    '<span>未結算場次 <strong>' + (data.n_unsettled || 0) + '</strong></span>',
  ];
  meetings.forEach((m) => {
    bits.push(
      '<span>日 ' + raceDayLabel(m.date_id)
      + (m.venue_zh ? ' · ' + m.venue_zh : '')
      + ' · 已結算 ' + (m.settled_races || 0)
      + ' · 未結算 ' + (m.unsettled_races || 0)
      + (m.legacy_races ? ' · 舊版計分 ' + m.legacy_races : '')
      + '</span>'
    );
  });
  if (meta) meta.innerHTML = bits.join('');
  const rows = data.rows || [];
  if (!rows.length) {
    board.innerHTML = '<p class="empty">尚無模擬投注回報</p>';
  } else {
    board.innerHTML = '<div class="returns-scroll">' + returnsTableHtml(data) + '</div>';
  }
  const unsettled = data.unsettled || [];
  if (!unsettledBox) return;
  if (!unsettled.length) {
    unsettledBox.innerHTML = legacyScoringHtml(data);
    return;
  }
  unsettledBox.innerHTML = legacyScoringHtml(data) + '<p class="hint">未結算：'
    + unsettled.map((u) => '日 ' + raceDayLabel(u.date_id) + ' 第 ' + u.scene_num + ' 場').join('、')
    + '。取不到賽果或派彩的場次不編造。</p>';
}

async function loadHypotheticalReturns() {
  const poolEl = $('histReturnsPool');
  const fromEl = $('histReturnsFrom');
  const toEl = $('histReturnsTo');
  if (poolEl) state.histReturnsPool = poolEl.value || 'WIN';
  if (fromEl) state.histReturnsFrom = isoDateValue(fromEl.value);
  if (toEl) state.histReturnsTo = isoDateValue(toEl.value);
  const seq = ++state.histReturnsSeq;
  const cpEl = $('histReturnsCheckpoint');
  if (cpEl) state.histReturnsCheckpoint = cpEl.value || '';
  let url = '/api/hypothetical-returns?pool=' + encodeURIComponent(state.histReturnsPool);
  if (state.histReturnsFrom) url += '&from=' + encodeURIComponent(state.histReturnsFrom);
  if (state.histReturnsTo) url += '&to=' + encodeURIComponent(state.histReturnsTo);
  if (state.histReturnsCheckpoint) {
    url += '&checkpoint=' + encodeURIComponent(state.histReturnsCheckpoint);
  }
  if ($('histReturnsCurrentOnly') && $('histReturnsCurrentOnly').checked) url += '&current_only=1';
  if ($('histReturnsExcludeIncomplete') && $('histReturnsExcludeIncomplete').checked) url += '&exclude_incomplete=1';
  if ($('histReturnsBoard')) {
    $('histReturnsBoard').innerHTML = '<p class="empty">載入模擬投注回報…</p>';
  }
  try {
    const res = await fetch(url);
    const data = await res.json();
    if (seq !== state.histReturnsSeq) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    renderHypotheticalReturns(data);
  } catch (e) {
    if (seq !== state.histReturnsSeq) return;
    if ($('histReturnsBoard')) {
      $('histReturnsBoard').innerHTML = '<p class="empty">模擬投注回報載入失敗：'
        + (e.message || e) + '</p>';
    }
  }
}

async function loadHistory() {
  if (!state.histDaysLoaded) $('histHint').textContent = '載入保留賽馬日…';
  try {
    const data = await (await fetch('/api/history')).json();
    const workingDays = data.days || [];
    const archivedDays = data.archived_days || [];
    const days = workingDays.concat(archivedDays);
    state.histDays = days;
    rememberRaceDays(days);
    state.histDaysLoaded = true;
    $('histHint').textContent = '保留約 ' + (data.keep_race_days || 15)
      + ' 個賽馬日 · 現有 ' + (data.date_ids || []).length
      + ' 日'
      + (archivedDays.length ? ' · 已壓縮 ' + archivedDays.length + ' 日可看陰陽燭和節點' : '')
      + ' · 更早的模擬投注可在模擬投注回報查看';
    if (!days.length) {
      $('dayNav').innerHTML = '';
      $('histSceneNav').innerHTML = '';
      $('histMeta').innerHTML = '';
      $('histCpBoard').innerHTML = '<p class="empty">尚無歷史資料</p>';
      drawCurve('histCurveCanvas', 'histCurveLegend', null, null);
      await loadHypotheticalReturns();
      return;
    }
    const selectableIds = days.map((d) => d.date_id);
    if (state.histDateId == null || !selectableIds.includes(state.histDateId)) {
      state.histDateId = days[0].date_id;
    }
    $('dayNav').innerHTML = days.map((d) => {
      const active = d.date_id === state.histDateId ? ' active' : '';
      return '<button type="button" class="' + active.trim() + '" data-day="'
        + d.date_id + '">日 ' + raceDayLabel(d.date_id) + ' · ' + d.scene_count + ' 場'
        + (d.archived ? ' · 已壓縮' : '') + '</button>';
    }).join('');
    revealActiveDay($('dayNav'));
    $('dayNav').onclick = (ev) => {
      const btn = ev.target.closest('button[data-day]');
      if (!btn) return;
      state.histDateId = Number(btn.getAttribute('data-day'));
      state.histScene = null;
      state.histRankCurveHorses = null;
      state.histTimelineKey = null;
      state.histSceneSeq += 1;
      clearHistSceneView();
      loadHistory();
    };
    const day = days.find((d) => d.date_id === state.histDateId) || days[0];
    const sceneNums = (day.scenes || []).map((s) => s.scene_num);
    if (!sceneNums.length) {
      $('histSceneNav').innerHTML = '';
      $('histMeta').textContent = day.archive_error || '此日無場次資料';
      return;
    }
    if (state.histScene == null || !sceneNums.includes(state.histScene)) {
      state.histScene = sceneNums[0];
    }
    renderSceneNav('histSceneNav', sceneNums, state.histScene, (n) => {
      state.histScene = n;
      state.histFundReplayAt = null;
      state.histRankCurveHorses = null;
      state.histTimelineKey = null;
      state.histSceneSeq += 1;
      clearHistSceneView();
      syncSceneNavActive('histSceneNav', n);
      loadHistScene();
    }, day.scenes.map((s) => ({
      scene_num: s.scene_num,
      lifecycle: s.sealed ? 'SEALED' : s.lifecycle,
      sealed: s.sealed,
    })));
    await loadHistScene();
    await loadHypotheticalReturns();
  } catch (e) {
    $('histHint').textContent = '歷史載入失敗：' + (e.message || e);
  }
}

// History requests of the race being opened, started together and read once.
const HIST_EARLY = ['money-list', 'fund-board', 'curves', 'checkpoints', 'rank-points', 'index-boards', 'anomalies', 'consensus'];
var histEarly = {};
var histCandlesDue = null;
function startHistEarly(dateId, scene) {
  histEarly = {};
  const q = '?scene=' + encodeURIComponent(scene) + '&date_id=' + encodeURIComponent(dateId);
  HIST_EARLY.forEach((name) => {
    const url = '/api/' + name + q;
    const p = fetch(url);
    p.catch(() => {});
    histEarly[url] = p;
  });
}
function histFetch(url) {
  const p = histEarly[url];
  if (!p) return fetch(url);
  delete histEarly[url];
  return p;
}
function loadDueHistCandles() {
  const due = histCandlesDue;
  if (!due || state.sectionTab.history !== 'candles') return;
  histCandlesDue = null;
  if (!histLoadCurrent(due[0], due[1], due[2])) return;
  if ($('histCandleMeta')) $('histCandleMeta').textContent = '載入中…';
  loadHistCandles(due[0], due[1], due[2]);
}
async function loadHistScene() {
  const dateId = state.histDateId;
  const scene = state.histScene;
  if (dateId == null || scene == null) return;
  const seq = ++state.histSceneSeq;
  syncSceneNavActive('histSceneNav', scene);
  clearHistSceneView();
  paintHistMeta();
  startHistEarly(dateId, scene);
  earlyFundFrames(dateId, scene);
  histCandlesDue = [seq, dateId, scene];
  loadDueHistCandles();
  loadIndexLatest(histIndexFrames);
  await loadHistFinish(dateId, scene, seq);
  if (!histLoadCurrent(seq, dateId, scene)) return;
  await loadHistMoneyList(seq, dateId, scene);
  if (!histLoadCurrent(seq, dateId, scene)) return;
  try {
    const cres = await histFetch(
      '/api/curves?scene=' + encodeURIComponent(scene)
      + '&date_id=' + encodeURIComponent(dateId)
    );
    const cdata = await cres.json();
    if (!histLoadCurrent(seq, dateId, scene)) return;
    state.histCurve = cdata.series || null;
    drawCurve('histCurveCanvas', 'histCurveLegend', state.histCurve, null);
    state.histCurveCount = (state.histCurve && state.histCurve.points) ? state.histCurve.points.length : 0;
    paintHistMeta();
  } catch (e) {
    if (!histLoadCurrent(seq, dateId, scene)) return;
    state.histCurve = null;
    state.histCurveCount = null;
    drawCurve('histCurveCanvas', 'histCurveLegend', null, null);
    paintHistMeta();
  }
  try {
    const res = await histFetch(
      '/api/checkpoints?scene=' + encodeURIComponent(scene)
      + '&date_id=' + encodeURIComponent(dateId)
    );
    const data = await res.json();
    if (!histLoadCurrent(seq, dateId, scene)) return;
    state.histCheckpoints = data.board || null;
    state.histCheckpointEmpty = data.message_zh || data.message || '';
    if (state.histCheckpoints && state.histCheckpoints.frames && state.histCheckpoints.frames.length) {
      const labels = state.histCheckpoints.frames.map((f) => f.label);
      if (!state.histCpLabel || !labels.includes(state.histCpLabel)) {
        state.histCpLabel = labels.includes('SEALED') ? 'SEALED' : labels[labels.length - 1];
      }
    } else state.histCpLabel = null;
    renderCheckpoints(
      'histCpTabs', 'histCpMeta', 'histCpBoard',
      state.histCheckpoints, state.histCpLabel,
      (l) => { state.histCpLabel = l; }
    );
    renderCumulativeCheckpoints(
      'histCumCpTabs', 'histCumCpMeta', 'histCumCpBoard',
      state.histCheckpoints, state.histCpLabel
    );
    applyNodeReplay(true);
  } catch (e) {
    if (!histLoadCurrent(seq, dateId, scene)) return;
    state.histCheckpoints = null;
    $('histCpTabs').innerHTML = '';
    $('histCpMeta').textContent = '';
    $('histCpBoard').innerHTML = '<p class="empty">尚無檢查點</p>';
    renderRankCurvePicks(true, null);
    drawRankCurve('histRankCurveCanvas', 'histRankCurveLegend', null, null, []);
    renderHistIntervalRail(null, null);
  }
  try {
    const pres = await histFetch(
      '/api/rank-points?scene=' + encodeURIComponent(scene)
      + '&date_id=' + encodeURIComponent(dateId)
    );
    const pdata = await pres.json();
    if (!histLoadCurrent(seq, dateId, scene)) return;
    if (!pres.ok) throw new Error(pdata.error || pres.statusText);
    histIndexFrames.rank = pdata;
    renderRankPoints('histRankPointsBoard', 'histRankPointsMeta', pdata);
    paintHistRank();
  } catch (e) {
    if (!histLoadCurrent(seq, dateId, scene)) return;
    $('histRankPointsBoard').innerHTML = '<p class="empty">尚無累計分數</p>';
    if ($('histRankPointsMeta')) $('histRankPointsMeta').textContent = '';
  }
  try {
    const ires = await histFetch(
      '/api/index-boards?scene=' + encodeURIComponent(scene)
      + '&date_id=' + encodeURIComponent(dateId)
    );
    const idata = await ires.json();
    if (!histLoadCurrent(seq, dateId, scene)) return;
    if (!ires.ok) throw new Error(idata.error || ires.statusText);
    renderIndexBoards(idata, true);
  } catch (e) {
    if (!histLoadCurrent(seq, dateId, scene)) return;
    renderIndexBoards(null, true);
    if ($('histIndexShortenBoard')) $('histIndexShortenBoard').innerHTML = '<p class="empty">尚無落飛指數</p>';
    if ($('histIndexGapBoard')) $('histIndexGapBoard').innerHTML = '<p class="empty">尚無位置追趕指數</p>';
  }
  try {
    const ares = await histFetch(
      '/api/anomalies?scene=' + encodeURIComponent(scene)
      + '&date_id=' + encodeURIComponent(dateId)
    );
    const adata = await ares.json();
    if (!histLoadCurrent(seq, dateId, scene)) return;
    if (!ares.ok) throw new Error(adata.error || ares.statusText);
    renderCountBoard('histCountBoard', adata.count_board || []);
  } catch (e) {
    if (!histLoadCurrent(seq, dateId, scene)) return;
    $('histCountBoard').innerHTML = '<p class="empty">尚無突發流入指數</p>';
  }
  await loadHistConsensus(dateId, scene, seq);
  if (!histLoadCurrent(seq, dateId, scene)) return;
  if (state.histDaysLoaded && $('histHint') && String($('histHint').textContent || '').indexOf('載入保留賽馬日') === 0) {
    $('histHint').textContent = '保留約 15 個賽馬日 · 現有資料可回看';
  }
}

const fetchMon = { day: '', timer: 0, open: new Set() };
function monEsc(v) {
  return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function monDur(sec) {
  if (sec == null) return '—';
  if (sec < 60) return (Math.round(sec * 10) / 10) + ' 秒';
  const m = Math.floor(sec / 60), s = Math.round(sec % 60);
  return m + ' 分' + (s ? ' ' + s + ' 秒' : '');
}
function monRate(r) {
  if (r == null) return '—';
  return '<span class="' + (r < 0.95 ? 'mon-bad' : 'mon-ok') + '">' + (r * 100).toFixed(1) + '%</span>';
}
function monReasons(map) {
  return Object.entries(map || {}).map(([k, v]) => monEsc(k) + ' ' + v).join('、');
}
function monFinal(f) {
  if (!f) return '<span class="mon-dim">未封盤</span>';
  const tag = (ok, label) => '<span class="' + (ok == null ? 'mon-dim' : ok ? 'mon-ok' : 'mon-bad') + '">'
    + label + (ok == null ? ' —' : ok ? ' ✓' : ' ✗') + '</span>';
  return tag(f.payouts_ok, '派彩') + ' ' + tag(f.win_ok, '獨贏') + ' ' + tag(f.combo_ok, '連贏/Q');
}
async function loadFetchMonitor() {
  clearTimeout(fetchMon.timer);
  const box = $('fetchMonitor');
  if (!box) return;
  try {
    const res = await fetch('/api/fetch-monitor' + (fetchMon.day ? '?date_id=' + encodeURIComponent(fetchMon.day) : ''));
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    const pick = $('fetchMonDay');
    const opts = (data.days || []).map((d) => '<option value="' + d.date_id + '">' + monEsc((d.race_date || '') + ' · ' + d.date_id) + '</option>').join('');
    if (pick.dataset.opts !== opts) { pick.innerHTML = opts; pick.dataset.opts = opts; }
    if (data.date_id != null) pick.value = String(data.date_id);
    pick.onchange = () => { fetchMon.day = pick.value; fetchMon.open.clear(); loadFetchMonitor(); };
    renderFetchMonitor(box, data);
  } catch (e) {
    box.innerHTML = '<p class="err">監察資料載入失敗：' + monEsc(e.message || e) + '</p>';
  }
  if (state.page === 'ops') fetchMon.timer = setTimeout(() => { if (state.page === 'ops') loadFetchMonitor(); }, 15000);
}
function renderFetchMonitor(box, data) {
  const scenes = data.scenes || [];
  if (!scenes.length) { box.innerHTML = '<p class="empty">這個賽日尚無抓取紀錄</p>'; return; }
  const t = data.total || {};
  const gaps = scenes.reduce((a, s) => a + s.gaps.length, 0);
  const gapSec = scenes.reduce((a, s) => a + s.gap_sec, 0);
  const done = scenes.filter((s) => s.final);
  const full = done.filter((s) => s.final.payouts_ok && s.final.win_ok !== false && s.final.combo_ok !== false).length;
  const cards = [
    ['狀態', data.live ? '進行中' : '已結束'],
    ['抓取成功率', monRate(t.success_rate)],
    ['失敗／重試救回', data.has_log ? t.failed + '／' + t.recovered : '—'],
    ['空檔', gaps + ' 段 · ' + monDur(gapSec)],
    ['最終資料收齊', done.length ? full + '／' + done.length + ' 場' : '—'],
  ];
  let html = '<div class="ops-grid">' + cards.map(([k, v]) => '<div class="ops-card"><div class="k">' + k + '</div><div class="v">' + v + '</div></div>').join('') + '</div>';
  if (!data.has_log) html += '<p class="mon-note">這個賽日沒有抓取紀錄，以下空檔和間隔由已存快照推算。</p>';
  else {
    const tm = data.timely || {};
    html += '<p class="mon-note">共 ' + t.fetches + ' 次抓取，中位耗時 ' + (t.median_ms == null ? '—' : t.median_ms + ' 毫秒')
      + '。timely 成功率 ' + monRate(tm.success_rate) + (t.failed ? '。失敗原因：' + monReasons(t.reasons) : '') + '</p>';
  }
  html += '<div class="mon-wrap"><table class="mon-table"><thead><tr><th>場</th><th>最後成功</th><th>成功率</th><th>失敗</th><th>空檔</th><th>臨場間隔</th><th>實際變動</th><th>最終資料</th></tr></thead><tbody>';
  scenes.forEach((s) => {
    const ph = s.phases.find((p) => p.key === 'final' && p.fetch_sec != null) || s.phases.slice().reverse().find((p) => p.fetch_sec != null) || {};
    const live = s.gaps.some((g) => !g.to);
    html += '<tr class="mon-row" data-mon="' + s.scene_num + '" tabindex="0"><td>' + s.scene_num + '</td><td>' + shortTime(s.last_ok) + '</td><td>' + monRate(s.success_rate)
      + '</td><td>' + (data.has_log ? s.failed : '—') + '</td><td class="' + (s.gaps.length ? 'mon-bad' : '') + '">'
      + (s.gaps.length ? s.gaps.length + ' 段 · ' + monDur(s.gap_sec) + (live ? '（持續中）' : '') : '0')
      + '</td><td>' + monDur(ph.fetch_sec) + '</td><td>' + monDur(ph.change_sec) + '</td><td>' + monFinal(s.final) + '</td></tr>';
    html += '<tr class="mon-detail" data-mon-detail="' + s.scene_num + '"' + (fetchMon.open.has(s.scene_num) ? '' : ' hidden') + '><td colspan="8">'
      + '<div>' + s.phases.map((p) => p.label + '：抓取 ' + monDur(p.fetch_sec) + '／變動 ' + monDur(p.change_sec)).join('　') + '</div>'
      + (s.failed ? '<div>失敗：' + monReasons(s.reasons) + '</div>' : '')
      + (s.final && s.final.combo_mismatch.length ? '<div class="mon-bad">' + monEsc(s.final.combo_mismatch.join('；')) + '</div>' : '')
      + '<div>' + (s.gaps.length ? s.gaps.map((g) => shortTime(g.from) + '–' + (g.to ? shortTime(g.to) : '現在') + '（' + monDur(g.sec) + '）').join('、') : '沒有空檔') + '</div></td></tr>';
  });
  box.innerHTML = html + '</tbody></table></div><p class="mon-note">點一列看明細。空檔指超過正常間隔 3 倍且至少 30 秒沒有新資料。間隔為中位數，列表顯示最接近開跑的階段。</p>';
  box.querySelectorAll('.mon-row').forEach((row) => {
    row.onclick = () => {
      const n = Number(row.getAttribute('data-mon'));
      if (fetchMon.open.has(n)) fetchMon.open.delete(n); else fetchMon.open.add(n);
      row.nextElementSibling.hidden = !fetchMon.open.has(n);
    };
    row.onkeydown = (ev) => { if (ev.key === 'Enter') row.onclick(); };
  });
}
async function checkDataDelay() {
  const el = $('dataDelay');
  if (!el || state.page !== 'live' || state.scene == null) return;
  const scene = state.scene;
  let text = '';
  try {
    const res = await fetch('/api/data-delay?scene=' + encodeURIComponent(scene));
    const d = await res.json();
    if (Number(scene) !== Number(state.scene)) return;
    if (res.ok && d.delayed) text = '資料延遲：第 ' + scene + ' 場已 ' + monDur(d.age_sec) + '沒有更新（最後 ' + shortTime(d.last_at) + '），系統會繼續嘗試。';
  } catch (e) {
    if (state.pollerRunning) text = '暫時連不上伺服器，畫面可能不是最新資料。';
  }
  el.textContent = text;
  el.hidden = !text;
}
async function loadOps() {
  syncOverrideControls();
  loadFetchMonitor();
  try {
    const data = await (await fetch('/api/ops')).json();
    const sum = data.summary || {};
    const ret = data.retention || {};
    rememberRaceDate(data.date_id, data.race_date);
    rememberRaceDays(data.gaps);
    const cards = [
      ['賽日', raceDayLabel(data.date_id)],
      ['會議', data.off_day ? '休市' : (data.meeting_active ? '進行中' : '休市')],
      ['Poller', data.poller_running ? 'on' : 'off'],
      ['瀏覽器視窗', '滾動窗'],
      ['瀏覽器刷新', state.refreshMode === 'auto'
        ? ('自動 ' + (state.armedSec != null ? state.armedSec + 's' : '—'))
        : state.refreshMode],
      ['最近輪詢', sum.last_poll_at ? shortTime(sum.last_poll_at) : '—'],
      ['失敗計數', String(sum.polls_fail || 0)],
      ['事件數', String(sum.event_count || 0)],
      ['保留日', (ret.kept_date_ids || []).length + ' / ' + (ret.keep_race_days || '—')],
    ];
    $('opsCards').innerHTML = cards.map(([k, v]) =>
      '<div class="ops-card"><div class="k">' + k + '</div><div class="v">' + v + '</div></div>'
    ).join('');
    const gaps = data.gaps || [];
    if (!gaps.length) {
      $('opsGaps').innerHTML = '<p class="empty">未偵測到臨場大間隔</p>';
    } else {
      let html = '<table><thead><tr><th>日</th><th>場</th><th>間隔</th><th>從</th><th>到</th><th>說明</th></tr></thead><tbody>';
      gaps.forEach((g) => {
        html += '<tr><td>' + raceDayLabel(g.date_id) + '</td><td>' + g.scene_num
          + '</td><td class="mono">' + g.gap_sec + 's</td><td>' + shortTime(g.from)
          + '</td><td>' + shortTime(g.to) + '</td><td>' + (g.message || '') + '</td></tr>';
      });
      html += '</tbody></table>';
      $('opsGaps').innerHTML = html;
    }
    const events = data.events || [];
    if (!events.length) {
      $('opsEvents').innerHTML = '<p class="empty">尚無事件（啟動後的 fetch 失敗／休市切換會出現於此）</p>';
    } else {
      let html = '<table><thead><tr><th>時間</th><th>類型</th><th>場</th><th>訊息</th></tr></thead><tbody>';
      events.forEach((e) => {
        html += '<tr><td>' + shortTime(e.ts) + '</td><td>' + e.kind
          + '</td><td>' + (e.scene_num != null ? e.scene_num : '—')
          + '</td><td>' + (e.message || '') + '</td></tr>';
      });
      html += '</tbody></table>';
      $('opsEvents').innerHTML = html;
    }
  } catch (e) {
    $('opsCards').innerHTML = '';
    $('opsGaps').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
    $('opsEvents').innerHTML = '';
  }
}

const HORSE_CHIP = {
  '1': ['#e10600', '#ffffff'],
  '2': ['#f7f7f7', '#1b1b1b'],
  '3': ['#1f7a3a', '#ffffff'],
  '4': ['#1d4f9c', '#ffffff'],
  '5': ['#f2c230', '#1b1b1b'],
  '6': ['#111111', '#ffffff'],
  '7': ['#f28c28', '#1b1b1b'],
  '8': ['#f4a7c3', '#1b1b1b'],
  '9': ['#6fbf4a', '#10210a'],
  '10': ['#5b3d9a', '#ffffff'],
  '11': ['#8d8d8d', '#ffffff'],
  '12': ['#7a1f2b', '#ffffff'],
  '13': ['#7a4a24', '#ffffff'],
  '14': ['#1f8a8a', '#ffffff'],
};
function horseChipStyle(horse) {
  const pair = HORSE_CHIP[String(horse)] || ['#fff9d9', '#134086'];
  return 'background:' + pair[0] + ';color:' + pair[1];
}

const STATS_BOARDS = [
  { id: 'consensus', title: '綜合指數', score: '綜合分' },
  { id: 'latest_interval', title: '區間資金指數', score: '金額' },
  { id: 'odds_shorten', title: '落飛指數', score: '分數' },
  { id: 'pla_catchup', title: '位置追趕指數', score: '分數' },
  { id: 'rank_points', title: '累計名次指數', score: '分數' },
  { id: 'burst_count', title: '突發流入指數', score: '次數' },
];

function fmtChange(n, digits) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  const x = Number(n);
  const text = digits == null ? String(x) : x.toFixed(digits);
  if (x > 0) return '<span class="chg-up">+' + text + '</span>';
  if (x < 0) return '<span class="chg-down">' + text + '</span>';
  return '0';
}
function fmtStatsScore(n, boardId) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  if (boardId === 'odds_shorten' || boardId === 'pla_catchup') return Number(n).toFixed(4);
  if (boardId === 'latest_interval') return Number(n).toFixed(2);
  return String(n);
}
function fmtStatsChange(cell, boardId) {
  if (!cell || (cell.rank_change == null && cell.score_change == null)) return '—';
  const digits = (boardId === 'odds_shorten' || boardId === 'pla_catchup') ? 4
    : (boardId === 'latest_interval' ? 2 : 0);
  return fmtChange(cell.rank_change) + ' / ' + fmtChange(cell.score_change, digits);
}

function renderStatsTabs() {
  const el = $('statsBoardTabs');
  if (!el) return;
  const tabs = [{ id: 'overview', title: '總覽' }].concat(STATS_BOARDS);
  el.innerHTML = tabs.map((b) => {
    const cls = b.id === state.statsBoard ? 'active' : '';
    return '<button type="button" data-board="' + b.id + '" class="' + cls + '">'
      + b.title + '</button>';
  }).join('');
}

function top6LiveRows(board) {
  const positiveOnly = board && board.id === 'odds_shorten';
  return ((board && board.rows) || [])
    .filter((row) => row.live_rank != null && Number(row.live_rank) >= 1 && Number(row.live_rank) <= 6)
    .filter((row) => !positiveOnly || Number(row.live_score) > 0)
    .sort((a, b) => Number(a.live_rank) - Number(b.live_rank))
    .slice(0, 6);
}

function statsPicksApiUrl(board) {
  const scene = state.statsScene == null ? 1 : state.statsScene;
  return location.origin + '/api/v1/picks?board=' + encodeURIComponent(board)
    + '&scene=' + encodeURIComponent(scene);
}

function livePicksApiUrl(board) {
  const scene = state.scene == null ? 1 : state.scene;
  return location.origin + '/api/v1/live-picks?board=' + encodeURIComponent(board)
    + '&scene=' + encodeURIComponent(scene);
}

function copyTextFallback(text) {
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.left = '-9999px';
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  document.body.removeChild(area);
  return ok;
}

async function copyLivePicksApi(btn) {
  const board = btn.getAttribute('data-copy-live-board');
  if (!board) return;
  await copyPicksApiUrl(btn, livePicksApiUrl(board));
}

async function copyStatsPicksApi(btn) {
  const board = btn.getAttribute('data-copy-board');
  if (!board) return;
  await copyPicksApiUrl(btn, statsPicksApiUrl(board));
}

async function copyPicksApiUrl(btn, url) {
  let ok = false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(url);
      ok = true;
    }
  } catch (e) {
    ok = false;
  }
  if (!ok) ok = copyTextFallback(url);
  const old = btn.getAttribute('data-label') || '複製';
  btn.textContent = ok ? '已複製' : '複製失敗';
  btn.classList.toggle('copied', ok);
  setTimeout(() => {
    btn.textContent = old;
    btn.classList.remove('copied');
  }, 1200);
}

function renderStatsOverview() {
  const box = $('statsOverview');
  const data = state.statsPayload;
  if (!box) return;
  if (!data || !data.boards) {
    box.innerHTML = '<p class="empty">尚無統計</p>';
    return;
  }
  if ($('statsOverviewMeta')) {
    const lock = data.locked ? '已封盤，節點已鎖定' : '未封盤，節點尚未固定';
    $('statsOverviewMeta').textContent = lock + (data.anchor ? ' · ' + checkpointTimingZh(data) : '')
      + (data.sealed ? ' · 封盤' : '')
      + ((data.nodes || []).length ? ' · 節點 ' + data.nodes.length : '')
      + statsLagText(data);
  }
  let html = '<div class="stats-overview-rows">';
  STATS_BOARDS.forEach((spec) => {
    const rows = top6LiveRows(data.boards[spec.id]);
    html += '<div class="stats-overview-row" data-board="' + spec.id + '">'
      + '<button type="button" class="stats-overview-label" data-open-board="' + spec.id + '">'
      + spec.title + '</button>';
    if (!rows.length) {
      html += '<p class="empty">尚無前 6</p>';
    } else {
      html += '<div class="stats-overview-picks">';
      rows.forEach((row) => {
        html += '<span class="stats-overview-pick"><span class="horse">'
          + row.horse + '</span>'
          + '<span class="chg">' + fmtChange(row.live_rank_change) + '</span></span>';
      });
      html += '</div>';
    }
    html += '<button type="button" class="stats-overview-copy" data-copy-board="'
      + spec.id + '" data-label="複製">複製</button>';
    html += '</div>';
  });
  html += '</div>';
  box.innerHTML = html;
}

function statsLagText(data) {
  const lag = (data.nodes || []).filter((n) => n.lag_zh && n.reached !== false)
    .map((n) => (n.label_zh || n.label) + ' ' + n.lag_zh);
  if (data.scoring_version && data.scoring_version !== 5) lag.unshift('舊版計分');
  return lag.length ? ' · ' + lag.join(' · ') : '';
}

function renderStatsBoard() {
  renderStatsTabs();
  const onOverviewTab = sectionTabOf('stats') === 'overview';
  const overview = state.statsBoard === 'overview';
  if ($('statsBoardTabs')) $('statsBoardTabs').hidden = !onOverviewTab;
  if ($('statsOverviewPanel')) $('statsOverviewPanel').hidden = !onOverviewTab || !overview;
  if ($('statsBoardPanel')) $('statsBoardPanel').hidden = !onOverviewTab || overview;
  if (!onOverviewTab) return;
  if (overview) {
    renderStatsOverview();
    return;
  }
  const data = state.statsPayload;
  const spec = STATS_BOARDS.find((b) => b.id === state.statsBoard) || STATS_BOARDS[0];
  if ($('statsBoardTitle')) $('statsBoardTitle').textContent = spec.title;
  const box = $('statsBoard');
  if (!box) return;
  if (!data || !data.boards || !data.boards[spec.id]) {
    box.innerHTML = '<p class="empty">尚無統計</p>';
    return;
  }
  const board = data.boards[spec.id];
  const labels = data.labels || [];
  const nodes = data.nodes || [];
  if ($('statsBoardMeta')) {
    const lock = data.locked ? '已封盤，節點已鎖定' : '未封盤，節點尚未固定';
    $('statsBoardMeta').textContent = lock
      + (data.anchor ? ' · ' + checkpointTimingZh(data) : '')
      + (nodes.length ? ' · 節點 ' + nodes.length : '')
      + statsLagText(data);
  }
  const rows = board.rows || [];
  if (!rows.length) {
    box.innerHTML = '<p class="empty">尚無統計</p>';
    return;
  }
  let html = '<div class="stats-scroll"><table><thead><tr>'
    + '<th>馬</th><th>臨場名次</th><th>臨場' + spec.score + '</th>';
  labels.forEach((label, idx) => {
    const zh = label === 'SEALED' ? '封盤' : label;
    const node = nodes[idx] || {};
    const lag = node.lag_zh && node.reached !== false ? '<br/><small>' + node.lag_zh + '</small>' : '';
    html += '<th>' + zh + '名次' + lag + '</th><th>' + zh + spec.score + '</th><th>' + zh + '變動</th>';
  });
  html += '</tr></thead><tbody>';
  rows.forEach((row) => {
    html += '<tr><td>' + row.horse + '</td><td>'
      + (row.live_rank == null ? '—' : row.live_rank) + '</td><td class="mono">'
      + fmtStatsScore(row.live_score, spec.id) + '</td>';
    const cps = row.checkpoints || [];
    labels.forEach((label, idx) => {
      const cell = cps[idx] || {};
      const node = nodes[idx] || {};
      const pending = node.reached === false ? '尚未到' : null;
      html += '<td>' + (pending || (cell.rank == null ? '—' : cell.rank)) + '</td>'
        + '<td class="mono">' + (pending || fmtStatsScore(cell.score, spec.id)) + '</td>'
        + '<td>' + (pending ? '—' : fmtStatsChange(cell, spec.id)) + '</td>';
    });
    html += '</tr>';
  });
  html += '</tbody></table></div>';
  box.innerHTML = html;
}

function renderStatsReturns(data) {
  const board = $('statsReturnsBoard');
  const meta = $('statsReturnsMeta');
  const unsettledBox = $('statsReturnsUnsettled');
  const placeBoard = $('statsPlaceRateBoard');
  if (!board) return;
  if (!data) {
    board.innerHTML = '<p class="empty">尚無模擬投注回報</p>';
    if (placeBoard) placeBoard.innerHTML = '<p class="empty">尚無入圍率</p>';
    if (meta) meta.innerHTML = '';
    if (unsettledBox) unsettledBox.innerHTML = '';
    return;
  }
  if (data.hint_zh && $('statsReturnsHint')) $('statsReturnsHint').textContent = data.hint_zh;
  if (data.place_rates && data.place_rates.hint_zh && $('statsPlaceRateHint')) {
    $('statsPlaceRateHint').textContent = data.place_rates.hint_zh;
  }
  rememberReturnsDates(data);
  if (meta) {
    meta.innerHTML = '<span>檢查點 <strong>' + (data.checkpoint_zh || '封盤（最後一幀）') + '</strong></span>'
      + '<span>彩池 <strong>' + (data.pool_zh || data.pool || '—') + '</strong></span>'
      + '<span>未結算場次 <strong>' + (data.n_unsettled || 0) + '</strong></span>'
      + (data.n_legacy_scoring && !data.current_only
        ? '<span>舊版計分 <strong>' + data.n_legacy_scoring + '</strong></span>' : '');
  }
  const rows = data.rows || [];
  if (!rows.length) {
    board.innerHTML = '<p class="empty">尚無模擬投注回報</p>';
  } else {
    board.innerHTML = '<div class="returns-scroll">' + returnsTableHtml(data) + '</div>';
  }
  if (placeBoard) {
    const placeHtml = placeRateTableHtml(data);
    placeBoard.innerHTML = placeHtml
      ? '<div class="returns-scroll">' + placeHtml + '</div>'
      : '<p class="empty">尚無入圍率</p>';
  }
  const unsettled = data.unsettled || [];
  if (!unsettledBox) return;
  if (!unsettled.length) {
    unsettledBox.innerHTML = legacyScoringHtml(data);
    return;
  }
  unsettledBox.innerHTML = legacyScoringHtml(data) + '<p class="hint">未結算：'
    + unsettled.map((u) => '日 ' + raceDayLabel(u.date_id) + ' 第 ' + u.scene_num + ' 場'
      + (u.reason_zh ? '（' + u.reason_zh + '）' : '')).join('、')
    + '。</p>';
}

function statsReturnsSelectionMatches(dateId, pool, checkpoint, seq) {
  if (seq != null && seq !== state.statsReturnsSeq) return false;
  if (Number(state.statsDateId || 0) !== Number(dateId || 0)) return false;
  if (String(state.statsReturnsPool || 'WIN') !== String(pool || 'WIN')) return false;
  if (String(state.statsReturnsCheckpoint || '') !== String(checkpoint || '')) return false;
  return true;
}

async function loadStatsReturns() {
  const poolEl = $('statsReturnsPool');
  const cpEl = $('statsReturnsCheckpoint');
  if (poolEl) state.statsReturnsPool = poolEl.value || 'WIN';
  if (cpEl) state.statsReturnsCheckpoint = cpEl.value || '';
  const dateId = state.statsDateId;
  const pool = state.statsReturnsPool || 'WIN';
  const checkpoint = state.statsReturnsCheckpoint || '';
  const seq = ++state.statsReturnsSeq;
  let url = '/api/hypothetical-returns?pool=' + encodeURIComponent(pool);
  if (dateId) url += '&date_id=' + encodeURIComponent(dateId);
  if (checkpoint) {
    url += '&checkpoint=' + encodeURIComponent(checkpoint);
  }
  if ($('statsReturnsCurrentOnly') && $('statsReturnsCurrentOnly').checked) url += '&current_only=1';
  if ($('statsReturnsExcludeIncomplete') && $('statsReturnsExcludeIncomplete').checked) url += '&exclude_incomplete=1';
  if ($('statsReturnsBoard')) {
    $('statsReturnsBoard').innerHTML = '<p class="empty">載入模擬投注回報…</p>';
  }
  if ($('statsPlaceRateBoard')) {
    $('statsPlaceRateBoard').innerHTML = '<p class="empty">載入入圍率…</p>';
  }
  try {
    const res = await fetch(url);
    const data = await res.json();
    if (!statsReturnsSelectionMatches(dateId, pool, checkpoint, seq)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    if (data.date_id != null && dateId != null && Number(data.date_id) !== Number(dateId)) return;
    renderStatsReturns(data);
  } catch (e) {
    if (!statsReturnsSelectionMatches(dateId, pool, checkpoint, seq)) return;
    if ($('statsReturnsBoard')) {
      $('statsReturnsBoard').innerHTML = '<p class="empty">模擬投注回報載入失敗：'
        + (e.message || e) + '</p>';
    }
    if ($('statsPlaceRateBoard')) {
      $('statsPlaceRateBoard').innerHTML = '<p class="empty">入圍率載入失敗：'
        + (e.message || e) + '</p>';
    }
  }
}

function statsSelectionMatches(dateId, scene, seq) {
  if (seq != null && seq !== state.statsSceneSeq) return false;
  if (Number(state.statsScene) !== Number(scene)) return false;
  if (Number(state.statsDateId || 0) !== Number(dateId || 0)) return false;
  return true;
}

async function loadStatsScene(refreshReturns) {
  const scene = state.statsScene;
  const dateId = state.statsDateId;
  const seq = ++state.statsSceneSeq;
  if (scene == null) return;
  let url = '/api/stats?scene=' + encodeURIComponent(scene);
  if (dateId) url += '&date_id=' + encodeURIComponent(dateId);
  try {
    const res = await fetch(url);
    const data = await res.json();
    if (!statsSelectionMatches(dateId, scene, seq)) return;
    if (!res.ok) throw new Error(data.error || res.statusText);
    if (data.date_id != null && dateId != null && Number(data.date_id) !== Number(dateId)) return;
    if (data.scene_num != null && Number(data.scene_num) !== Number(scene)) return;
    state.statsPayload = data;
    rememberRaceDate(data.date_id, data.race_date);
    if ($('statsMeta')) {
      $('statsMeta').innerHTML = '<span>賽日 <strong>' + raceDayLabel(data.date_id || dateId)
        + '</strong></span><span>場次 <strong>' + scene + '</strong></span>'
        + '<span>狀態 <strong>' + (data.sealed ? '封盤' : '未封盤') + '</strong></span>';
    }
    renderStatsBoard();
  } catch (e) {
    if (!statsSelectionMatches(dateId, scene, seq)) return;
    const kept = state.statsPayload
      && Number(state.statsPayload.scene_num) === Number(scene)
      && (dateId == null || state.statsPayload.date_id == null
        || Number(state.statsPayload.date_id) === Number(dateId));
    if (kept) return;
    if ($('statsOverview')) $('statsOverview').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
    if ($('statsBoard')) $('statsBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
  }
  if (refreshReturns !== false && Number(state.statsDateId || 0) === Number(dateId || 0)) {
    loadStatsReturns();
  }
}

async function loadStatsPage() {
  const pageSeq = ++state.statsPageSeq;
  renderStatsTabs();
  try {
    const hist = await (await fetch('/api/history')).json();
    if (pageSeq !== state.statsPageSeq) return;
    const days = hist.days || [];
    rememberRaceDays(days);
    const dateIds = hist.date_ids || days.map((d) => d.date_id);
    if (state.statsDateId == null && dateIds.length) {
      state.statsDateId = dateIds[0];
    }
    if ($('statsDayNav')) {
      $('statsDayNav').innerHTML = dateIds.map((id) => {
        const cls = Number(id) === Number(state.statsDateId) ? 'active' : '';
        return '<button type="button" data-date="' + id + '" class="' + cls + '">' + raceDayLabel(id) + '</button>';
      }).join('');
      revealActiveDay($('statsDayNav'));
      $('statsDayNav').onclick = (ev) => {
        const btn = ev.target.closest('button[data-date]');
        if (!btn) return;
        const nextDate = Number(btn.getAttribute('data-date'));
        if (Number(nextDate) === Number(state.statsDateId) && state.statsScene != null) return;
        state.statsDateId = nextDate;
        state.statsScene = null;
        state.statsPayload = null;
        state.statsSceneSeq += 1;
        state.statsReturnsSeq += 1;
        if ($('statsMeta')) {
          $('statsMeta').innerHTML = '<span>賽日 <strong>' + raceDayLabel(nextDate)
            + '</strong></span><span>場次 <strong>—</strong></span>'
            + '<span>狀態 <strong>—</strong></span>';
        }
        if ($('statsOverview')) $('statsOverview').innerHTML = '<p class="empty">載入中…</p>';
        if ($('statsOverviewMeta')) $('statsOverviewMeta').textContent = '';
        if ($('statsReturnsBoard')) {
          $('statsReturnsBoard').innerHTML = '<p class="empty">載入模擬投注回報…</p>';
        }
        if ($('statsReturnsMeta')) $('statsReturnsMeta').innerHTML = '';
        if ($('statsReturnsUnsettled')) $('statsReturnsUnsettled').innerHTML = '';
        loadStatsReturns();
        loadStatsPage();
      };
    }
    const day = days.find((d) => Number(d.date_id) === Number(state.statsDateId)) || days[days.length - 1];
    let scenes = [];
    if (day && day.scenes) {
      scenes = day.scenes.map((s) => (typeof s === 'object' ? s.scene_num : s));
    }
    let statusRows = [];
    try {
      const live = await (await fetch('/api/scenes')).json();
      if (pageSeq !== state.statsPageSeq) return;
      rememberLiveDay(live);
      if (!state.statsDateId || Number(live.date_id) === Number(state.statsDateId)) {
        statusRows = live.scenes || [];
        if (!scenes.length) scenes = statusRows.map((s) => s.scene_num);
      }
    } catch (e) {}
    if (pageSeq !== state.statsPageSeq) return;
    if (!scenes.length) scenes = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];
    if (state.statsScene == null || !scenes.includes(Number(state.statsScene))) {
      state.statsScene = scenes[0];
    }
    renderSceneNav('statsSceneNav', scenes, state.statsScene, (n) => {
      state.statsScene = n;
      syncSceneNavActive('statsSceneNav', n);
      loadStatsScene();
    }, statusRows);
    await loadStatsScene();
    if (pageSeq !== state.statsPageSeq) return;
    if (state.statsTimer) clearInterval(state.statsTimer);
    state.statsTimer = setInterval(() => {
      if (state.page === 'stats') loadStatsScene(false);
    }, 15000);
  } catch (e) {
    if (pageSeq !== state.statsPageSeq) return;
    if ($('statsHint')) $('statsHint').textContent = '統計載入失敗：' + (e.message || e);
  }
}

boot();
</script>
</body>
</html>
"""


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_scenes(raw: str | None) -> list[int]:
    if not raw or not raw.strip():
        return list(range(1, 12))
    return [int(x) for x in raw.split(",") if x.strip()]


def _enrich_refresh_meta(
    payload: dict[str, Any],
    snaps: list,
    *,
    minutes_to_post: float | None = None,
    meeting_active: bool = True,
    running_status: int | None = None,
) -> dict[str, Any]:
    life = payload.get("lifecycle") or (snaps[-1].lifecycle if snaps else "SKIP")
    if snaps:
        seal = resolve_seal(snaps)
        payload["sealed_at"] = seal.anchor_at
        payload["seal_confirmed_at"] = seal.confirmed_at
        if seal.sealed and life != "CLOSED":
            life = "SEALED"
        elif not seal.sealed and life == "SEALED":
            life = "AT_POST"
    payload["lifecycle"] = life
    if snaps:
        payload["scene_status"] = snaps[-1].scene_status
    state, message = race_state_for(life, snaps)
    payload["race_state"] = state if snaps else (payload.get("race_state") or state)
    if message and not payload.get("message"):
        payload["message"] = message

    time_bar = snaps[-1].time_bar if snaps else None
    payload["meeting_active"] = meeting_active
    if running_status is not None:
        payload["running_status"] = running_status
    if minutes_to_post is not None:
        payload["minutes_to_post"] = round(float(minutes_to_post), 2)

    suggested = ui_refresh_seconds(
        life,
        minutes_to_post=minutes_to_post,
        time_bar=time_bar,
        meeting_active=meeting_active,
    )
    payload["suggested_refresh_sec"] = suggested
    # Off-day / sealed / finished: no live hammer; auto Live off
    payload["allow_live_refresh"] = (
        meeting_active
        and life not in {"SEALED", "CLOSED"}
        and state == "open"
        and suggested > 0
    )
    return payload


def _meeting_context(app: "AppState", scene: int) -> dict[str, Any]:
    """Use poller cache (updated by poll_once / refresh_scene); no live fetch here."""
    poller = app.poller
    return {
        "meeting_active": poller.meeting_active,
        "running_status": poller.running_status,
        "minutes_to_post": poller.minutes_to_post(scene),
    }


def _leaderboard_for(app: "AppState", *, scene: int, window: float) -> dict[str, Any]:
    meeting = _meeting_context(app, scene)
    payload = leaderboard_payload(
        app.store,
        scene=scene,
        window=window,
        min_delta_i=app.min_delta_i,
        min_delta_p=app.min_delta_p,
        date_id=live_meeting_date_id(app),
        **meeting,
    )
    payload["poller_running"] = app.poller_running
    return payload


def live_meeting_date_id(state: "AppState") -> int | None:
    return meeting_date_id(state.store, getattr(state.poller, "date_id", None))


def request_date_id(state: "AppState", explicit: int | None) -> int | None:
    """History passes date_id; live routes omit it and stay on this meeting."""
    if explicit is not None:
        return explicit
    return live_meeting_date_id(state)


def picks_payload(
    app: "AppState",
    *,
    scene: int,
    board: str,
) -> dict[str, Any]:
    """Top overview horses for one stats board on the latest race day."""
    if board not in PICK_BOARD_IDS:
        raise ValueError("unknown board")
    stats = stats_payload(app, scene=scene, date_id=None)
    horses = overview_pick_horses((stats.get("boards") or {}).get(board))
    return {
        "api_version": API_VERSION,
        "board": board,
        "scene": scene,
        "date_id": stats.get("date_id"),
        "sealed": bool(stats.get("sealed")),
        "horses": horses,
    }


LIVE_PICK_BOARD_IDS = (
    "consensus",
    "interval",
    "rank",
    "shorten",
    "gap",
    "cum",
    "burst",
    "anomaly",
)


def _live_pick_horse_key(horse: Any) -> tuple[int, Any]:
    text = str(horse)
    if text.isdigit():
        return (0, int(text))
    return (1, text)


def live_overview_pick_horses(
    rows: list[Any] | None,
    *,
    positive_only: bool = False,
    score_key: str = "score",
    limit: int = 6,
) -> list[int | str]:
    """Horses shown on one live overview row, left to right."""
    ranked: list[tuple[int, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("horse") is None:
            continue
        try:
            rank_n = int(row.get("rank"))
        except (TypeError, ValueError):
            continue
        if rank_n < 1 or rank_n > limit:
            continue
        if positive_only:
            try:
                score = float(row.get(score_key))
            except (TypeError, ValueError):
                score = 0.0
            if score <= 0:
                continue
        ranked.append((rank_n, row.get("horse")))
    ranked.sort(key=lambda item: (item[0], _live_pick_horse_key(item[1])))
    horses: list[int | str] = []
    for _, horse in ranked[:limit]:
        text = str(horse)
        horses.append(int(text) if text.isdigit() else horse)
    return horses


def _anomaly_overview_rows(live_board: list[Any] | None) -> list[dict[str, Any]]:
    """Match the live overview: rank follows the live-board order, starting at 1."""
    rows: list[dict[str, Any]] = []
    for index, row in enumerate(live_board or [], start=1):
        if not isinstance(row, dict):
            continue
        item = dict(row)
        item["rank"] = index
        rows.append(item)
    return rows


def live_picks_payload(
    app: "AppState",
    *,
    scene: int,
    board: str,
) -> dict[str, Any]:
    """Horses currently shown on one live overview row."""
    if board not in LIVE_PICK_BOARD_IDS:
        raise ValueError("unknown board")
    resolved = request_date_id(app, None)
    interval = _leaderboard_for(app, scene=scene, window=0.0)
    horses: list[int | str]
    if board == "consensus":
        payload = consensus_payload(app, scene=scene, date_id=resolved)
        horses = live_overview_pick_horses(payload.get("horses") or [])
    elif board == "interval":
        horses = live_overview_pick_horses(interval.get("leaderboard") or [])
    elif board == "rank":
        payload = rank_points_payload(app.store, scene=scene, date_id=resolved)
        horses = live_overview_pick_horses(payload.get("leaderboard") or [])
    elif board in {"shorten", "gap"}:
        payload = index_boards_payload(app.store, scene=scene, date_id=resolved)
        key = "shorten" if board == "shorten" else "gap_widen"
        horses = live_overview_pick_horses(
            ((payload.get(key) or {}).get("leaderboard") or []),
            positive_only=True,
        )
    elif board == "cum":
        checkpoint = app.checkpoint_payload(scene)
        board_data = checkpoint.get("board") or {}
        frames = board_data.get("frames") or []
        chosen = None
        if board_data.get("sealed"):
            chosen = next((frame for frame in frames if frame.get("label") == "SEALED"), None)
        latest = board_data.get("latest_label")
        if chosen is None and latest:
            chosen = next((frame for frame in frames if frame.get("label") == latest), None)
        if chosen is None and frames:
            chosen = frames[-1]
        horses = live_overview_pick_horses((chosen or {}).get("cumulative_leaderboard") or [])
    elif board == "burst":
        payload = anomalies_payload(app.store, scene=scene, date_id=resolved)
        rows = [
            row
            for row in (payload.get("count_board") or [])
            if isinstance(row, dict) and float(row.get("event_count") or 0) > 0
        ]
        horses = live_overview_pick_horses(rows)
    else:
        payload = anomalies_payload(app.store, scene=scene, date_id=resolved)
        horses = live_overview_pick_horses(
            _anomaly_overview_rows(payload.get("live_board") or [])
        )
    date_id = interval.get("date_id")
    if date_id is None:
        snaps = app.store.load_scene(scene, date_id=resolved)
        if snaps and snaps[-1].date_id is not None:
            date_id = snaps[-1].date_id
        else:
            date_id = resolved
    sealed = interval.get("race_state") in {"sealed", "finished"} or interval.get("lifecycle") in {
        "SEALED",
        "CLOSED",
    }
    return {
        "api_version": API_VERSION,
        "board": board,
        "scene": scene,
        "date_id": date_id,
        "sealed": bool(sealed),
        "horses": horses,
    }


def leaderboard_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    window: float = 0.0,
    min_delta_i: float = 100.0,
    min_delta_p: float = 100.0,
    top: int | None = None,
    minutes_to_post: float | None = None,
    meeting_active: bool = True,
    running_status: int | None = None,
    date_id: int | None = None,
) -> dict[str, Any]:
    del window  # Live ranking always uses the rolling window for the time to post.
    snaps = store.load_scene(scene, date_id=date_id)
    if date_id is None and snaps and snaps[-1].date_id is not None:
        latest_date = snaps[-1].date_id
        snaps = [s for s in snaps if s.date_id == latest_date]
    enrich_kw = {
        "minutes_to_post": minutes_to_post,
        "meeting_active": meeting_active,
        "running_status": running_status,
    }
    if len(snaps) < 2:
        return _enrich_refresh_meta(
            {
                "scene_num": scene,
                "lifecycle": snaps[-1].lifecycle if snaps else "SKIP",
                "window": {"kind": "insufficient"},
                "pool": "WIN+PLA",
                "delta_pool": 0.0,
                "leaderboard": [],
                "flags": ["need_more_snapshots"],
                "disclaimer": (
                    "estimated from WIN+PLA (+QIN+QPL when stored) pool + odds; "
                    "not official per-horse investment"
                ),
                "snapshot_count": len(snaps),
                "error": None,
            },
            snaps,
            **enrich_kw,
        )

    board = build_live_leaderboard(
        snaps,
        min_abs_delta_i=min_delta_i,
        min_delta_p=min_delta_p,
        top_n=top,
    )

    if board is None:
        # Still surface lifecycle / pool delta so the UI is not blank meta
        delta_pool_win = snaps[-1].pool_win - snaps[-2].pool_win
        delta_pool_pla = snaps[-1].pool_pla - snaps[-2].pool_pla
        delta_pool = delta_pool_win + delta_pool_pla
        return _enrich_refresh_meta(
            {
                "scene_num": scene,
                "lifecycle": snaps[-1].lifecycle,
                "window": {
                    "t1": snaps[-2].fetched_at,
                    "t2": snaps[-1].fetched_at,
                    "kind": "empty",
                },
                "pool": "WIN+PLA",
                "delta_pool": delta_pool,
                "delta_pool_win": delta_pool_win,
                "delta_pool_pla": delta_pool_pla,
                "leaderboard": [],
                "flags": ["no_attributable_delta"],
                "disclaimer": "estimated from pool + odds; not official per-horse investment",
                "snapshot_count": len(snaps),
            },
            snaps,
            **enrich_kw,
        )

    out = board.to_dict()
    out["snapshot_count"] = len(snaps)
    return _enrich_refresh_meta(out, snaps, **enrich_kw)


def index_boards_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
) -> dict[str, Any]:
    """落飛指數 and 位置追趕指數 reference boards. Does not replace live rank."""
    snaps = store.load_scene(scene, date_id=date_id)
    if date_id is None and snaps and snaps[-1].date_id is not None:
        latest_date = snaps[-1].date_id
        snaps = [s for s in snaps if s.date_id == latest_date]
    payload = cached_index_boards(snaps)
    if payload.get("scene_num") is None:
        payload["scene_num"] = scene
    if payload.get("date_id") is None and date_id is not None:
        payload["date_id"] = date_id
    return payload


def meeting_last_scene(
    store: JsonlSnapshotStore,
    date_id: int | None,
    *,
    scene_count: int | None = None,
    known_scenes: list[int] | None = None,
) -> int | None:
    """Last race of the day, when the meeting length or stored scenes are known."""
    if scene_count:
        return int(scene_count)
    if date_id is not None:
        scenes = store.scenes_for(int(date_id))
        if scenes:
            return max(scenes)
    if known_scenes:
        return max(int(n) for n in known_scenes)
    return None


def money_list_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
    last_scene: int | None = None,
) -> dict[str, Any]:
    """Combined per-horse money list for the live page."""
    snaps = store.load_scene(scene, date_id=date_id)
    if date_id is None and snaps and snaps[-1].date_id is not None:
        date_id = snaps[-1].date_id
        snaps = [s for s in snaps if s.date_id == date_id]
    previous = []
    if scene > 1:
        previous = store.load_scene(scene - 1, date_id=date_id)
        if date_id is not None:
            previous = [s for s in previous if s.date_id == date_id]
    if last_scene is None:
        last_scene = meeting_last_scene(store, date_id)
    combo_store = ComboStore(default_combo_dir(store.path))
    resolved = date_id
    payload = build_money_list(
        snaps,
        (lambda since: combo_store.load_recent(resolved, scene, since)) if resolved is not None else None,
        previous_snapshots=previous,
        last_scene=last_scene,
    )
    payload["scene_num"] = scene
    payload["date_id"] = date_id
    return payload


HISTORY_VIEWS = frozenset({
    "money-list", "fund-board", "rank-points", "index-boards", "anomalies",
    "pool-index", "checkpoints", "consensus", "curves",
})


def money_list_last_scene(state: "AppState", date_id: int | None) -> int | None:
    poller_count = None
    if (
        date_id is not None
        and state.poller.date_id is not None
        and int(date_id) == int(state.poller.date_id)
    ):
        poller_count = state.poller.scene_count
    return meeting_last_scene(
        state.store, date_id, scene_count=poller_count, known_scenes=state.scenes,
    )


def _scene_snaps(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
) -> tuple[list, int | None]:
    snaps = store.load_scene(scene, date_id=date_id)
    if date_id is None and snaps and snaps[-1].date_id is not None:
        date_id = snaps[-1].date_id
        snaps = [s for s in snaps if s.date_id == date_id]
    return snaps, date_id


def fund_board_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    """Display-only funds table. Does not write files or change official scores."""
    snaps, date_id = _scene_snaps(store, scene=scene, date_id=date_id)
    payload = cached("fund_board", snaps, lambda: build_fund_board(snaps, at=at), at)
    payload["scene_num"] = scene
    payload["date_id"] = date_id
    if at:
        payload["minutes"] = minute_snapshots(snaps)
    from .horse_cards import attach_horse_cards

    payload = attach_horse_cards(payload, store_path=store.path, scene=scene, date_id=date_id)
    return attach_fund_display(
        payload,
        snaps,
        store_path=str(store.path),
        scene=scene,
        date_id=date_id,
        at=at,
    )


def fund_horse_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    horse: str,
    date_id: int | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    """One horse's interval category scores and odds. Read only."""
    snaps, date_id = _scene_snaps(store, scene=scene, date_id=date_id)
    payload = build_fund_horse(snaps, horse, at=at)
    payload["scene_num"] = scene
    payload["date_id"] = date_id
    from .horse_cards import attach_horse_cards

    return attach_horse_cards(payload, store_path=store.path, scene=scene, date_id=date_id)


def pool_index_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
) -> dict[str, Any]:
    """Per-pool 區間資金 and 累計名次. Display only, read only."""
    snaps, date_id = _scene_snaps(store, scene=scene, date_id=date_id)
    payload = cached_pool_index(snaps)
    payload["scene_num"] = scene
    payload["date_id"] = date_id
    return payload


def flow_trend_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    """資金趨向指數 of one frame. Display only, read only."""
    snaps, date_id = _scene_snaps(store, scene=scene, date_id=date_id)
    return {"scene_num": scene, "date_id": date_id, "at": at or None, "trend": trend_at(snaps, at)}


def index_step_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    """Bar chart data and one timeline frame of the 區間資金指數 page. Read only."""
    snaps, date_id = _scene_snaps(store, scene=scene, date_id=date_id)
    payload = build_index_step(snaps, at)
    payload["scene_num"] = scene
    payload["date_id"] = date_id
    horses = [str(h) for h in payload["bars"][3]] if payload["bars"] else []
    payload["names"] = horse_names(horses, store.path, scene=scene, date_id=date_id) if horses else {}
    return payload


def rank_points_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
) -> dict[str, Any]:
    """Adjacent-interval rank points. Reference only; does not replace live rank."""
    snaps = store.load_scene(scene, date_id=date_id)
    if date_id is None and snaps and snaps[-1].date_id is not None:
        latest_date = snaps[-1].date_id
        snaps = [s for s in snaps if s.date_id == latest_date]
    payload = cached_rank_points(snaps)
    if payload.get("scene_num") is None:
        payload["scene_num"] = scene
    if payload.get("date_id") is None and date_id is not None:
        payload["date_id"] = date_id
    return payload


def _cumulative_rows_for(board: Any) -> list[dict[str, Any]]:
    if board is None or not getattr(board, "frames", None):
        return []
    frames = list(board.frames)
    chosen = None
    if board.sealed:
        chosen = next((frame for frame in frames if frame.label == "SEALED"), None)
    if chosen is None and board.latest_label:
        chosen = next((frame for frame in frames if frame.label == board.latest_label), None)
    if chosen is None:
        chosen = frames[-1]
    return [horse.to_dict() for horse in chosen.cumulative_leaderboard]


def _cumulative_rows_before(board: Any, fetched_at: str) -> list[dict[str, Any]]:
    if board is None or not getattr(board, "frames", None):
        return []
    chosen = None
    for frame in board.frames:
        if frame.t <= fetched_at:
            chosen = frame
    if chosen is None:
        return []
    return [horse.to_dict() for horse in chosen.cumulative_leaderboard]


def consensus_payload(
    app: "AppState",
    *,
    scene: int,
    date_id: int | None = None,
) -> dict[str, Any]:
    """Top 6 horses from the six weighted ranking boards."""
    resolved = request_date_id(app, date_id)
    interval = leaderboard_payload(
        app.store,
        scene=scene,
        window=0.0,
        min_delta_i=app.min_delta_i,
        min_delta_p=app.min_delta_p,
        date_id=resolved,
    )
    points = rank_points_payload(app.store, scene=scene, date_id=resolved)
    indexes = index_boards_payload(app.store, scene=scene, date_id=resolved)
    anomalies = anomalies_payload(app.store, scene=scene, date_id=resolved)
    checkpoints = ensure_checkpoints_for_scene(
        app.store,
        app.checkpoints,
        scene,
        date_id=resolved,
        late_window_sec=app.late_window_sec,
        min_abs_delta_i=min(app.min_delta_i, 1.0),
    )
    shorten = (indexes.get("shorten") or {}).get("leaderboard") or []
    gap = (indexes.get("gap") or indexes.get("gap_widen") or {}).get("leaderboard") or []
    inputs = {
        "interval_rows": interval.get("leaderboard") or [],
        "rank_point_rows": points.get("leaderboard") or [],
        "shorten_rows": shorten,
        "gap_rows": gap,
        "cumulative_rows": _cumulative_rows_for(checkpoints),
        "sudden_rows": anomalies.get("count_board") or [],
    }
    payload = consensus_from_boards(**inputs)
    payload["scene_num"] = scene
    payload["date_id"] = resolved
    snaps = app.store.load_scene(scene, date_id=resolved)
    if resolved is None and snaps and snaps[-1].date_id is not None:
        latest_date = snaps[-1].date_id
        snaps = [snap for snap in snaps if snap.date_id == latest_date]
    market_order = odds_baseline_ranks(seal_win_odds(snaps) if snaps else {})
    market = {horse: i for i, horse in enumerate(market_order, start=1)}
    payload["overlap"] = board_overlap(board_ranks(**inputs), market_order)
    for row in payload["horses"]:
        horse = str(row["horse"])
        odds_win = None
        odds_pla = None
        for snap in reversed(snaps):
            if odds_win is None and horse in snap.win:
                odds_win = snap.win.get(horse)
            if odds_pla is None and horse in snap.pla:
                odds_pla = snap.pla.get(horse)
            if odds_win is not None and odds_pla is not None:
                break
        row["odds_win"] = odds_win
        row["odds_pla"] = odds_pla
        row["market_rank"] = market.get(horse)
    return payload


def anomalies_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    date_id: int | None = None,
) -> dict[str, Any]:
    """Sudden-inflow boards from raw snapshots (not curves or checkpoints)."""
    snaps = store.load_scene(scene, date_id=date_id)
    payload = cached_anomaly_boards(snaps, date_id=date_id)
    if payload.get("scene_num") is None:
        payload["scene_num"] = scene
    return payload


def _venue_from_title(title: str | None) -> str | None:
    text = str(title or "")
    venue = None
    for name in ("沙田", "跑馬地"):
        if name in text:
            venue = name
            break
    surface = "草地" if "草地" in text else ("全天候" if "全天候" in text else None)
    if venue and surface:
        return venue + " " + surface
    return venue or surface


def race_card_fields(
    store_path: str,
    *,
    date_id: int | None,
    scene: int,
    snaps: list | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Post time and venue from stored helper title or snapshot post time."""
    title = None
    if date_id is not None:
        meeting = ResultStore(default_form_dir(store_path)).load(int(date_id)) or {}
        race = (meeting.get("races") or {}).get(str(int(scene))) or {}
        title = race.get("title")
    post = None
    parsed = parse_helper_title(title) if title else None
    if parsed is not None:
        post = parsed.strftime("%H:%M")
    elif snaps:
        raw = (snaps[-1].raw_meta or {}).get("post_time")
        if raw:
            text = str(raw)
            post = text[11:16] if len(text) >= 16 and text[10] == "T" else text
    return {
        "title": title,
        "post_time": post,
        "venue": _venue_from_title(title),
        "status": status,
    }


def scenes_status_payload(state: "AppState") -> dict[str, Any]:
    """Per-scene lifecycle for scene-nav + auto-jump after seal."""
    date_id = live_meeting_date_id(state)
    meeting_has_snaps = False
    if date_id is not None:
        meeting_has_snaps = any(
            state.store.load_scene(n, date_id=date_id) for n in state.scenes
        )
    rows: list[dict[str, Any]] = []
    for n in state.scenes:
        snaps = state.store.load_scene(n, date_id=date_id)
        if not snaps:
            leftover_only = meeting_has_snaps and bool(state.store.load_scene(n))
            if leftover_only:
                continue
            rows.append(
                {
                    "scene_num": n,
                    "lifecycle": None,
                    "race_state": "unknown",
                    "sealed": False,
                    "sealed_zh": None,
                    "sealed_at": None,
                    "snapshot_count": 0,
                    "date_id": date_id,
                }
            )
            continue
        seal = resolve_seal(snaps)
        life = effective_lifecycle(snaps, seal)
        rs, _msg = race_state_for(life, snaps)
        # Unknown scenes with no activity stay unknown; OPEN with snaps = open
        if rs == "open" and life in {None, "SKIP"} and len(snaps) < 2:
            rs = "unknown"
        sealed = rs == "sealed" or life == "SEALED"
        sealed_at = None
        if sealed or life == "CLOSED" or rs == "finished":
            sealed_at = seal.anchor_at or snaps[-1].fetched_at
        rows.append(
            {
                "scene_num": n,
                "lifecycle": life,
                "race_state": rs,
                "sealed": sealed,
                "sealed_zh": "封盤" if sealed else None,
                "sealed_at": sealed_at,
                "seal_confirmed_at": seal.confirmed_at,
                "snapshot_count": len(snaps),
                "scene_status": snaps[-1].scene_status,
                "date_id": date_id if date_id is not None else snaps[-1].date_id,
                "minutes_to_post": state.poller.minutes_to_post(n),
                "race_card": race_card_fields(
                    str(state.store.path),
                    date_id=date_id if date_id is not None else snaps[-1].date_id,
                    scene=n,
                    snaps=snaps,
                    status="封盤" if sealed else None,
                ),
            }
        )

    return {
        "scenes": rows,
        "focus_scene": getattr(state.poller, "focus_scene", None),
        "meeting_active": state.poller.meeting_active,
        "running_status": state.poller.running_status,
        "date_id": date_id,
        "race_date": state.race_date_for(date_id),
    }


def _default_curve_dir(store_path: str) -> str:
    return str(Path(store_path).resolve().parent / "curves")


def _default_checkpoint_dir(store_path: str) -> str:
    return str(Path(store_path).resolve().parent / "checkpoints")


def _default_candle_dir(store_path: str) -> str:
    return str(default_candle_dir(store_path))


def _default_results_dir(store_path: str) -> str:
    return str(default_results_dir(store_path))


def _default_returns_dir(store_path: str) -> str:
    return str(default_returns_dir(store_path))


def _default_checkpoint_returns_dir(store_path: str) -> str:
    return str(default_checkpoint_returns_dir(store_path))


_CHECKPOINT_MINUTE_FLAGS = (30, 15, 10, 5, 4, 3, 2, 1)


def _checkpoint_reached(
    label: str, snaps: list[OddsSnapshot], *, sealed: bool
) -> bool:
    """Whether this node has been reached on the live clock.

    Uses lifecycle and time_bar flags. Do not infer from the sliding
    last-snapshot axis, which marks every T-N as already due.
    """
    if sealed:
        return True
    if not snaps:
        return False
    if label == SEALED_LABEL:
        return False
    last = snaps[-1]
    if last.lifecycle in {"AT_POST", "SEALED", "CLOSED"}:
        return True
    try:
        minutes = int(str(label).split("-", 1)[1])
    except (IndexError, ValueError):
        return False
    bar = last.time_bar or {}
    for flag in _CHECKPOINT_MINUTE_FLAGS:
        if flag <= minutes and int(bar.get(str(flag)) or 0) == 1:
            return True
    if minutes >= 30 and last.lifecycle in {"LATE", "NEAR"}:
        return True
    if minutes >= 15 and last.lifecycle == "NEAR":
        return True
    return False


def _live_boards_from_frame(frame: Any) -> dict[str, Any]:
    boards = dict(getattr(frame, "stat_boards", None) or {})
    boards["latest_interval"] = interval_stat_rows(
        [
            {
                "rank": row.rank,
                "horse": row.horse,
                "delta_investment_est": row.delta_investment_est,
                "odds": row.odds,
            }
            for row in (getattr(frame, "leaderboard", None) or [])
        ]
    )
    if "consensus" not in boards:
        boards["consensus"] = {"horses": [], "weights": dict(WEIGHTS), "empty": True}
    return boards


def _sealed_stats_payload(
    app: "AppState",
    *,
    scene: int,
    date_id: int | None,
) -> dict[str, Any]:
    """Sealed stats read the stored checkpoint file. Do not recompute on open."""
    board = app.checkpoints.load(scene, date_id=date_id) if date_id is not None else None
    frames = list(board.frames) if board is not None else []
    sealed_frame = frame_by_label(board, SEALED_LABEL) if board is not None else None
    if sealed_frame is None and frames:
        sealed_frame = frames[-1]
    live = _live_boards_from_frame(sealed_frame) if sealed_frame is not None else {
        "consensus": {"horses": [], "weights": dict(WEIGHTS), "empty": True},
        "latest_interval": [],
    }
    previous_live = None
    if len(frames) >= 2:
        previous_live = _live_boards_from_frame(frames[-2])
    nodes = []
    for frame in frames:
        nodes.append(
            {
                "label": frame.label,
                "label_zh": checkpoint_label_zh(frame.label),
                "t": frame.t,
                "target_t": frame.target_t,
                "reached": True,
                "fixed": bool(board and board.stat_boards_locked),
                "locked": bool(board and board.stat_boards_locked),
                "lag_sec": frame.lag_sec,
                "stale_sample": "stale_sample" in frame.flags,
                "lag_zh": (
                    f"快照落後 {round(frame.lag_sec)} 秒"
                    if "stale_sample" in frame.flags and frame.lag_sec is not None
                    else None
                ),
            }
        )
    boards = {}
    for board_id in (
        "consensus",
        "latest_interval",
        "odds_shorten",
        "pla_catchup",
        "rank_points",
        "burst_count",
    ):
        boards[board_id] = build_board_timeline(
            live_boards=live,
            frames=frames,
            board_id=board_id,
            previous_live_boards=previous_live,
        )
    consensus = live.get("consensus") or {}
    return {
        "scene_num": scene,
        "date_id": date_id,
        "race_date": app.race_date_for(date_id),
        "sealed": True,
        "locked": bool(board and board.stat_boards_locked),
        "scoring_version": None if board is None else board.scoring_version,
        "anchor": None if board is None else board.anchor,
        "post_time": None if board is None else board.post_time,
        "labels": [frame.label for frame in frames] or list(CHECKPOINT_LABELS),
        "nodes": nodes,
        "live": live,
        "boards": boards,
        "weights": dict(consensus.get("weights") or WEIGHTS),
        "hint_zh": (
            "總覽列出綜合指數、區間資金指數、落飛指數、位置追趕指數、累計名次指數、突發流入指數的臨場前 6 名馬號和即時名次變動。"
            "臨場顯示最新值。封盤前 T-N 距最新快照 N 分鐘，封盤後固定為封盤前 N 分鐘。檢查點分數和名次由該節點時間之前的快照重算後保存。"
            "檢查點變動相對上一檢查點。即時名次變動相對上一幀計分。"
            "封盤後節點鎖定。綜合指數的檢查點用該節點已存的區間排名和累計資金名次。"
        ),
    }


def stats_payload(
    app: "AppState",
    *,
    scene: int,
    date_id: int | None = None,
) -> dict[str, Any]:
    """Live board values plus stored checkpoint score/rank/change."""
    resolved = request_date_id(app, date_id)
    if resolved is not None and app.store.scene_is_sealed(scene, resolved):
        return _sealed_stats_payload(app, scene=scene, date_id=resolved)
    snaps = app.store.load_scene(scene, date_id=resolved)
    if resolved is None and snaps and snaps[-1].date_id is not None:
        resolved = snaps[-1].date_id
        snaps = [s for s in snaps if s.date_id == resolved]
        if app.store.scene_is_sealed(scene, resolved):
            return _sealed_stats_payload(app, scene=scene, date_id=resolved)
    board = ensure_checkpoints_for_scene(
        app.store,
        app.checkpoints,
        scene,
        date_id=resolved,
        late_window_sec=app.late_window_sec,
        min_abs_delta_i=0.0,
    )
    interval = leaderboard_payload(
        app.store,
        scene=scene,
        window=0.0,
        min_delta_i=app.min_delta_i,
        min_delta_p=app.min_delta_p,
        date_id=resolved,
    )
    live = live_stat_boards(
        snaps,
        interval_rows=interval.get("leaderboard") or [],
        cumulative_rows=_cumulative_rows_for(board),
    )
    # Live 綜合指數 keeps the same live interval rank as the 臨場 page.
    consensus = consensus_payload(app, scene=scene, date_id=resolved)
    live["consensus"] = {
        "horses": list(consensus.get("horses") or []),
        "weights": dict(consensus.get("weights") or {}),
        "empty": bool(consensus.get("empty")),
    }
    live["latest_interval"] = interval_stat_rows(interval.get("leaderboard") or [])
    prev_snaps = previous_live_snapshots(snaps)
    previous_live = None
    if len(prev_snaps) >= 2:
        prev_board = build_live_leaderboard(
            prev_snaps,
            min_abs_delta_i=app.min_delta_i,
            min_delta_p=app.min_delta_p,
        )
        prev_interval_rows = (
            [] if prev_board is None else list(prev_board.to_dict().get("leaderboard") or [])
        )
        prev_cum = _cumulative_rows_before(
            board, prev_snaps[-1].fetched_at
        )
        previous_live = live_stat_boards(
            prev_snaps,
            interval_rows=prev_interval_rows,
            cumulative_rows=prev_cum,
        )
        prev_consensus = consensus_from_boards(
            interval_rows=prev_interval_rows,
            rank_point_rows=previous_live.get("rank_points") or [],
            shorten_rows=previous_live.get("odds_shorten") or [],
            gap_rows=previous_live.get("pla_catchup") or [],
            cumulative_rows=prev_cum,
            sudden_rows=previous_live.get("burst_count") or [],
        )
        previous_live["consensus"] = {
            "horses": list(prev_consensus.get("horses") or []),
            "weights": dict(prev_consensus.get("weights") or {}),
            "empty": bool(prev_consensus.get("empty")),
        }
        previous_live["latest_interval"] = interval_stat_rows(prev_interval_rows)
    frames = list(board.frames) if board is not None else []
    nodes = []
    sealed_now = bool(board and board.sealed) or resolve_seal(snaps).sealed
    for frame in frames:
        reached = _checkpoint_reached(frame.label, snaps, sealed=sealed_now)
        nodes.append(
            {
                "label": frame.label,
                "label_zh": checkpoint_label_zh(frame.label),
                "t": frame.t,
                "target_t": frame.target_t,
                "reached": reached,
                "fixed": bool(board and board.stat_boards_locked),
                "locked": bool(board and board.stat_boards_locked),
                "lag_sec": frame.lag_sec,
                "stale_sample": "stale_sample" in frame.flags,
                "lag_zh": (
                    f"快照落後 {round(frame.lag_sec)} 秒"
                    if "stale_sample" in frame.flags and frame.lag_sec is not None
                    else None
                ),
            }
        )
    boards = {}
    for board_id in (
        "consensus",
        "latest_interval",
        "odds_shorten",
        "pla_catchup",
        "rank_points",
        "burst_count",
    ):
        boards[board_id] = build_board_timeline(
            live_boards=live,
            frames=frames,
            board_id=board_id,
            previous_live_boards=previous_live,
        )
    sealed = sealed_now
    return {
        "scene_num": scene,
        "date_id": resolved,
        "race_date": app.race_date_for(resolved),
        "sealed": sealed,
        "locked": bool(board and board.stat_boards_locked),
        "scoring_version": None if board is None else board.scoring_version,
        "anchor": None if board is None else board.anchor,
        "post_time": None if board is None else board.post_time,
        "labels": [frame.label for frame in frames] or list(CHECKPOINT_LABELS),
        "nodes": nodes,
        "live": live,
        "boards": boards,
        "weights": dict((consensus.get("weights") or {})),
        "hint_zh": (
            "總覽列出綜合指數、區間資金指數、落飛指數、位置追趕指數、累計名次指數、突發流入指數的臨場前 6 名馬號和即時名次變動。"
            "臨場顯示最新值。封盤前 T-N 距最新快照 N 分鐘，封盤後固定為封盤前 N 分鐘。檢查點分數和名次由該節點時間之前的快照重算後保存。"
            "檢查點變動相對上一檢查點。即時名次變動相對上一幀計分。"
            "封盤後節點鎖定。綜合指數的檢查點用該節點已存的區間排名和累計資金名次。"
        ),
    }


class AppState:
    def __init__(
        self,
        *,
        store_path: str,
        scenes: list[int],
        default_scene: int,
        window: float,
        base_url: str,
        enable_poller: bool,
        min_interval: float,
        min_delta_i: float = 100.0,
        min_delta_p: float = 100.0,
        default_refresh_mode: str = "auto",
        curve_dir: str | None = None,
        checkpoint_dir: str | None = None,
        candle_dir: str | None = None,
        results_dir: str | None = None,
        returns_dir: str | None = None,
        checkpoint_returns_dir: str | None = None,
        fetch_hkjc_results: bool = True,
        late_window_sec: float = DEFAULT_LATE_WINDOW_SEC,
        curve_max_points: int = DEFAULT_MAX_POINTS,
        curve_top_n: int = DEFAULT_TOP_HORSES,
        prune_raw_when_sealed: bool = False,
        retention_race_days: int = DEFAULT_RETENTION_RACE_DAYS,
        api_key: str | None = None,
    ) -> None:
        self.store = JsonlSnapshotStore(store_path)
        self.curves = CurveSeriesStore(curve_dir or _default_curve_dir(store_path))
        self.checkpoints = CheckpointBoardStore(
            checkpoint_dir or _default_checkpoint_dir(store_path)
        )
        self.candles = CandleStore(candle_dir or default_candle_dir(store_path))
        self.results = ResultStore(results_dir or default_results_dir(store_path))
        self.returns = ReturnStore(returns_dir or default_returns_dir(store_path))
        returns_root = Path(returns_dir or default_returns_dir(store_path))
        self.checkpoint_returns = ReturnStore(
            checkpoint_returns_dir or (returns_root / "checkpoints")
        )
        self._race_date_cache: dict[str, tuple[tuple[str, int, int], str | None, bool]] = {}
        self.fetch_hkjc_results = bool(fetch_hkjc_results)
        self.scenes = scenes
        self.default_scene = default_scene
        self.window = window
        self.base_url = base_url
        self.min_delta_i = min_delta_i
        self.min_delta_p = min_delta_p
        self.default_refresh_mode = default_refresh_mode
        self.late_window_sec = late_window_sec
        self.curve_max_points = curve_max_points
        self.curve_top_n = curve_top_n
        self.prune_raw_when_sealed = prune_raw_when_sealed
        self.retention_race_days = retention_race_days
        # None / empty → v1 auth disabled; set via CASHFLOW_API_KEY
        self.api_key = (api_key.strip() if api_key else None) or None
        self.ops = OpsEventLog()
        self.client = J18Client(base_url=base_url)
        self.monitor_cache = ReportCache()
        self.poller = MonitoredPoller(
            self.client,
            self.store,
            PollerConfig(
                scenes=scenes,
                store_path=store_path,
                global_min_interval=min_interval,
                curve_dir=str(self.curves.directory),
                retention_race_days=retention_race_days,
                detach_slow_scenes=True,
            ),
            ops=self.ops,
        )
        self.poller_thread: threading.Thread | None = None
        self.poller_running = False
        self._stop = threading.Event()
        self.finalize_thread: threading.Thread | None = None
        self._finalized_days: set[int] = set()
        self.fund_frames: FundFrames | None = None
        self.responses = ResponseCache()
        self.index_rates = ResponseCache(size=1)
        self._last_scenes: dict[int, tuple[Any, int | None]] = {}
        self._finalize_started = False
        self.last_retention: dict[str, Any] = self.run_retention()
        persist_sealed_display(
            self.store,
            self.checkpoints,
            self.candles,
            late_window_sec=self.late_window_sec,
        )
        if enable_poller:
            self.start_poller()

    def run_retention(self) -> dict[str, Any]:
        report = apply_retention(
            self.store,
            curve_dir=self.curves.directory,
            keep_race_days=self.retention_race_days,
        )
        for did, error in report.archive_errors.items():
            self.ops.record("archive_fail", error, date_id=did)
        self.last_retention = report.to_dict()
        return self.last_retention

    def _stored_race_date(self, source: ResultStore, date_id: int) -> tuple[str | None, bool]:
        """Stored race_date and whether that record holds settled results."""
        path = source.path_for(date_id)
        try:
            st = path.stat()
        except OSError:
            return None, False
        key = (str(path), st.st_mtime_ns, st.st_size)
        cached = self._race_date_cache.get(str(path))
        if cached is not None and cached[0] == key:
            return cached[1], cached[2]
        data = source.load(date_id) or {}
        value = hkt_date(data.get("race_date"))
        nodes = data.get("checkpoints")
        records = [data, *(nodes.values() if isinstance(nodes, dict) else ())]
        settled = any(
            isinstance(rec, dict)
            and (rec.get("status") == "ok" or int(rec.get("settled_races") or 0) > 0)
            for rec in records
        )
        self._race_date_cache[str(path)] = (key, value, settled)
        return value, settled

    def race_date_for(self, date_id: int | None) -> str | None:
        """Race date of one meeting, or None when no reliable date is known."""
        if date_id is None:
            return None
        did = int(date_id)
        if self.poller.date_id == did:
            live = self.poller.meeting_race_date()
            if live:
                return live
        from_snaps = self.store.race_date_for(did)
        if from_snaps:
            return from_snaps
        has_snaps = self.store.has_date(did)
        for source in (self.results, self.returns, self.checkpoint_returns):
            stored, settled = self._stored_race_date(source, did)
            # An unsettled record written before race day can hold the day before.
            if stored and (settled or not has_snaps):
                return stored
        if has_snaps:
            return None
        for d, scene in self.checkpoints.list_scenes():
            if d == did:
                board = self.checkpoints.load(scene, date_id=did)
                if board is not None and (board.sealed or board.anchor in {"sealed", "provided"}):
                    day = hkt_date(board.post_time)
                    if day:
                        return day
        for d, scene in self.curves.list_scenes():
            if d == did:
                series = self.curves.load(scene, date_id=did)
                if series is not None and series.sealed:
                    day = hkt_date(series.window_end)
                    if day:
                        return day
        return None

    def history_payload(self) -> dict[str, Any]:
        payload = history_days_payload(
            self.store,
            curve_index=self.curves.list_scenes(),
            checkpoint_index=self.checkpoints.list_scenes(),
            keep_race_days=self.retention_race_days,
        )
        for day in payload["days"]:
            day["race_date"] = self.race_date_for(day["date_id"])
            for scene in day.get("scenes") or []:
                snaps = self.store.load_scene(int(scene["scene_num"]), date_id=int(day["date_id"]))
                scene["race_card"] = race_card_fields(
                    str(self.store.path),
                    date_id=int(day["date_id"]),
                    scene=int(scene["scene_num"]),
                    snaps=snaps,
                    status="封盤" if scene.get("sealed") else None,
                )
        working_ids = {int(x) for x in payload.get("date_ids") or []}
        checkpoint_keys = {
            (int(did), int(scene))
            for did, scene in self.checkpoints.list_scenes()
            if did is not None
        }
        archived = archived_history_days(
            self.store,
            exclude_date_ids=working_ids,
            checkpoint_index=checkpoint_keys,
        )
        for day in archived:
            day["race_date"] = self.race_date_for(day["date_id"])
        payload["archived_days"] = archived
        payload["archived_date_ids"] = [day["date_id"] for day in archived]
        return payload

    def fetch_monitor_payload(self, date_id: int | None = None) -> dict[str, Any]:
        log_ = self.poller.fetch_log
        days = sorted(set(self.store.date_ids()) | set(log_.days()), reverse=True)
        listing = [{"date_id": d, "race_date": self.race_date_for(d)} for d in days]
        if date_id is None:
            date_id = days[0] if days else None
        if date_id is None:
            return {"days": [], "date_id": None, "scenes": []}
        live = bool(self.poller_running and self.poller.meeting_active and self.poller.date_id == date_id)
        report = self.monitor_cache.get(
            (date_id, live),
            lambda: build_report(self.store, self.poller.combos, self.results, log_, date_id, live=live),
        )
        return {**report, "days": listing}

    def data_delay_payload(self, scene: int) -> dict[str, Any]:
        if not self.poller_running or self.poller.date_id is None:
            return {"scene_num": scene, "delayed": False}
        snaps = self.store.load_scene(scene, date_id=self.poller.date_id)
        return self.poller.delay_status(scene, snaps[-1] if snaps else None)

    def ops_payload(self, *, date_id: int | None = None) -> dict[str, Any]:
        payload = ops_status_payload(
            event_log=self.ops,
            store=self.store,
            meeting_active=self.poller.meeting_active,
            running_status=self.poller.running_status,
            poller_running=self.poller_running,
            retention=self.last_retention,
            date_id=date_id,
        )
        meeting = date_id if date_id is not None else live_meeting_date_id(self)
        payload["date_id"] = meeting
        payload["race_date"] = self.race_date_for(meeting)
        dates: dict[int, str | None] = {}
        for gap in payload["gaps"]:
            did = gap.get("date_id")
            if did is None:
                gap["race_date"] = None
                continue
            if did not in dates:
                dates[did] = self.race_date_for(did)
            gap["race_date"] = dates[did]
        return payload

    def curve_payload(
        self, scene: int, *, date_id: int | None = None
    ) -> dict[str, Any]:
        date_id = request_date_id(self, date_id)
        # Persist checkpoints before optional raw prune (same seal path as curves)
        ensure_checkpoints_for_scene(
            self.store,
            self.checkpoints,
            scene,
            date_id=date_id,
            late_window_sec=self.late_window_sec,
            min_abs_delta_i=min(self.min_delta_i, 1.0),
        )
        series = ensure_curve_for_scene(
            self.store,
            self.curves,
            scene,
            date_id=date_id,
            late_window_sec=self.late_window_sec,
            max_points=self.curve_max_points,
            top_n=self.curve_top_n,
            prune_raw_when_sealed=self.prune_raw_when_sealed,
        )
        if series is None:
            return {
                "scene_num": scene,
                "date_id": date_id,
                "series": None,
                "error": None,
                "message": "need ≥2 snapshots in late window (or persisted curve)",
            }
        return {
            "scene_num": scene,
            "date_id": series.date_id if date_id is None else date_id,
            "series": series.to_dict(),
        }

    def results_payload(self, scene: int, *, date_id: int | None = None) -> dict[str, Any]:
        """Stored official finishing order of one race. Reads only."""
        date_id = request_date_id(self, date_id)
        meeting = (self.results.load(date_id) if date_id is not None else None) or {}
        race = (meeting.get("races") or {}).get(str(scene)) or {}
        runners = race.get("runners") or []
        finish = [
            {"horse": str(r.get("horse")), "place_zh": str(r.get("place_zh") or "")}
            for r in runners
        ] or [
            {"horse": str(f.get("horse")), "place_zh": str(f.get("place_zh") or f.get("place") or "")}
            for f in race.get("finish") or []
        ]
        snaps = self.store.load_scene(scene, date_id=date_id) if runners else []
        check = incomplete_odds(seal_win_odds(snaps), race) if snaps and resolve_seal(snaps).sealed else None
        return {
            "date_id": date_id,
            "scene_num": scene,
            "finish": finish,
        "places": {
            str(r.get("horse") or "").strip(): finish_place(r.get("place_zh") or r.get("place"))
            for r in runners or race.get("finish") or []
            if str(r.get("horse") or "").strip()
            and finish_place(r.get("place_zh") or r.get("place")) is not None
        },
            "complete": bool(runners),
            "withdrawn": list(race.get("withdrawn") or []),
            "incomplete": bool(check and check["incomplete"]),
        }

    def checkpoint_payload(
        self, scene: int, *, date_id: int | None = None
    ) -> dict[str, Any]:
        date_id = request_date_id(self, date_id)
        if date_id is not None and not self.store.has_date(int(date_id)):
            return self._archived_checkpoint_payload(scene, int(date_id))
        if date_id is not None and self.store.scene_is_sealed(scene, date_id):
            board = self.checkpoints.load(scene, date_id=date_id)
            if board is None or not board.sealed:
                return {
                    "scene_num": scene,
                    "date_id": date_id,
                    "board": None,
                    "message": "已封盤，等待已存檢查點",
                }
            return {
                "scene_num": scene,
                "date_id": date_id,
                "board": board.to_dict(),
            }
        board = ensure_checkpoints_for_scene(
            self.store,
            self.checkpoints,
            scene,
            date_id=date_id,
            late_window_sec=self.late_window_sec,
            min_abs_delta_i=min(self.min_delta_i, 1.0),
        )
        if board is None:
            return {
                "scene_num": scene,
                "date_id": date_id,
                "board": None,
                "message": "need ≥2 snapshots (or persisted checkpoints)",
            }
        return {
            "scene_num": scene,
            "date_id": board.date_id if date_id is None else date_id,
            "board": board.to_dict(),
        }

    def _archived_checkpoint_payload(self, scene: int, date_id: int) -> dict[str, Any]:
        """History nodes for a day whose working snapshots were compressed."""
        stored = self.checkpoints.load(scene, date_id=date_id)
        snaps, source, error = history_scene_snapshots(self.store, scene, date_id)
        if source == "archive" and len(snaps) >= 2:
            board = self.checkpoints.upsert_from_snapshots(
                snaps,
                late_window_sec=self.late_window_sec,
                top_n=0,
                min_abs_delta_i=0.0,
            )
            if board is not None:
                return {
                    "scene_num": scene,
                    "date_id": date_id,
                    "board": board.to_dict(),
                    "source": "archive",
                }
        if stored is not None and stored.frames:
            return {
                "scene_num": scene,
                "date_id": date_id,
                "board": stored.to_dict(),
            }
        message = error or "這個賽日沒有已壓縮快照，不能顯示這項資料。"
        return {
            "scene_num": scene,
            "date_id": date_id,
            "board": None,
            "message": message,
            "message_zh": message,
        }

    def replay_payload(
        self,
        scene: int,
        *,
        index: int | None = None,
        at: str | None = None,
        date_id: int | None = None,
        label: str | None = None,
    ) -> dict[str, Any]:
        date_id = request_date_id(self, date_id)
        cp = ensure_checkpoints_for_scene(
            self.store,
            self.checkpoints,
            scene,
            date_id=date_id,
            late_window_sec=self.late_window_sec,
            min_abs_delta_i=0.0,
        )
        if label:
            if cp is None:
                return {
                    "scene_num": scene,
                    "date_id": date_id,
                    "error": "no checkpoint nodes",
                }
            frame = None
            for fr in cp.frames:
                if fr.label == label:
                    frame = fr
                    break
            if frame is None:
                return {
                    "scene_num": scene,
                    "date_id": date_id,
                    "error": f"unknown checkpoint label: {label}",
                }
            labels = [f.label for f in cp.frames]
            return {
                "scene_num": scene,
                "date_id": cp.date_id if date_id is None else date_id,
                "sealed": cp.sealed,
                "replay_kind": "checkpoint_node",
                "label": frame.label,
                "index": labels.index(frame.label),
                "t": frame.t,
                "interval_from": frame.interval_from,
                "rank_basis": "interval_delta_win_plus_delta_pla",
                "leaderboard": [h.to_dict() for h in frame.leaderboard],
                "frame": frame.to_dict(),
                "rank_curve": cp.to_dict().get("rank_curve"),
                "checkpoints": {
                    "labels": labels,
                    "latest_label": cp.latest_label,
                    "frames": [f.to_dict() for f in cp.frames],
                    "post_time": cp.post_time,
                    "rank_curve": cp.to_dict().get("rank_curve"),
                },
            }
        series = ensure_curve_for_scene(
            self.store,
            self.curves,
            scene,
            date_id=date_id,
            late_window_sec=self.late_window_sec,
            max_points=self.curve_max_points,
            top_n=self.curve_top_n,
            prune_raw_when_sealed=False,
        )
        if series is None:
            return {"scene_num": scene, "date_id": date_id, "error": "no curve series"}
        out = series_at(series, at=at, index=index)
        out["scene_num"] = scene
        out["date_id"] = series.date_id if date_id is None else date_id
        out["sealed"] = series.sealed
        # Attach matching checkpoint frames for sealed replay UI
        if cp is not None:
            board = cp.to_dict()
            out["checkpoints"] = {
                "labels": [f.label for f in cp.frames],
                "latest_label": cp.latest_label,
                "frames": board.get("frames"),
                "post_time": cp.post_time,
                "rank_curve": board.get("rank_curve"),
                "rank_basis": board.get("rank_basis"),
            }
        return out

    def start_poller(self) -> None:
        if self.poller_running:
            return
        self._stop.clear()
        self.poller_running = True

        def _run() -> None:
            log.info("background poller started scenes=%s", self.scenes)
            while not self._stop.is_set():
                try:
                    self.poller.poll_once()
                except Exception as exc:  # noqa: BLE001
                    log.exception("background poll failed")
                    self.ops.record(
                        "poll_cycle_fail",
                        str(exc),
                        date_id=self.poller.date_id,
                    )
                    self.ops.mark_poll(ok=False)
                # Honor minutes-to-post / off-meeting sleep from poller.
                self._stop.wait(self.poller.next_sleep_seconds())
            self.poller_running = False
            log.info("background poller stopped")

        self.poller_thread = threading.Thread(target=_run, name="cashflow-poller", daemon=True)
        self.poller_thread.start()
        if self.finalize_thread is None or not self.finalize_thread.is_alive():
            self.finalize_thread = threading.Thread(
                target=self._run_finalizer, name="cashflow-finalize", daemon=True
            )
            self.finalize_thread.start()

    def finalize_days(self) -> list[int]:
        """Finalize finished race days; the live meeting waits until it ends."""
        persist_sealed_display(
            self.store,
            self.checkpoints,
            self.candles,
            late_window_sec=self.late_window_sec,
        )
        live = self.poller.date_id if self.poller.meeting_active else None
        if self.poller.meeting_active and live is None:
            live = self.store.latest_date_id()
        return finalize_pending_days(
            self.store,
            self.checkpoints,
            self.results,
            self.returns,
            self.checkpoint_returns,
            skip_date_id=live,
            done=self._finalized_days,
            fetch=self.fetch_hkjc_results,
            late_window_sec=self.late_window_sec,
            on_error=lambda did, exc: self.ops.record("finalize_fail", str(exc), date_id=did),
        )

    def _run_finalizer(self) -> None:
        while not self._stop.wait(60.0 if not self._finalize_started else FINALIZE_INTERVAL_SEC):
            self._finalize_started = True
            try:
                self.finalize_days()
            except Exception as exc:  # noqa: BLE001
                log.exception("background finalize failed")
                self.ops.record("finalize_fail", str(exc))

    def start_fund_frames(self) -> None:
        """Precompute sealed races' funds-table frames in the background."""
        if self.fund_frames is not None:
            return

        def live_meeting() -> tuple[bool, int | None]:
            if not self.poller_running or not self.poller.meeting_active:
                return False, None
            return True, live_meeting_date_id(self)

        self.fund_frames = FundFrames(self.store, live_meeting=live_meeting)
        self.attach_history_views()
        self.fund_frames.start()

        def warm() -> None:
            try:
                self.history_body()
                self.returns_body(
                    pool="WIN", date_id=None, date_from=None, date_to=None,
                    checkpoint=None, current_only=False, exclude_incomplete=False,
                )
            except Exception:  # noqa: BLE001
                log.exception("history warm-up failed")

        threading.Thread(target=warm, name="cashflow-history-warm", daemon=True).start()

    def attach_history_views(self) -> None:
        if self.fund_frames is not None and self.fund_frames.views is None:
            self.fund_frames.views = HistoryViews(
                self.fund_frames, self, self._last_scene_of
            )

    def _last_scene_of(self, date_id: int) -> int | None:
        stamp = (file_stamp(self.store.path), self.poller.date_id, self.poller.scene_count)
        hit = self._last_scenes.get(date_id)
        if hit is None or hit[0] != stamp:
            hit = self._last_scenes[date_id] = (stamp, money_list_last_scene(self, date_id))
        return hit[1]

    def _data_stamp(self, *dirs: Path) -> tuple[Any, ...]:
        from .retention import default_archive_dir

        archive = default_archive_dir(self.store.path)
        archived = tuple(sorted(p.name for p in archive.iterdir())) if archive.is_dir() else ()
        return (
            file_stamp(self.store.path), archived, self.poller.date_id,
            self.poller.meeting_race_date() if self.poller.date_id is not None else None,
            *(dir_stamp(d) for d in dirs),
        )

    def history_body(self) -> bytes:
        stamp = self._data_stamp(
            self.curves.directory, self.checkpoints.directory, self.results.directory,
            self.returns.directory, self.checkpoint_returns.directory,
            default_form_dir(str(self.store.path)),
        )
        return self.responses.get("history", stamp, self.history_payload)

    def returns_body(self, **query: Any) -> bytes:
        def build() -> dict[str, Any]:
            payload = evaluate_hypothetical_returns(
                self.store, self.results, self.returns, fetch=False, force_fetch=False,
                checkpoint_returns=self.checkpoint_returns, checkpoints=self.checkpoints, **query,
            )
            ids = {
                row.get("date_id")
                for key in ("meetings", "unsettled", "incomplete")
                for row in payload.get(key) or []
                if row.get("date_id") is not None
            }
            payload["race_dates"] = {str(did): self.race_date_for(did) for did in sorted(ids)}
            return payload

        stamp = self._data_stamp(
            self.results.directory, self.returns.directory,
            self.checkpoint_returns.directory, self.checkpoints.directory,
        )
        return self.responses.get(("returns", tuple(sorted(query.items()))), stamp, build)

    def index_rates_body(self) -> bytes:
        # Only stored results and checkpoint returns matter; new snapshots keep the cache.
        stamp = (dir_stamp(self.results.directory), dir_stamp(self.checkpoint_returns.directory))
        return self.index_rates.get(
            "index-rates", stamp, lambda: build_index_rates(self.results, self.checkpoint_returns),
        )

    def stop_poller(self) -> None:
        self._stop.set()
        if self.fund_frames is not None:
            self.fund_frames.stop()


def make_handler(state: AppState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            log.info("%s - %s", self.address_string(), fmt % args)

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if code == 200 and len(raw) > 4096 and self._gzip_ok() and not self.path.startswith("/api/v1/"):
                self._send_gzip(gzip.compress(raw, 5))
                return
            self._send(code, raw, "application/json; charset=utf-8")

        def _gzip_ok(self) -> bool:
            return "gzip" in (self.headers.get("Accept-Encoding") or "")

        def _send_gzip(self, body: bytes) -> None:
            if not self._gzip_ok():
                self._send(200, gzip.decompress(body), "application/json; charset=utf-8")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _history_view(self, path: str, qs: dict[str, list[str]]) -> bool:
            """Answer a history request from its precomputed snapshot."""
            views = getattr(state.fund_frames, "views", None)
            name = path[5:]
            if views is None or name not in HISTORY_VIEWS or not qs.get("date_id") or qs.get("at"):
                return False
            try:
                scene = int((qs.get("scene") or [state.default_scene])[0])
                date_id = self._optional_date_id(qs)
            except (TypeError, ValueError):
                return False
            try:
                body = views.get(name, scene, date_id)
            except Exception:  # noqa: BLE001
                log.exception("history view lookup failed")
                return False
            if body is None:
                return False
            self._send_gzip(body)
            return True

        def _v1_authorized(self, qs: dict[str, list[str]]) -> bool:
            """Gate /api/v1/* when AppState.api_key is set. UI /api/* stays open."""
            ok, err = check_api_key(self.headers, qs, expected=state.api_key)
            if ok:
                return True
            self._json(401, {"error": err or "unauthorized", "api_version": API_VERSION})
            return False

        def _optional_date_id(self, qs: dict[str, list[str]]) -> int | None:
            raw = (qs.get("date_id") or [None])[0]
            if raw is None or raw == "":
                return None
            return int(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                self._send(200, PAGE_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/health":
                self._json(200, {"ok": True})
                return

            # --- Stable J18 pull API (v1) ---
            if path == "/api/v1/health":
                # Liveness always open so probes work without the key
                self._json(
                    200,
                    {
                        "ok": True,
                        "api_version": API_VERSION,
                        "auth_required": bool(state.api_key),
                    },
                )
                return
            if path.startswith("/api/v1/"):
                if not self._v1_authorized(qs):
                    return
                if path == "/api/v1/meeting":
                    self._json(200, meeting_payload(state))
                    return
                if path == "/api/v1/scenes":
                    self._json(200, scenes_payload(state))
                    return
                if path == "/api/v1/history":
                    self._json(200, wrap_history(state.history_payload()))
                    return
                if path == "/api/v1/ops":
                    try:
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid date_id", "api_version": API_VERSION})
                        return
                    self._json(200, wrap_ops(state.ops_payload(date_id=date_id)))
                    return
                if path == "/api/v1/leaderboard":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        window = float((qs.get("window") or [state.window])[0])
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/window", "api_version": API_VERSION})
                        return
                    raw = _leaderboard_for(state, scene=scene, window=window)
                    self._json(200, wrap_leaderboard(raw, scene=scene, window=window))
                    return
                if path == "/api/v1/curves":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    self._json(200, wrap_curves(state.curve_payload(scene, date_id=date_id)))
                    return
                if path == "/api/v1/checkpoints":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    label = (qs.get("label") or [None])[0]
                    self._json(
                        200,
                        wrap_checkpoints(
                            state.checkpoint_payload(scene, date_id=date_id),
                            label=label,
                        ),
                    )
                    return
                if path == "/api/v1/index-step":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    at = (qs.get("at") or [None])[0]
                    self._json(
                        200,
                        wrap_fund(
                            index_step_payload(
                                state.store,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                                at=str(at) if at else None,
                            )
                        ),
                    )
                    return
                if path == "/api/v1/pool-index":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    self._json(
                        200,
                        wrap_fund(
                            pool_index_payload(
                                state.store,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                            )
                        ),
                    )
                    return
                if path in {"/api/v1/fund-frames", "/api/v1/index-frames"}:
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    body = None
                    if state.fund_frames is not None:
                        try:
                            body = state.fund_frames.get(
                                scene,
                                request_date_id(state, date_id),
                                index=path == "/api/v1/index-frames",
                            )
                        except Exception:  # noqa: BLE001
                            log.exception("fund frames lookup failed")
                    if body is None:
                        self._json(200, {"api_version": API_VERSION, "ready": False, "pending": state.fund_frames is not None})
                        return
                    import gzip
                    payload = json.loads(gzip.decompress(body))
                    payload["api_version"] = API_VERSION
                    self._json(200, payload)
                    return
                if path == "/api/v1/flow-trend":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    at = (qs.get("at") or [None])[0]
                    self._json(
                        200,
                        wrap_fund(
                            flow_trend_payload(
                                state.store,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                                at=str(at) if at else None,
                            )
                        ),
                    )
                    return
                if path == "/api/v1/fund-board":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    at = (qs.get("at") or [None])[0]
                    self._json(
                        200,
                        wrap_fund(
                            fund_board_payload(
                                state.store,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                                at=at,
                            )
                        ),
                    )
                    return
                if path == "/api/v1/fund-horse":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                        horse = str((qs.get("horse") or [""])[0])
                        if not horse:
                            raise ValueError("horse")
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/horse/date_id", "api_version": API_VERSION})
                        return
                    at = (qs.get("at") or [None])[0]
                    self._json(
                        200,
                        wrap_fund(
                            fund_horse_payload(
                                state.store,
                                scene=scene,
                                horse=horse,
                                date_id=request_date_id(state, date_id),
                                at=at,
                            )
                        ),
                    )
                    return
                if path == "/api/v1/money-list":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    self._json(
                        200,
                        wrap_money_list(
                            money_list_payload(
                                state.store,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                            )
                        ),
                    )
                    return
                if path == "/api/v1/rank-points":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    self._json(
                        200,
                        wrap_rank_points(
                            rank_points_payload(
                                state.store,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                            )
                        ),
                    )
                    return
                if path == "/api/v1/index-boards":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    self._json(
                        200,
                        wrap_index_boards(
                            index_boards_payload(
                                state.store,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                            )
                        ),
                    )
                    return
                if path == "/api/v1/consensus":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    self._json(
                        200,
                        wrap_consensus(
                            consensus_payload(
                                state,
                                scene=scene,
                                date_id=date_id,
                            )
                        ),
                    )
                    return
                if path == "/api/v1/candles":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    self._json(
                        200,
                        wrap_candles(
                            candles_payload(
                                state.candles,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                            )
                        ),
                    )
                    return
                if path == "/api/v1/anomalies":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    self._json(
                        200,
                        wrap_anomalies(
                            anomalies_payload(
                                state.store,
                                scene=scene,
                                date_id=request_date_id(state, date_id),
                            )
                        ),
                    )
                    return
                if path == "/api/v1/picks":
                    board = (qs.get("board") or [""])[0]
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene", "api_version": API_VERSION})
                        return
                    if board not in PICK_BOARD_IDS:
                        self._json(400, {"error": "invalid board", "api_version": API_VERSION})
                        return
                    self._json(200, picks_payload(state, scene=scene, board=board))
                    return
                if path == "/api/v1/live-picks":
                    board = (qs.get("board") or [""])[0]
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene", "api_version": API_VERSION})
                        return
                    if board not in LIVE_PICK_BOARD_IDS:
                        self._json(400, {"error": "invalid board", "api_version": API_VERSION})
                        return
                    self._json(200, live_picks_payload(state, scene=scene, board=board))
                    return
                if path == "/api/v1/replay":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                        date_id = self._optional_date_id(qs)
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene/date_id", "api_version": API_VERSION})
                        return
                    index = None
                    if qs.get("index"):
                        try:
                            index = int(qs["index"][0])
                        except (TypeError, ValueError):
                            self._json(400, {"error": "invalid index", "api_version": API_VERSION})
                            return
                    at = (qs.get("at") or [None])[0]
                    label = (qs.get("label") or [None])[0]
                    payload = wrap_replay(
                        state.replay_payload(
                            scene, index=index, at=at, date_id=date_id, label=label
                        )
                    )
                    code = 404 if payload.get("error") else 200
                    self._json(code, payload)
                    return
                self._json(404, {"error": "not found", "api_version": API_VERSION})
                return

            # --- UI-facing routes (no API-key gate) ---
            if path == "/api/config":
                self._json(
                    200,
                    {
                        "scenes": state.scenes,
                        "default_scene": state.default_scene,
                        "default_window": state.window,
                        "default_refresh_mode": state.default_refresh_mode,
                        "poller_running": state.poller_running,
                        "store": str(state.store.path),
                        "curve_dir": str(state.curves.directory),
                        "checkpoint_dir": str(state.checkpoints.directory),
                        "late_window_sec": state.late_window_sec,
                        "retention_race_days": state.retention_race_days,
                        "api_version": API_VERSION,
                        "auth_required": bool(state.api_key),
                        "refresh_presets": {
                            "auto": "minutes-to-post cadence; off-day Live off",
                            "8": "臨場 8s",
                            "20": "一般 20s",
                            "off": "Off",
                        },
                        "meeting_active": state.poller.meeting_active,
                        "running_status": state.poller.running_status,
                    },
                )
                return
            if path == "/api/leaderboard":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    window = float((qs.get("window") or [state.window])[0])
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/window"})
                    return
                self._json(200, _leaderboard_for(state, scene=scene, window=window))
                return
            if self._history_view(path, qs):
                return
            if path == "/api/curves":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                self._json(200, state.curve_payload(scene, date_id=date_id))
                return
            if path == "/api/results":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                self._json(200, state.results_payload(scene, date_id=date_id))
                return
            if path == "/api/candles":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                resolved = request_date_id(state, date_id)
                build = lambda: candles_payload(  # noqa: E731
                    state.candles, scene=scene, date_id=resolved, store=state.store,
                )
                stamp = file_stamp(state.candles._path(scene, resolved)) if resolved is not None else None
                if stamp is not None and state.store.has_date(int(resolved)):
                    self._send_gzip(state.responses.get(("candles", resolved, scene), stamp, build))
                else:
                    self._json(200, build())
                return
            if path == "/api/checkpoints":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                self._json(200, state.checkpoint_payload(scene, date_id=date_id))
                return
            if path == "/api/anomalies":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                self._json(
                    200,
                    anomalies_payload(
                        state.store, scene=scene, date_id=request_date_id(state, date_id)
                    ),
                )
                return
            if path == "/api/index-boards":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                self._json(
                    200,
                    index_boards_payload(
                        state.store, scene=scene, date_id=request_date_id(state, date_id)
                    ),
                )
                return
            if path == "/api/consensus":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                self._json(200, consensus_payload(state, scene=scene, date_id=date_id))
                return
            if path == "/api/money-list":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                resolved_date = request_date_id(state, date_id)
                self._json(200, money_list_payload(
                    state.store,
                    scene=scene,
                    date_id=resolved_date,
                    last_scene=money_list_last_scene(state, resolved_date),
                ))
                return
            if path == "/api/fund-board":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                at = (qs.get("at") or [None])[0]
                self._json(200, fund_board_payload(
                    state.store,
                    scene=scene,
                    date_id=request_date_id(state, date_id),
                    at=str(at) if at else None,
                ))
                return
            if path == "/api/flow-trend":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                at = (qs.get("at") or [None])[0]
                self._json(200, flow_trend_payload(
                    state.store, scene=scene, date_id=request_date_id(state, date_id), at=str(at) if at else None,
                ))
                return
            if path == "/api/index-step":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                at = (qs.get("at") or [None])[0]
                self._json(200, index_step_payload(
                    state.store, scene=scene, date_id=request_date_id(state, date_id), at=str(at) if at else None,
                ))
                return
            if path in {"/api/fund-frames", "/api/index-frames"}:
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                body = None
                if state.fund_frames is not None:
                    try:
                        body = state.fund_frames.get(
                            scene, request_date_id(state, date_id), index=path == "/api/index-frames"
                        )
                    except Exception:  # noqa: BLE001
                        log.exception("fund frames lookup failed")
                if body is None:
                    self._json(200, {"ready": False, "pending": state.fund_frames is not None})
                    return
                self._send_gzip(body)
                return
            if path == "/api/fund-horse":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    horse = str((qs.get("horse") or [""])[0]).strip()
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                if not horse:
                    self._json(400, {"error": "missing horse"})
                    return
                at = (qs.get("at") or [None])[0]
                self._json(200, fund_horse_payload(
                    state.store,
                    scene=scene,
                    horse=horse,
                    date_id=request_date_id(state, date_id),
                    at=str(at) if at else None,
                ))
                return
            if path == "/api/pool-index":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                self._json(
                    200,
                    pool_index_payload(
                        state.store, scene=scene, date_id=request_date_id(state, date_id)
                    ),
                )
                return
            if path == "/api/rank-points":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                self._json(
                    200,
                    rank_points_payload(
                        state.store, scene=scene, date_id=request_date_id(state, date_id)
                    ),
                )
                return
            if path == "/api/replay":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                index = None
                if qs.get("index"):
                    try:
                        index = int(qs["index"][0])
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid index"})
                        return
                at = (qs.get("at") or [None])[0]
                label = (qs.get("label") or [None])[0]
                payload = state.replay_payload(
                    scene, index=index, at=at, date_id=date_id, label=label
                )
                code = 404 if payload.get("error") else 200
                self._json(code, payload)
                return
            if path == "/api/scenes":
                self._json(200, scenes_status_payload(state))
                return
            if path == "/api/history":
                self._send_gzip(state.history_body())
                return
            if path == "/api/index-rates":
                self._send_gzip(state.index_rates_body())
                return
            if path == "/api/hypothetical-returns":
                pool = (qs.get("pool") or ["WIN"])[0]
                if pool not in POOLS:
                    self._json(400, {"error": "invalid pool"})
                    return
                try:
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid date_id"})
                    return
                date_from = (qs.get("from") or [None])[0]
                date_to = (qs.get("to") or [None])[0]
                checkpoint = (qs.get("checkpoint") or [None])[0]
                if checkpoint and normalize_checkpoint_label(checkpoint) is None:
                    self._json(400, {"error": "invalid checkpoint"})
                    return
                flag = lambda name: str((qs.get(name) or ["0"])[0]).strip().lower() in {"1", "true", "yes", "on"}  # noqa: E731
                self._send_gzip(state.returns_body(
                    pool=pool, date_id=date_id, date_from=date_from, date_to=date_to,
                    checkpoint=checkpoint, current_only=flag("current_only"),
                    exclude_incomplete=flag("exclude_incomplete"),
                ))
                return
            if path == "/api/stats":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                try:
                    self._json(200, stats_payload(state, scene=scene, date_id=date_id))
                except Exception:  # noqa: BLE001
                    log.exception("stats request failed scene=%s date_id=%s", scene, date_id)
                    self._json(500, {"error": "stats unavailable"})
                return
            if path == "/api/ops":
                try:
                    date_id = self._optional_date_id(qs)
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid date_id"})
                    return
                self._json(200, state.ops_payload(date_id=date_id))
                return
            if path in {"/api/fetch-monitor", "/api/data-delay"}:
                try:
                    date_id = self._optional_date_id(qs)
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene/date_id"})
                    return
                try:
                    body = (state.fetch_monitor_payload(date_id) if path == "/api/fetch-monitor"
                            else state.data_delay_payload(scene))
                except Exception:  # noqa: BLE001
                    log.exception("fetch monitor failed")
                    self._json(500, {"error": "monitor unavailable"})
                    return
                self._json(200, body)
                return
            if path == "/api/changelog":
                self._json(200, changelog_payload())
                return

            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if path != "/api/refresh":
                self._json(404, {"error": "not found"})
                return
            try:
                scene = int((qs.get("scene") or [state.default_scene])[0])
                window = float((qs.get("window") or [state.window])[0])
            except (TypeError, ValueError):
                self._json(400, {"error": "invalid scene/window"})
                return
            # If already sealed/finished from store, skip live hammer — soft success
            live_date = live_meeting_date_id(state)
            existing = state.store.load_scene(scene, date_id=live_date)
            if existing and resolve_seal(existing).sealed:
                payload = _leaderboard_for(state, scene=scene, window=window)
                payload["refreshed"] = None
                payload["skipped_live"] = True
                self._json(200, payload)
                return

            snap = None
            fetch_note = None
            try:
                snap = state.poller.refresh_scene(scene)
            except Exception as exc:  # noqa: BLE001
                fetch_note = str(exc)
                state.ops.record(
                    "refresh_fail",
                    fetch_note,
                    scene_num=scene,
                    date_id=state.poller.date_id,
                )
                snaps_now = state.store.load_scene(
                    scene, date_id=live_meeting_date_id(state)
                )
                if snaps_now and looks_sealed(snaps_now):
                    payload = _leaderboard_for(state, scene=scene, window=window)
                    payload["fetch_note"] = fetch_note
                    payload["skipped_live"] = True
                    self._json(200, payload)
                    return
                # Soft error: still return last store board if any
                if len(snaps_now) >= 1:
                    payload = _leaderboard_for(state, scene=scene, window=window)
                    payload["fetch_note"] = fetch_note
                    payload["message"] = payload.get("message") or (
                        "即時更新失敗，顯示最後快照"
                    )
                    self._json(200, payload)
                    return
                self._json(502, {"error": f"live refresh failed: {exc}"})
                return

            payload = _leaderboard_for(state, scene=scene, window=window)
            payload["refreshed"] = snap.to_dict() if snap else None
            if fetch_note:
                payload["fetch_note"] = fetch_note
            self._json(200, payload)

    return Handler


def build_state_from_env() -> AppState:
    scenes = _parse_scenes(os.environ.get("SCENES"))
    default_scene = int(os.environ.get("SCENE", scenes[0] if scenes else 1))
    if default_scene not in scenes:
        scenes = sorted(set(scenes) | {default_scene})
    refresh_mode = os.environ.get("REFRESH_MODE", "auto").strip().lower() or "auto"
    store_path = os.environ.get("STORE_PATH", "data/snapshots.jsonl")
    return AppState(
        store_path=store_path,
        scenes=scenes,
        default_scene=default_scene,
        window=float(os.environ.get("WINDOW_SECONDS", "0")),
        base_url=os.environ.get("BASE_URL", "https://api.j18.hk"),
        enable_poller=_env_bool("ENABLE_POLLER", False),
        min_interval=float(os.environ.get("MIN_INTERVAL", "2")),
        min_delta_i=float(os.environ.get("MIN_DELTA_I", "100")),
        min_delta_p=float(os.environ.get("MIN_DELTA_P", "100")),
        default_refresh_mode=refresh_mode,
        curve_dir=os.environ.get("CURVE_DIR") or _default_curve_dir(store_path),
        checkpoint_dir=os.environ.get("CHECKPOINT_DIR")
        or _default_checkpoint_dir(store_path),
        candle_dir=os.environ.get("CANDLE_DIR") or _default_candle_dir(store_path),
        results_dir=os.environ.get("RESULTS_DIR") or _default_results_dir(store_path),
        returns_dir=os.environ.get("RETURNS_DIR") or _default_returns_dir(store_path),
        fetch_hkjc_results=_env_bool("FETCH_HKJC_RESULTS", True),
        late_window_sec=float(
            os.environ.get("LATE_WINDOW_SEC", str(DEFAULT_LATE_WINDOW_SEC))
        ),
        curve_max_points=int(os.environ.get("CURVE_MAX_POINTS", str(DEFAULT_MAX_POINTS))),
        curve_top_n=int(os.environ.get("CURVE_TOP_N", str(DEFAULT_TOP_HORSES))),
        prune_raw_when_sealed=_env_bool("PRUNE_RAW_WHEN_SEALED", False),
        retention_race_days=int(
            os.environ.get(
                "RETENTION_RACE_DAYS", str(DEFAULT_RETENTION_RACE_DAYS)
            )
        ),
        api_key=os.environ.get("CASHFLOW_API_KEY"),
    )


def serve(
    host: str = "0.0.0.0",
    port: int | None = None,
    *,
    state: AppState | None = None,
) -> None:
    if port is None:
        port = int(os.environ.get("PORT", "8080"))
    app = state or build_state_from_env()
    Path(app.store.path).parent.mkdir(parents=True, exist_ok=True)
    if _env_bool("FUND_FRAMES", True):
        app.start_fund_frames()
    handler = make_handler(app)
    httpd = ThreadingHTTPServer((host, port), handler)
    log.info(
        "cashflow web on http://%s:%s store=%s poller=%s",
        host,
        port,
        app.store.path,
        app.poller_running,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("shutting down")
    finally:
        app.stop_poller()
        httpd.server_close()


PAGE_HTML = PAGE_HTML.replace("<!--CHANGELOG_SECTION-->", render_changelog_html())


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    serve()


if __name__ == "__main__":
    main()
