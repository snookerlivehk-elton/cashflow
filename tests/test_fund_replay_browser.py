"""History funds-table replay must refresh scores when the timeline moves."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

from conftest import seal_tail
from test_candidates import _series

from cashflow.fund_board import minute_snapshots
from cashflow.models import OddsSnapshot, parse_fetched_at
from cashflow.store import JsonlSnapshotStore
from cashflow.web import AppState, make_handler


def _serve(tmp_path: Path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    store.extend(seal_tail(_series()))
    live = []
    post = "2026-12-16T21:00:00+08:00"
    for i in range(12):
        t = parse_fetched_at(post) - timedelta(minutes=12 - i)
        win = {"1": 3.0 + (i % 2) * 0.2, "2": 5.0, "3": 8.0}
        live.append(
            OddsSnapshot(
                fetched_at=t.isoformat(),
                date_id=571,
                scene_num=6,
                win=win,
                pla={h: v / 2 for h, v in win.items()},
                pool={"WIN": 1_200_000.0 + i * 80_000, "PLA": 1_200_000.0 + i * 80_000},
                lifecycle="LATE",
                scene_status=1,
                raw_meta={"post_time": post},
            )
        )
    store.extend(live)
    state = AppState(
        store_path=str(store_path),
        scenes=[5, 6],
        default_scene=6,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=100,
        min_delta_p=1000,
        fetch_hkjc_results=False,
        results_dir=str(tmp_path / "results"),
    )
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, state, store, httpd.server_address[1]


def test_history_timeline_and_live_refresh_in_browser(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome:
        return
    httpd, state, store, port = _serve(tmp_path)
    minutes = minute_snapshots(store.load_scene(5, date_id=571))
    script = tmp_path / "replay.js"
    script.write_text(
        f"""
