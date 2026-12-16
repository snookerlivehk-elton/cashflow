"""Minimal single-page late-money leaderboard web UI (stdlib http.server).

Binds $PORT for Railway. Prefer JSONL store; optional live refresh + background poller.
"""

from __future__ import annotations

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
    wrap_leaderboard,
    wrap_replay,
)
from .attribution import attribute_pla_delta, attribute_win_delta
from .client import J18Client
from .checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from .curve_store import CurveSeriesStore, ensure_curve_for_scene
from .curves import (
    DEFAULT_LATE_WINDOW_SEC,
    DEFAULT_MAX_POINTS,
    DEFAULT_TOP_HORSES,
    series_at,
)
from .leaderboard import (
    build_leaderboard_from_delta,
    build_rolling_leaderboard,
    deltas_from_snapshots,
    looks_sealed,
    race_state_for,
)
from .lifecycle import ui_refresh_seconds
from .parse import parse_timely
from .poller import Poller, PollerConfig
from .retention import DEFAULT_RETENTION_RACE_DAYS, apply_retention
from .store import JsonlSnapshotStore

log = logging.getLogger(__name__)

PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>臨場大額流入</title>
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
  main { max-width: 920px; margin: 0 auto; padding: 1.5rem 1rem 3rem; }
  h1 { font-size: 1.6rem; font-weight: 700; letter-spacing: 0.02em; margin: 0 0 0.25rem; }
  .sub { color: var(--muted); font-size: 0.95rem; margin-bottom: 1.25rem; }
  .bar {
    display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: end;
    margin-bottom: 1rem;
  }
  label { display: flex; flex-direction: column; gap: 0.25rem; font-size: 0.8rem; color: var(--muted); }
  select, button {
    font: inherit; border-radius: 6px; border: 1px solid var(--line);
    background: var(--panel); color: var(--text); padding: 0.45rem 0.7rem;
  }
  button {
    background: var(--accent); border-color: transparent; color: #04140c;
    font-weight: 600; cursor: pointer;
  }
  button.secondary { background: var(--panel); color: var(--text); border-color: var(--line); }
  button:disabled { opacity: 0.5; cursor: wait; }
  .meta {
    display: flex; flex-wrap: wrap; gap: 0.75rem 1.25rem;
    font-size: 0.85rem; color: var(--muted); margin-bottom: 0.75rem;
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
  th, td { padding: 0.55rem 0.65rem; text-align: right; border-bottom: 1px solid var(--line); }
  th:nth-child(2), td:nth-child(2) { text-align: center; }
  th { font-size: 0.75rem; color: var(--muted); font-weight: 600; background: #141b23; }
  tr:last-child td { border-bottom: none; }
  .conf-ok, .conf-high { color: var(--accent); }
  .conf-caution, .conf-drift { color: var(--warn); }
  .conf-low, .conf-stale { color: var(--bad); }
  .empty, .err { color: var(--muted); padding: 1.5rem 0; }
  .err { color: var(--bad); }
  .banner {
    display: none; margin: 0 0 0.85rem; padding: 0.65rem 0.85rem;
    border: 1px solid var(--line); border-radius: 6px; background: #18232e;
    font-size: 0.9rem;
  }
  .banner.show { display: block; }
  .banner.sealed { border-color: var(--warn); color: var(--warn); }
  .banner.info { color: var(--text); }
  .short { color: var(--accent); font-size: 0.75rem; }
  .curve-panel {
    margin-top: 1.25rem; padding-top: 1rem; border-top: 1px solid var(--line);
  }
  .curve-panel h2 {
    font-size: 1.05rem; font-weight: 600; margin: 0 0 0.35rem;
  }
  .curve-panel .hint { color: var(--muted); font-size: 0.8rem; margin: 0 0 0.75rem; }
  .curve-tools {
    display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: center;
    margin-bottom: 0.6rem;
  }
  .curve-tools label.inline {
    flex-direction: row; align-items: center; gap: 0.4rem; font-size: 0.85rem;
  }
  .curve-tools input[type="range"] { width: min(420px, 70vw); accent-color: var(--accent); }
  #curveCanvas {
    width: 100%; height: 220px; display: block;
    background: rgba(20, 27, 35, 0.85); border: 1px solid var(--line); border-radius: 8px;
  }
  .legend {
    display: flex; flex-wrap: wrap; gap: 0.55rem 1rem;
    margin-top: 0.55rem; font-size: 0.8rem; color: var(--muted);
  }
  .legend i {
    display: inline-block; width: 0.7rem; height: 0.7rem; border-radius: 2px;
    margin-right: 0.3rem; vertical-align: -0.05rem;
  }
  #replayBoard { margin-top: 0.75rem; }
  .cp-panel {
    margin-top: 1.25rem; padding-top: 1rem; border-top: 1px solid var(--line);
  }
  .cp-panel h2 {
    font-size: 1.05rem; font-weight: 600; margin: 0 0 0.35rem;
  }
  .cp-panel .hint { color: var(--muted); font-size: 0.8rem; margin: 0 0 0.75rem; }
  .cp-tabs {
    display: flex; flex-wrap: wrap; gap: 0.35rem; margin-bottom: 0.75rem;
  }
  .cp-tabs button {
    background: var(--panel); color: var(--muted); border: 1px solid var(--line);
    font-weight: 500; padding: 0.35rem 0.55rem; font-size: 0.8rem;
  }
  .cp-tabs button.active {
    background: var(--accent); color: #04140c; border-color: transparent; font-weight: 700;
  }
  .cp-meta { font-size: 0.8rem; color: var(--muted); margin-bottom: 0.55rem; }
  footer { margin-top: 1rem; font-size: 0.8rem; color: var(--muted); line-height: 1.45; }
</style>
</head>
<body>
<main>
  <h1>臨場大額流入</h1>
  <p class="sub">ΔWIN＋ΔPLA 合計排名 · WIN／PLA 曲線分開比較 · 非官方每馬投注額</p>
  <div id="banner" class="banner"></div>
  <div class="bar">
    <label>場次
      <select id="scene"></select>
    </label>
    <label>視窗（秒）
      <select id="window">
        <option value="60" selected>60</option>
        <option value="120">120</option>
        <option value="180">180</option>
        <option value="0">相鄰幀</option>
      </select>
    </label>
    <label>自動刷新
      <select id="refreshMode">
        <option value="auto">自動（依 lifecycle）</option>
        <option value="5">臨場 5s</option>
        <option value="8">臨場 8s</option>
        <option value="10">臨場 10s</option>
        <option value="20">一般 20s</option>
        <option value="30">慢 30s</option>
        <option value="off">Off</option>
      </select>
    </label>
    <button type="button" id="reload">重新載入</button>
    <button type="button" class="secondary" id="refresh">Live 刷新</button>
  </div>
  <div class="meta" id="meta"></div>
  <div class="flags" id="flags"></div>
  <div id="board"><p class="empty">載入中…</p></div>
  <section class="curve-panel" id="curvePanel">
    <h2>臨場累積流入曲線</h2>
    <p class="hint">晚窗 ΔWIN（實線）／ΔPLA（虛線）分開顯示 · 近開跑較密 · 封盤後可重播</p>
    <div class="curve-tools">
      <label class="inline"><input type="checkbox" id="replayMode"/> 重播模式</label>
      <label class="inline">時間軸
        <input type="range" id="replayScrub" min="0" max="0" value="0" disabled/>
      </label>
      <span id="replayTime" class="hint"></span>
    </div>
    <canvas id="curveCanvas" width="900" height="220"></canvas>
    <div class="legend" id="curveLegend"></div>
    <div id="replayBoard"></div>
  </section>
  <section class="cp-panel" id="checkpointPanel">
    <h2>檢查點排行榜</h2>
    <p class="hint">T-30…T-1／封盤 · 最近樣本（不標 missed）· 與曲線同開跑軸、獨立小 JSON</p>
    <div class="cp-tabs" id="cpTabs"></div>
    <div class="cp-meta" id="cpMeta"></div>
    <div id="cpBoard"><p class="empty">載入中…</p></div>
  </section>
  <footer id="disclaimer"></footer>
</main>
<script>
const $ = (id) => document.getElementById(id);
const CURVE_COLORS = ['#3d9a6a','#5b8def','#c9a227','#c45c5c','#9b7bde','#2aa8a0'];
const state = {
  pollerRunning: false,
  lifecycle: null,
  suggestedSec: 20,
  allowLive: true,
  meetingActive: true,
  timer: null,
  armedSec: null,
  busy: false,
  cfg: null,
  lastJumpedFrom: null,
  curve: null,
  replayIndex: null,
  checkpoints: null,
  cpLabel: null,
};

function qsParam(name) {
  return new URLSearchParams(location.search).get(name);
}

async function boot() {
  const cfg = await (await fetch('/api/config')).json();
  state.cfg = cfg;
  state.pollerRunning = !!cfg.poller_running;
  const sel = $('scene');
  sel.innerHTML = '';
  (cfg.scenes || []).forEach((n) => {
    const o = document.createElement('option');
    o.value = n; o.textContent = '第 ' + n + ' 場';
    if (n === cfg.default_scene) o.selected = true;
    sel.appendChild(o);
  });
  if (cfg.default_window != null) $('window').value = String(cfg.default_window);
  const qScene = qsParam('scene');
  if (qScene) sel.value = qScene;
  const qWin = qsParam('window');
  if (qWin != null) $('window').value = qWin;
  const qRefresh = qsParam('refresh') || cfg.default_refresh_mode || 'auto';
  if ([...$('refreshMode').options].some((o) => o.value === qRefresh)) {
    $('refreshMode').value = qRefresh;
  }
  sel.addEventListener('change', () => { load(false).then(armTimer); });
  $('window').addEventListener('change', () => { load(false).then(armTimer); });
  $('refreshMode').addEventListener('change', () => { armTimer(); });
  $('reload').addEventListener('click', () => load(false));
  $('refresh').addEventListener('click', () => load(true));
  $('replayMode').addEventListener('change', () => {
    const on = $('replayMode').checked;
    $('replayScrub').disabled = !on || !(state.curve && state.curve.points && state.curve.points.length);
    if (on) {
      armTimer(); // pause-ish via sealed handling + skip jump
      if (state.curve && state.curve.points) {
        const last = state.curve.points.length - 1;
        $('replayScrub').value = String(last);
        scrubReplay(last);
      }
    } else {
      state.replayIndex = null;
      drawCurve(state.curve, null);
      $('replayBoard').innerHTML = '';
      $('replayTime').textContent = '';
      armTimer();
    }
  });
  $('replayScrub').addEventListener('input', () => {
    scrubReplay(Number($('replayScrub').value));
  });
  $('cpTabs').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-label]');
    if (!btn) return;
    state.cpLabel = btn.getAttribute('data-label');
    renderCheckpoints();
  });
  await load(false);
  armTimer();
}

