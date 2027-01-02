"""History scene switches must not keep another race's checkpoint or finish."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from dataclasses import replace
from datetime import timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from conftest import seal_tail
from cashflow.models import OddsSnapshot, parse_fetched_at
from cashflow.result_store import ResultStore
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, make_handler

POST = "2026-12-16T20:00:00+08:00"


def _scene_series(scene: int, *, horse5_odds: float, pool: float) -> list[OddsSnapshot]:
    rows = []
    for i in range(60):
        t = parse_fetched_at(POST) - timedelta(minutes=60 - i)
        win = {"1": 3.0, "2": 5.0, "5": horse5_odds}
        rows.append(
            OddsSnapshot(
                fetched_at=t.isoformat(),
                date_id=571,
                scene_num=scene,
                win=win,
                pla={h: v / 2 for h, v in win.items()},
                pool={"WIN": pool + i * 80_000, "PLA": pool + i * 40_000, "QIN": 2_000_000, "QPL": 1_800_000},
                lifecycle="LATE",
                scene_status=1,
                raw_meta={"post_time": POST},
            )
        )
    sealed = seal_tail(rows)
    # Keep each scene's sealed sample time distinct so a stale table is obvious.
    shift = timedelta(minutes=scene)
    out = []
    for snap in sealed:
        stamped = parse_fetched_at(snap.fetched_at) + shift
        out.append(replace(snap, fetched_at=stamped.isoformat()))
    return out


def _serve(tmp_path: Path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    store.extend(_scene_series(1, horse5_odds=8.6, pool=1_000_000))
    store.extend(_scene_series(2, horse5_odds=14.0, pool=1_400_000))
    results = ResultStore(tmp_path / "results")
    results.save(
        571,
        {
            "races": {
                "1": {
                    "runners": [
                        {"horse": "1", "place_zh": "1"},
                        {"horse": "5", "place_zh": "3"},
                    ]
                },
                "2": {
                    "runners": [
                        {"horse": "8", "place_zh": "1"},
                        {"horse": "5", "place_zh": "12"},
                    ]
                },
            }
        },
    )
    state = AppState(
        store_path=str(store_path),
        scenes=[1, 2],
        default_scene=1,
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
    return httpd, state, httpd.server_address[1]


def test_history_payloads_stay_on_requested_scene(tmp_path):
    httpd, state, port = _serve(tmp_path)
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=8)
        conn.request("GET", "/api/checkpoints?scene=1&date_id=571")
        first = json.loads(conn.getresponse().read())
        conn.request("GET", "/api/checkpoints?scene=2&date_id=571")
        second = json.loads(conn.getresponse().read())
        conn.request("GET", "/api/results?scene=1&date_id=571")
        finish1 = json.loads(conn.getresponse().read())
        conn.request("GET", "/api/results?scene=2&date_id=571")
        finish2 = json.loads(conn.getresponse().read())
        conn.request("GET", "/api/money-list?scene=2&date_id=571")
        money2 = json.loads(conn.getresponse().read())
        assert first["board"]["scene_num"] == 1
        assert second["board"]["scene_num"] == 2
        t1 = first["board"]["frames"][-1]["t"]
        t2 = second["board"]["frames"][-1]["t"]
        assert t1 != t2
        by1 = {row["horse"]: row["place_zh"] for row in finish1["finish"]}
        by2 = {row["horse"]: row["place_zh"] for row in finish2["finish"]}
        assert by1["5"] == "3"
        assert by2["5"] == "12"
        horse5 = next(row for row in money2["rows"] if row["horse"] == "5")
        assert horse5["odds_win"] == 14.0
        assert money2["has_combos"] is False
        assert money2["pools"]["QIN"] == 2_000_000
        assert all(row["qin"] is None and row["qpl"] is None for row in money2["rows"])
    finally:
        httpd.shutdown()
        httpd.server_close()
        state.stop_poller()


def test_history_scene_switch_script_discards_stale_response():
    hist_load = PAGE_HTML[
        PAGE_HTML.find("async function loadHistScene()") : PAGE_HTML.find("async function loadOps()")
    ]
    assert "const seq = ++state.histSceneSeq" in hist_load
    assert "clearHistSceneView()" in hist_load
    assert "if (!histLoadCurrent(seq, dateId, scene)) return;" in hist_load
    pick = PAGE_HTML[
        PAGE_HTML.find("renderSceneNav('histSceneNav'") : PAGE_HTML.find("await loadHistScene()")
    ]
    assert "state.histSceneSeq += 1" in pick
    assert "clearHistSceneView()" in pick
    assert "paintHistMeta()" in PAGE_HTML
    assert "$('histMeta').innerHTML +=" not in PAGE_HTML


def test_history_scene_switch_in_browser(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome:
        return
    httpd, state, port = _serve(tmp_path)
    script = tmp_path / "switch.js"
    script.write_text(
        f"""
const {{spawn}} = require('child_process');
const http = require('http');
const chrome = {json.dumps(chrome)};
const port = {port};
const child = spawn(chrome, [
  '--headless=new', '--disable-gpu', '--no-sandbox', '--remote-debugging-port=9223',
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
      targets = JSON.parse(await get('http://127.0.0.1:9223/json/list'));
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
  await send('Page.navigate', {{url: 'http://127.0.0.1:' + port + '/?page=history'}});
  await new Promise((r) => setTimeout(r, 1500));
  async function evalJs(expr) {{
    const out = await send('Runtime.evaluate', {{expression: expr, awaitPromise: true, returnByValue: true}});
    return out.result && out.result.result ? out.result.result.value : null;
  }}
  await evalJs("HIDDEN_RACE_TABS.splice(HIDDEN_RACE_TABS.indexOf('cum'), 1); setSectionTab('history', 'cum'); loadHistScene(); 1");
  await evalJs("document.querySelector('#histSceneNav button[data-scene=\\"1\\"]').click()");
  await new Promise((r) => setTimeout(r, 1200));
      const first = await evalJs("document.getElementById('histCumCpMeta').textContent + '|' + document.getElementById('histRaceCard').innerText + '|' + document.getElementById('histMeta').innerText");
  await evalJs("document.querySelector('#histSceneNav button[data-scene=\\"2\\"]').click()");
  await new Promise((r) => setTimeout(r, 1200));
      const second = await evalJs("document.getElementById('histCumCpMeta').textContent + '|' + document.getElementById('histRaceCard').innerText + '|' + document.getElementById('histMeta').innerText + '|' + document.getElementById('histCumCpBoard').innerText");
  console.log(JSON.stringify({{first, second}}));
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
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        assert "場次" in payload["second"]
        assert "第12名" in payload["second"] or "12" in payload["second"]
        assert payload["first"] != payload["second"]
        # Scene 2 finish is 8 first and 5 twelfth; scene 1 had 5 third.
        assert "第3名 5號" not in payload["second"]
        first_time = payload["first"].split(" · ")[4]
        second_time = payload["second"].split(" · ")[4]
        assert first_time != second_time
    finally:
        httpd.shutdown()
        httpd.server_close()
        state.stop_poller()
        subprocess.run(["pkill", "-f", "remote-debugging-port=9223"], check=False)