const {{spawn}} = require('child_process');
const http = require('http');
const chrome = {json.dumps(chrome)};
const port = {port};
const child = spawn(chrome, [
  '--headless=new', '--disable-gpu', '--no-sandbox', '--remote-debugging-port=9224',
  'about:blank'
], {{stdio: 'ignore'}});
function get(url) {{
  return new Promise((resolve, reject) => {{
    http.get(url, (res) => {{
      let body = '';
      res.on('data', (c) => body += c);
      res.on('end', () => resolve(body));
    }}).on('error', reject);
  }});
}}
(async () => {{
  let targets = null;
  for (let i = 0; i < 40; i++) {{
    try {{
      targets = JSON.parse(await get('http://127.0.0.1:9224/json/list'));
      if (targets.length) break;
    }} catch (e) {{}}
    await new Promise((r) => setTimeout(r, 150));
  }}
  const wsUrl = targets.find((t) => t.webSocketDebuggerUrl).webSocketDebuggerUrl;
  const ws = new WebSocket(wsUrl);
  let id = 0;
  const pending = new Map();
  ws.addEventListener('message', (ev) => {{
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) pending.get(msg.id)(msg);
  }});
  await new Promise((resolve) => ws.addEventListener('open', resolve));
  function send(method, params) {{
    const next = ++id;
    ws.send(JSON.stringify({{id: next, method, params}}));
    return new Promise((resolve) => pending.set(next, resolve));
  }}
  await send('Page.enable');
  await send('Runtime.enable');
  async function evalJs(expr) {{
    const out = await send('Runtime.evaluate', {{expression: expr, awaitPromise: true, returnByValue: true}});
    return out.result && out.result.result ? out.result.result.value : null;
  }}
  async function waitFor(expr, tries) {{
    for (let i = 0; i < tries; i++) {{
      const value = await evalJs(expr);
      if (value) return value;
      await new Promise((r) => setTimeout(r, 200));
    }}
    return await evalJs(expr);
  }}
  await send('Page.navigate', {{url: 'http://127.0.0.1:' + port + '/?page=history'}});
  await waitFor("typeof setSectionTab === 'function' ? 'ready' : ''", 20);
  await evalJs("setSectionTab('history', 'money')");
  const histReady = await waitFor("(() => {{ const s = document.querySelector('#histMoneyListBoard [data-fund-replay]'); const t = document.querySelector('#histMoneyListBoard table.funds'); return s && t ? document.getElementById('histMoneyListMeta').textContent + '|' + t.innerText : ''; }})()", 40);
  await evalJs("(() => {{ document.querySelector('#histMoneyListBoard [data-fund-node=T-30]').click(); }})()");
  const histEarly = await waitFor("(() => {{ const s = document.querySelector('#histMoneyListBoard [data-fund-replay]'); const t = document.querySelector('#histMoneyListBoard table.funds'); if (!s || !t || !s.querySelector('[data-fund-node=T-30].active')) return ''; const meta = document.getElementById('histMoneyListMeta').textContent; return meta.indexOf('回放') >= 0 ? meta + '|' + t.innerText : ''; }})()", 40);
  await send('Page.navigate', {{url: 'http://127.0.0.1:' + port + '/?scene=6'}});
  await evalJs("setSectionTab('live', 'money')");
  const liveBefore = await waitFor("(() => {{ const t = document.querySelector('#moneyListBoard table.funds'); const live = document.querySelector('#moneyListBoard .fund-replay'); return t && live && live.textContent.indexOf('臨場即時更新') >= 0 ? document.getElementById('moneyListMeta').textContent + '|' + t.innerText : ''; }})()", 40);
  await evalJs("setSectionTab('live', 'interval')");
  const cumBase = await waitFor("(() => {{ const a = document.querySelector('#intervalCumBoard table'); return a && state.liveRankPoints && a.tBodies[0].rows.length === state.liveRankPoints.leaderboard.length && !document.querySelector('#liveSectionTabs [data-section=rank]') ? document.querySelector('#intervalCum h3').firstChild.textContent + document.getElementById('intervalCumTitle').textContent : ''; }})()", 40);
  await evalJs("document.querySelector('#intervalTopPanel [data-pool=WIN]').click()");
  const cumWin = await waitFor("document.querySelectorAll('#poolIntervalTop6 .fund-pick').length === 3 && document.querySelector('#poolIntervalTop6 .index-top6-tag').textContent === '獨贏排名指數區間' && document.querySelector('#intervalCumTop6 .index-top6-tag').textContent === '獨贏排名指數累計' && document.querySelectorAll('#intervalCumTop6 .fund-pick').length === 3 && document.querySelector('#intervalCumBoard table') && document.getElementById('intervalCumMeta').textContent.indexOf('展示') >= 0 ? document.querySelector('#intervalCum h3').firstChild.textContent + document.getElementById('intervalCumTitle').textContent : ''", 40);
  await evalJs("document.querySelector('#intervalTopPanel [data-pool=QIN]').click()");
  const cumQin = await evalJs("document.getElementById('intervalCumBoard').textContent + document.getElementById('poolIntervalTop6').textContent + document.getElementById('intervalCumTop6').textContent");
  console.log(JSON.stringify({{cumBase, cumWin, cumQin, histReady, histEarly, liveBefore, minutes: {len(minutes)}}}));
  ws.close();
  child.kill();
}})().catch((err) => {{
  console.error(err);
  child.kill();
  process.exit(1);
}});
""",
        encoding="utf-8",
    )
    try:
        proc = subprocess.run(
            ["node", str(script)],
            check=False,
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert proc.returncode == 0, proc.stderr + proc.stdout
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        assert payload["histReady"], "history funds table did not load"
        assert payload["histEarly"], "history timeline did not apply T30"
        assert payload["histReady"] != payload["histEarly"]
        assert "回放該刻累計" in payload["histEarly"]
        ready_scores = payload["histReady"].split("|", 1)[-1]
        early_scores = payload["histEarly"].split("|", 1)[-1]
        assert ready_scores != early_scores
        assert payload["liveBefore"], "live funds table did not stay on live updates"
        assert payload["cumBase"] == "累計名次指數（合併）"
        assert payload["cumWin"] == "累計名次指數（獨贏）"
        assert "沒有組合賠率" in payload["cumQin"]
        assert "排名指數" not in payload["cumQin"]

        last = store.load_scene(6, date_id=571)[-1]
        store.append(
            OddsSnapshot(
                fetched_at=(parse_fetched_at(last.fetched_at) + timedelta(seconds=20)).isoformat(),
                date_id=571,
                scene_num=6,
                win={"1": 2.4, "2": 5.0, "3": 8.0},
                pla={"1": 1.2, "2": 2.5, "3": 4.0},
                pool={"WIN": last.pool_win + 400_000, "PLA": last.pool_pla + 400_000},
                lifecycle="LATE",
                scene_status=1,
                raw_meta=last.raw_meta,
            )
        )
        live_script = tmp_path / "live.js"
        live_script.write_text(
            f"""