function fmt(n) {
  if (n == null || Number.isNaN(n)) return '—';
  return Number(n).toLocaleString('en-HK', { maximumFractionDigits: 0 });
}
function pct(n) {
  if (n == null) return '—';
  return (n * 100).toFixed(1) + '%';
}

function effectiveIntervalSec() {
  const mode = $('refreshMode').value;
  if (mode === 'off') return 0;
  if (state.meetingActive === false) return 0;
  const life = state.lifecycle;
  if (life === 'SEALED' || life === 'CLOSED') return 0;
  if (mode === 'auto') {
    const s = Number(state.suggestedSec);
    return (s > 0) ? s : 0;
  }
  const n = Number(mode);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

function armTimer() {
  if (state.timer) {
    clearInterval(state.timer);
    state.timer = null;
  }
  const sec = effectiveIntervalSec();
  state.armedSec = sec;
  updateMetaRefreshHint();
  if (sec <= 0) return;
  state.timer = setInterval(() => { tick(); }, sec * 1000);
}

async function tick() {
  if (state.busy) return;
  if (state.lifecycle === 'SEALED' || state.lifecycle === 'CLOSED') {
    await maybeJumpScene();
    armTimer();
    return;
  }
  // Prefer store reload when background poller already fills JSONL; else live once.
  const useLive = !state.pollerRunning && state.allowLive !== false;
  await load(useLive);
  const next = effectiveIntervalSec();
  if (next !== state.armedSec) armTimer();
}

function showBanner(text, kind) {
  const el = $('banner');
  if (!text) {
    el.className = 'banner';
    el.textContent = '';
    return;
  }
  el.className = 'banner show ' + (kind || 'info');
  el.textContent = text;
}

async function fetchScenesStatus() {
  const res = await fetch('/api/scenes');
  if (!res.ok) return null;
  return res.json();
}

async function pickNextActiveScene(current) {
  const cur = Number(current);
  let data;
  try {
    data = await fetchScenesStatus();
  } catch (e) {
    return null;
  }
  if (!data || !Array.isArray(data.scenes)) return null;
  const isActive = (s) =>
    s.race_state === 'open' ||
    ['OPEN', 'LATE', 'NEAR', 'AT_POST'].includes(s.lifecycle);
  const isDead = (s) =>
    s.race_state === 'sealed' || s.race_state === 'finished' ||
    s.lifecycle === 'SEALED' || s.lifecycle === 'CLOSED';
  const active = data.scenes.filter(isActive);
  // Prefer next higher scene still open / 臨場
  const after = active.filter((s) => Number(s.scene_num) > cur)
    .sort((a, b) => a.scene_num - b.scene_num);
  if (after.length) return after[0].scene_num;
  // Timely focus (even if store has no snaps yet for that scene)
  if (data.focus_scene != null && Number(data.focus_scene) !== cur) {
    const f = data.scenes.find((s) => Number(s.scene_num) === Number(data.focus_scene));
    if (!f || !isDead(f)) return Number(data.focus_scene);
  }
  // Next scene number after current that is not dead (may be unknown → Live seed)
  const ordered = data.scenes
    .filter((s) => Number(s.scene_num) > cur && !isDead(s))
    .sort((a, b) => a.scene_num - b.scene_num);
  if (ordered.length) return ordered[0].scene_num;
  const other = active.find((s) => Number(s.scene_num) !== cur);
  return other ? other.scene_num : null;
}

async function maybeJumpScene() {
  if ($('replayMode') && $('replayMode').checked) return; // stay for post-race scrub
  const cur = $('scene').value;
  if (state.lastJumpedFrom === cur) return;
  const next = await pickNextActiveScene(cur);
  if (next == null || String(next) === String(cur)) return;
  state.lastJumpedFrom = cur;
  $('scene').value = String(next);
  showBanner('第 ' + cur + ' 場已封盤／開賽 → 自動切到第 ' + next + ' 場', 'info');
  await load(true);
  armTimer();
}

function shortTime(iso) {
  if (!iso) return '—';
  const m = String(iso).match(/T(\\d{2}:\\d{2}:\\d{2})/);
  return m ? m[1] : iso;
}

function cumWin(p, h) {
  if (p.cum_win && p.cum_win[h] != null) return p.cum_win[h];
  return (p.cum && p.cum[h]) || 0;
}
function cumPla(p, h) {
  return (p.cum_pla && p.cum_pla[h]) || 0;
}

function drawCurve(series, scrubIndex) {
  const canvas = $('curveCanvas');
  const legend = $('curveLegend');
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
    pts.forEach((p) => {
      yMax = Math.max(yMax, cumWin(p, h), cumPla(p, h));
    });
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
  ctx.fillText(fmt(yMax), 4, pad.t + 10);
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

async function loadCurve() {
  const scene = $('scene').value;
  try {
    const res = await fetch('/api/curves?scene=' + encodeURIComponent(scene));
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.curve = data.series || null;
    const n = (state.curve && state.curve.points) ? state.curve.points.length : 0;
    $('replayScrub').max = String(Math.max(0, n - 1));
    if (!$('replayMode').checked) {
      $('replayScrub').disabled = true;
      state.replayIndex = null;
      drawCurve(state.curve, null);
      $('replayBoard').innerHTML = '';
      $('replayTime').textContent = state.curve
        ? ('點數 ' + n + (state.curve.sealed ? ' · 已封盤可重播' : ''))
        : '';
    } else {
      $('replayScrub').disabled = n < 1;
      const idx = n ? Number($('replayScrub').value) : 0;
      scrubReplay(idx);
    }
  } catch (e) {
    state.curve = null;
    drawCurve(null, null);
    $('replayTime').textContent = '';
  }
}

async function scrubReplay(index) {
  state.replayIndex = index;
  drawCurve(state.curve, index);
  const scene = $('scene').value;
  try {
    const res = await fetch(
      '/api/replay?scene=' + encodeURIComponent(scene) + '&index=' + encodeURIComponent(index)
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    $('replayTime').textContent = shortTime(data.t) + ' · idx ' + data.index;
    const rows = data.leaderboard || [];
    if (!rows.length) {
      $('replayBoard').innerHTML = '<p class="empty">此時間點無正流入</p>';
      return;
    }
    let html = '<table><thead><tr><th>#</th><th>馬</th><th>合計</th><th>ΔWIN</th><th>ΔPLA</th><th>賠率</th></tr></thead><tbody>';
    rows.forEach((e) => {
      html += '<tr><td>' + e.rank + '</td><td>' + e.horse + '</td><td>'
        + fmt(e.delta_investment_est) + '</td><td>' + fmt(e.delta_win)
        + '</td><td>' + fmt(e.delta_pla) + '</td><td>'
        + (e.odds != null ? e.odds : '—') + '</td></tr>';
    });
    html += '</tbody></table>';
    $('replayBoard').innerHTML = html;
  } catch (e) {
    $('replayBoard').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
  }
}

async function loadCheckpoints() {
  const scene = $('scene').value;
  try {
    const res = await fetch('/api/checkpoints?scene=' + encodeURIComponent(scene));
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    state.checkpoints = data.board || null;
    if (state.checkpoints && state.checkpoints.frames && state.checkpoints.frames.length) {
      const labels = state.checkpoints.frames.map((f) => f.label);
      if (!state.cpLabel || !labels.includes(state.cpLabel)) {
        state.cpLabel = labels.includes('SEALED') ? 'SEALED' : labels[labels.length - 1];
      }
    } else {
      state.cpLabel = null;
    }
    renderCheckpoints();
  } catch (e) {
    state.checkpoints = null;
    $('cpTabs').innerHTML = '';
    $('cpMeta').textContent = '';
    $('cpBoard').innerHTML = '<p class="empty">尚無檢查點資料</p>';
  }
}

function renderCheckpoints() {
  const board = state.checkpoints;
  const tabs = $('cpTabs');
  const meta = $('cpMeta');
  const box = $('cpBoard');
  if (!board || !board.frames || !board.frames.length) {
    tabs.innerHTML = '';
    meta.textContent = '';
    box.innerHTML = '<p class="empty">需要 ≥2 幀快照才可建立檢查點</p>';
    return;
  }
  tabs.innerHTML = board.frames.map((f) => {
    const active = f.label === state.cpLabel ? ' active' : '';
    const labelText = f.label === 'SEALED' ? '封盤' : f.label;
    return '<button type="button" class="' + active.trim() + '" data-label="'
      + f.label + '">' + labelText + '</button>';
  }).join('');
  const frame = board.frames.find((f) => f.label === state.cpLabel) || board.frames[board.frames.length - 1];
  const off = frame.offset_sec != null
    ? ('偏移 ' + (frame.offset_sec >= 0 ? '+' : '') + Number(frame.offset_sec).toFixed(0) + 's')
    : '';
  const tol = frame.tolerance_sec != null ? ('容差 ±' + frame.tolerance_sec + 's') : '';
  const qual = frame.within_tolerance === false ? '（超出容差仍取最近）' : '';
  meta.textContent = [
    '實際時間 ' + shortTime(frame.t),
    '目標 ' + shortTime(frame.target_t),
    frame.sample_method || '',
    off,
    tol + qual,
    'ΔP ' + fmt(frame.delta_pool),
  ].filter(Boolean).join(' · ');
  const rows = frame.leaderboard || [];
  if (!rows.length) {
    box.innerHTML = '<p class="empty">此檢查點尚無正流入</p>';
    return;
  }
  let html = '<table><thead><tr><th>#</th><th>馬</th><th>合計</th><th>ΔWIN</th><th>ΔPLA</th><th>佔ΔP</th><th>賠率</th><th>信心</th></tr></thead><tbody>';
  rows.forEach((e) => {
    html += '<tr><td>' + e.rank + '</td><td>' + e.horse + '</td><td>'
      + fmt(e.delta_investment_est) + '</td><td>' + fmt(e.delta_win)
      + '</td><td>' + fmt(e.delta_pla) + '</td><td>' + pct(e.share_of_delta_pool)
      + '</td><td>' + (e.odds != null ? e.odds : '—')
      + '</td><td class="conf-' + (e.confidence || '') + '">' + (e.confidence || '—')
      + '</td></tr>';
  });
  html += '</tbody></table>';
  box.innerHTML = html;
}

async function load(live) {
  const scene = $('scene').value;
  const windowSec = $('window').value;
  state.busy = true;
  $('reload').disabled = true;
  $('refresh').disabled = true;
  try {
    let data;
    if (live === true) {
      const url = '/api/refresh?scene=' + encodeURIComponent(scene)
        + '&window=' + encodeURIComponent(windowSec);
      const res = await fetch(url, { method: 'POST' });
      data = await res.json();
      // Soft success paths return 200 with race_state/message even on fetch issues
      if (!res.ok) {
        // Fall back to store before flashing Fail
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
      const url = '/api/leaderboard?scene=' + encodeURIComponent(scene)
        + '&window=' + encodeURIComponent(windowSec);
      const res = await fetch(url);
      data = await res.json();
      if (!res.ok) throw new Error(data.error || res.statusText);
    }
    render(data);
    await loadCurve();
    await loadCheckpoints();
    if (data.race_state === 'sealed' || data.race_state === 'finished'
        || data.lifecycle === 'SEALED' || data.lifecycle === 'CLOSED') {
      // Offer replay when sealed; auto-enable checkbox hint via scrub enable
      if (state.curve && state.curve.points && state.curve.points.length) {
        $('replayScrub').disabled = !$('replayMode').checked;
      }
      await maybeJumpScene();
    } else {
      state.lastJumpedFrom = null;
    }
  } catch (e) {
    // Never leave a raw Fail if we can show sealed from last known state
    if (state.lifecycle === 'SEALED' || state.lifecycle === 'CLOSED') {
      showBanner('已開賽／已封盤（已暫停 Live）', 'sealed');
      $('board').innerHTML = '<p class="empty">本場已封盤，彩池靜止。可切換下一場。</p>';
    } else {
      showBanner(null);
      $('board').innerHTML = '<p class="err">' + (e.message || e) + '</p>';
      $('meta').innerHTML = '';
      $('flags').innerHTML = '';
    }
  } finally {
    state.busy = false;
    $('reload').disabled = false;
    $('refresh').disabled = false;
  }
}

function updateMetaRefreshHint() {
  const el = $('meta');
  if (!el) return;
}

function render(data) {
  // API payload is flat: { lifecycle, delta_pool, window, leaderboard: [...] }
  const rows = Array.isArray(data.leaderboard) ? data.leaderboard : [];
  state.lifecycle = data.lifecycle || null;
  state.suggestedSec = data.suggested_refresh_sec != null
    ? data.suggested_refresh_sec
    : state.suggestedSec;
  state.meetingActive = data.meeting_active !== false;
  state.allowLive = data.allow_live_refresh !== false && state.meetingActive;
  if (data.poller_running != null) state.pollerRunning = !!data.poller_running;

  if (state.meetingActive === false) {
    showBanner(data.message || '非賽馬日／休市（已暫停 Live）', 'info');
  } else if (data.race_state === 'sealed' || data.lifecycle === 'SEALED') {
    showBanner(data.message || '已開賽／已封盤（彩池已靜止，已暫停 Live）', 'sealed');
  } else if (data.race_state === 'finished' || data.lifecycle === 'CLOSED') {
    showBanner(data.message || '已完賽', 'sealed');
  } else if (data.message && data.skipped_live) {
    showBanner(data.message, 'info');
  } else if (data.fetch_note && data.message) {
    showBanner(data.message, 'info');
  } else if (!(state.lastJumpedFrom && $('banner').classList.contains('show'))) {
    showBanner(null);
  }

  const mode = $('refreshMode').value;
  const armed = effectiveIntervalSec();
  let refreshLabel = 'Off';
  if (mode === 'off') refreshLabel = 'Off';
  else if (state.meetingActive === false) refreshLabel = 'Off (休市)';
  else if (state.lifecycle === 'SEALED' || state.lifecycle === 'CLOSED')
    refreshLabel = 'paused (' + (state.lifecycle === 'SEALED' ? '封盤' : (state.lifecycle || '')) + ')';
  else if (mode === 'auto')
    refreshLabel = 'auto ' + armed + 's';
  else
    refreshLabel = armed + 's';

  const winKind = (data.window && data.window.kind) || '—';
  const lifeLabel = data.lifecycle === 'SEALED' ? '封盤' : (data.lifecycle || '—');
  $('meta').innerHTML =
    '<span>lifecycle <strong>' + lifeLabel + '</strong></span>' +
    '<span>Δ合計 <strong>' + fmt(data.delta_pool) + '</strong></span>' +
    (data.delta_pool_win != null ? '<span>ΔWIN <strong>' + fmt(data.delta_pool_win) + '</strong></span>' : '') +
    (data.delta_pool_pla != null ? '<span>ΔPLA <strong>' + fmt(data.delta_pool_pla) + '</strong></span>' : '') +
    '<span>window <strong>' + winKind + '</strong></span>' +
    (data.snapshot_count != null ? '<span>snapshots <strong>' + data.snapshot_count + '</strong></span>' : '') +
    (data.poller_running != null ? '<span>poller <strong>' + (data.poller_running ? 'on' : 'off') + '</strong></span>' : '') +
    '<span>auto <strong>' + refreshLabel + '</strong></span>';
  const flags = data.flags || [];
  $('flags').innerHTML = flags.length
    ? flags.map((f) => '<span>' + f + '</span>').join('')
    : '';
  $('disclaimer').textContent = data.disclaimer
    || 'estimated from WIN+PLA pool + odds; not official per-horse investment';
  if (!rows.length) {
    const why = (flags.length ? ' flags=' + flags.join(',') : '');
    if (data.race_state === 'sealed' || data.lifecycle === 'SEALED') {
      $('board').innerHTML = '<p class="empty">本場已封盤／開賽，榜面凍結。' + why + '</p>';
    } else {
      $('board').innerHTML = '<p class="empty">尚無上榜資料（需要 ≥2 幀快照，或門檻過濾後為空）'
        + why + '</p>';
    }
    return;
  }
  let html = '<table><thead><tr>'
    + '<th>#</th><th>馬</th><th>合計</th><th>ΔWIN</th><th>ΔPLA</th><th>$/s</th><th>佔 ΔP</th><th>賠率</th><th>信心</th>'
    + '</tr></thead><tbody>';
  rows.forEach((e) => {
    const odds = (e.odds_t1 != null && e.odds_t2 != null)
      ? (e.odds_t1 + '→' + e.odds_t2) : '—';
    const conf = e.confidence || 'ok';
    const rate = (e.rate_per_sec != null) ? fmt(e.rate_per_sec) : '—';
    const mark = e.shortened ? ' <span class="short">縮</span>' : '';
    html += '<tr>'
      + '<td>' + e.rank + '</td>'
      + '<td>' + e.horse + mark + '</td>'
      + '<td>' + fmt(e.delta_investment_est) + '</td>'
      + '<td>' + fmt(e.delta_win) + '</td>'
      + '<td>' + fmt(e.delta_pla) + '</td>'
      + '<td>' + rate + '</td>'
      + '<td>' + pct(e.share_of_delta_pool) + '</td>'
      + '<td>' + odds + '</td>'
      + '<td class="conf-' + conf + '">' + conf + '</td>'
      + '</tr>';
  });
  html += '</tbody></table>';
  $('board').innerHTML = html;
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
    if snaps and looks_sealed(snaps) and life != "CLOSED":
        life = "SEALED"
    payload["lifecycle"] = life
    if snaps:
        payload["scene_status"] = snaps[-1].scene_status
    state, message = race_state_for(life, snaps)
    payload["race_state"] = payload.get("race_state") or state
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
        **meeting,
    )
    payload["poller_running"] = app.poller_running
    return payload


def leaderboard_payload(
    store: JsonlSnapshotStore,
    *,
    scene: int,
    window: float = 60.0,
    min_delta_i: float = 100.0,
    min_delta_p: float = 100.0,
    top: int = 12,
    minutes_to_post: float | None = None,
    meeting_active: bool = True,
    running_status: int | None = None,
) -> dict[str, Any]:
    snaps = store.load_scene(scene)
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
                    "estimated from WIN+PLA pool + odds; "
                    "not official per-horse investment"
                ),
                "snapshot_count": len(snaps),
                "error": None,
            },
            snaps,
            **enrich_kw,
        )

    board = None
    if window and window > 0:
        board = build_rolling_leaderboard(
            snaps,
            window_seconds=window,
            min_abs_delta_i=min_delta_i,
            min_delta_p=min_delta_p,
            top_n=top,
        )
    if board is None:
        # Adjacent fallback (also when rolling window had no usable deltas)
        win_deltas = deltas_from_snapshots(snaps, skip_sealed=True, pool="WIN")
        pla_deltas = deltas_from_snapshots(snaps, skip_sealed=True, pool="PLA")
        if not win_deltas:
            d = attribute_win_delta(snaps[-2], snaps[-1])
            win_deltas = [d] if d else []
        if not pla_deltas:
            d_pla = attribute_pla_delta(snaps[-2], snaps[-1])
            pla_deltas = [d_pla] if d_pla else []
        board = (
            build_leaderboard_from_delta(
                win_deltas[-1],
                pla_delta=pla_deltas[-1] if pla_deltas else None,
                min_abs_delta_i=min_delta_i,
                min_delta_p=min_delta_p,
                top_n=top,
            )
            if win_deltas
            else None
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


def scenes_status_payload(state: "AppState") -> dict[str, Any]:
    """Per-scene lifecycle for auto-jump after seal."""
    rows: list[dict[str, Any]] = []
    for n in state.scenes:
        snaps = state.store.load_scene(n)
        if not snaps:
            rows.append(
                {
                    "scene_num": n,
                    "lifecycle": None,
                    "race_state": "unknown",
                    "snapshot_count": 0,
                }
            )
            continue
        life = snaps[-1].lifecycle
        if looks_sealed(snaps) and life != "CLOSED":
            life = "SEALED"
        rs, _msg = race_state_for(life, snaps)
        # Unknown scenes with no activity stay unknown; OPEN with snaps = open
        if rs == "open" and life in {None, "SKIP"} and len(snaps) < 2:
            rs = "unknown"
        rows.append(
            {
                "scene_num": n,
                "lifecycle": life,
                "race_state": rs,
                "snapshot_count": len(snaps),
                "scene_status": snaps[-1].scene_status,
            }
        )

    focus = None
    try:
        timely = parse_timely(state.client.fetch_timely())
        focus = timely.get("focus_scene")
    except Exception:  # noqa: BLE001 — optional hint only
        focus = None

    return {"scenes": rows, "focus_scene": focus}


def _default_curve_dir(store_path: str) -> str:
    return str(Path(store_path).resolve().parent / "curves")


def _default_checkpoint_dir(store_path: str) -> str:
    return str(Path(store_path).resolve().parent / "checkpoints")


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
        self.client = J18Client(base_url=base_url)
        self.poller = Poller(
            self.client,
            self.store,
            PollerConfig(
                scenes=scenes,
                store_path=store_path,
                global_min_interval=min_interval,
                curve_dir=str(self.curves.directory),
                checkpoint_dir=str(self.checkpoints.directory),
                retention_race_days=retention_race_days,
            ),
        )
        self.poller_thread: threading.Thread | None = None
        self.poller_running = False
        self._stop = threading.Event()
        self.run_retention()
        if enable_poller:
            self.start_poller()

    def run_retention(self) -> dict[str, Any]:
        report = apply_retention(
            self.store,
            curve_dir=self.curves.directory,
            checkpoint_dir=self.checkpoints.directory,
            keep_race_days=self.retention_race_days,
        )
        return report.to_dict()

    def curve_payload(self, scene: int) -> dict[str, Any]:
        # Persist checkpoints before optional raw prune (same seal path as curves)
        ensure_checkpoints_for_scene(
            self.store,
            self.checkpoints,
            scene,
            late_window_sec=self.late_window_sec,
            min_abs_delta_i=min(self.min_delta_i, 1.0),
        )
        series = ensure_curve_for_scene(
            self.store,
            self.curves,
            scene,
            late_window_sec=self.late_window_sec,
            max_points=self.curve_max_points,
            top_n=self.curve_top_n,
            prune_raw_when_sealed=self.prune_raw_when_sealed,
        )
        if series is None:
            return {
                "scene_num": scene,
                "series": None,
                "error": None,
                "message": "need ≥2 snapshots in late window (or persisted curve)",
            }
        return {"scene_num": scene, "series": series.to_dict()}

    def checkpoint_payload(self, scene: int) -> dict[str, Any]:
        board = ensure_checkpoints_for_scene(
            self.store,
            self.checkpoints,
            scene,
            late_window_sec=self.late_window_sec,
            min_abs_delta_i=min(self.min_delta_i, 1.0),
        )
        if board is None:
            return {
                "scene_num": scene,
                "board": None,
                "message": "need ≥2 snapshots (or persisted checkpoints)",
            }
        return {"scene_num": scene, "board": board.to_dict()}

    def replay_payload(
        self, scene: int, *, index: int | None = None, at: str | None = None
    ) -> dict[str, Any]:
        series = ensure_curve_for_scene(
            self.store,
            self.curves,
            scene,
            late_window_sec=self.late_window_sec,
            max_points=self.curve_max_points,
            top_n=self.curve_top_n,
            prune_raw_when_sealed=False,
        )
        if series is None:
            return {"scene_num": scene, "error": "no curve series"}
        out = series_at(series, at=at, index=index)
        out["scene_num"] = scene
        out["sealed"] = series.sealed
        # Attach matching checkpoint frames for sealed replay UI
        cp = ensure_checkpoints_for_scene(
            self.store,
            self.checkpoints,
            scene,
            late_window_sec=self.late_window_sec,
            min_abs_delta_i=min(self.min_delta_i, 1.0),
        )
        if cp is not None:
            out["checkpoints"] = {
                "labels": [f.label for f in cp.frames],
                "frames": [f.to_dict() for f in cp.frames],
                "post_time": cp.post_time,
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
                except Exception:  # noqa: BLE001
                    log.exception("background poll failed")
                # Honor minutes-to-post / off-meeting sleep from poller
                self._stop.wait(self.poller.next_sleep_seconds())
            self.poller_running = False
            log.info("background poller stopped")

        self.poller_thread = threading.Thread(target=_run, name="cashflow-poller", daemon=True)
        self.poller_thread.start()

    def stop_poller(self) -> None:
        self._stop.set()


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
            self._send(code, raw, "application/json; charset=utf-8")

        def _v1_authorized(self, qs: dict[str, list[str]]) -> bool:
            """Gate /api/v1/* when AppState.api_key is set. UI /api/* stays open."""
            ok, err = check_api_key(self.headers, qs, expected=state.api_key)
            if ok:
                return True
            self._json(401, {"error": err or "unauthorized", "api_version": API_VERSION})
            return False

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
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene", "api_version": API_VERSION})
                        return
                    self._json(200, wrap_curves(state.curve_payload(scene)))
                    return
                if path == "/api/v1/checkpoints":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene", "api_version": API_VERSION})
                        return
                    label = (qs.get("label") or [None])[0]
                    self._json(
                        200,
                        wrap_checkpoints(state.checkpoint_payload(scene), label=label),
                    )
                    return
                if path == "/api/v1/replay":
                    try:
                        scene = int((qs.get("scene") or [state.default_scene])[0])
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid scene", "api_version": API_VERSION})
                        return
                    index = None
                    if qs.get("index"):
                        try:
                            index = int(qs["index"][0])
                        except (TypeError, ValueError):
                            self._json(400, {"error": "invalid index", "api_version": API_VERSION})
                            return
                    at = (qs.get("at") or [None])[0]
                    payload = wrap_replay(state.replay_payload(scene, index=index, at=at))
                    code = 404 if payload.get("error") else 200
                    self._json(code, payload)
                    return
                self._json(404, {"error": "not found", "api_version": API_VERSION})
                return

            # --- Legacy UI-facing routes (unchanged; no API-key gate) ---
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
                            "auto": "minutes-to-post: >2h 10m / 2h–30m 30m / … / ≤3m 5s; off-day Live off",
                            "5": "臨場 5s",
                            "8": "臨場 8s",
                            "10": "臨場 10s",
                            "20": "一般 20s",
                            "30": "慢 30s",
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
            if path == "/api/curves":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene"})
                    return
                self._json(200, state.curve_payload(scene))
                return
            if path == "/api/checkpoints":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene"})
                    return
                self._json(200, state.checkpoint_payload(scene))
                return
            if path == "/api/replay":
                try:
                    scene = int((qs.get("scene") or [state.default_scene])[0])
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid scene"})
                    return
                index = None
                if qs.get("index"):
                    try:
                        index = int(qs["index"][0])
                    except (TypeError, ValueError):
                        self._json(400, {"error": "invalid index"})
                        return
                at = (qs.get("at") or [None])[0]
                payload = state.replay_payload(scene, index=index, at=at)
                code = 404 if payload.get("error") else 200
                self._json(code, payload)
                return
            if path == "/api/scenes":
                self._json(200, scenes_status_payload(state))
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
            existing = state.store.load_scene(scene)
            if existing and (
                existing[-1].lifecycle in {"SEALED", "CLOSED"}
                or looks_sealed(existing)
            ):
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
                snaps_now = state.store.load_scene(scene)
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
        window=float(os.environ.get("WINDOW_SECONDS", "60")),
        base_url=os.environ.get("BASE_URL", "https://api.j18.hk"),
        enable_poller=_env_bool("ENABLE_POLLER", False),
        min_interval=float(os.environ.get("MIN_INTERVAL", "2")),
        min_delta_i=float(os.environ.get("MIN_DELTA_I", "100")),
        min_delta_p=float(os.environ.get("MIN_DELTA_P", "100")),
        default_refresh_mode=refresh_mode,
        curve_dir=os.environ.get("CURVE_DIR") or _default_curve_dir(store_path),
        checkpoint_dir=os.environ.get("CHECKPOINT_DIR")
        or _default_checkpoint_dir(store_path),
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


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    serve()


if __name__ == "__main__":
    main()