const {{spawn}} = require('child_process');
const http = require('http');
const chrome = {json.dumps(chrome)};
const port = {port};
const child = spawn(chrome, [
  '--headless=new', '--disable-gpu', '--no-sandbox', '--remote-debugging-port=9225',
  'about:blank'
], {{stdio: 'ignore'}});
function get(url) {{
  return new Promise((resolve, reject) => {{
    http.get(url, (res) => {{
      let body = '';
      res.on('data', (c) => body += c);
      res.on('end', () => resolve(body));
    }}).on('error', reject);
  }});
}}
(async () => {{
  let targets = null;
  for (let i = 0; i < 40; i++) {{
    try {{
      targets = JSON.parse(await get('http://127.0.0.1:9225/json/list'));
      if (targets.length) break;
    }} catch (e) {{}}
    await new Promise((r) => setTimeout(r, 150));
  }}
  const wsUrl = targets.find((t) => t.webSocketDebuggerUrl).webSocketDebuggerUrl;
  const ws = new WebSocket(wsUrl);
  let id = 0;
  const pending = new Map();
  ws.addEventListener('message', (ev) => {{
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) pending.get(msg.id)(msg);
  }});
  await new Promise((resolve) => ws.addEventListener('open', resolve));
  function send(method, params) {{
    const next = ++id;
    ws.send(JSON.stringify({{id: next, method, params}}));
    return new Promise((resolve) => pending.set(next, resolve));
  }}
  await send('Page.enable');
  await send('Runtime.enable');
  async function evalJs(expr) {{
    const out = await send('Runtime.evaluate', {{expression: expr, awaitPromise: true, returnByValue: true}});
    return out.result && out.result.result ? out.result.result.value : null;
  }}
  async function waitFor(expr, tries) {{
    for (let i = 0; i < tries; i++) {{
      const value = await evalJs(expr);
      if (value) return value;
      await new Promise((r) => setTimeout(r, 200));
    }}
    return await evalJs(expr);
  }}
  await send('Page.navigate', {{url: 'http://127.0.0.1:' + port + '/?scene=6'}});
  await evalJs("setSectionTab('live', 'money')");
  const liveAfter = await waitFor("(() => {{ const t = document.querySelector('#moneyListBoard table.funds'); const live = document.querySelector('#moneyListBoard .fund-replay'); return t && live && live.textContent.indexOf('臨場即時更新') >= 0 ? document.getElementById('moneyListMeta').textContent + '|' + t.innerText : ''; }})()", 40);
  console.log(JSON.stringify({{liveAfter}}));
  ws.close();
  child.kill();
}})().catch((err) => {{
  console.error(err);
  child.kill();
  process.exit(1);
}});
""",
            encoding="utf-8",
        )
        live_proc = subprocess.run(
            ["node", str(live_script)],
            check=False,
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert live_proc.returncode == 0, live_proc.stderr + live_proc.stdout
        live_payload = json.loads(live_proc.stdout.strip().splitlines()[-1])
        assert live_payload["liveAfter"], "live funds table did not refresh"
        assert live_payload["liveAfter"] != payload["liveBefore"]
        assert "臨場" in live_payload["liveAfter"]
    finally:
        httpd.shutdown()
        httpd.server_close()
        state.stop_poller()
        subprocess.run(["pkill", "-f", "remote-debugging-port=9224"], check=False)
        subprocess.run(["pkill", "-f", "remote-debugging-port=9225"], check=False)
