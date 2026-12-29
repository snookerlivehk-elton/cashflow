"""Live boards stay on the current meeting and scene switches stay current."""

from __future__ import annotations

import json
import threading
import time
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, make_handler, scenes_status_payload


def _horses(n: int, *, odds12: float) -> dict[str, float]:
    out = {str(i): 4.0 + i for i in range(1, n + 1)}
    out["12"] = odds12
    return out


def _snap(
    *,
    fetched_at: str,
    date_id: int,
    scene: int,
    horses: int,
    odds12: float,
    pool: float,
    lifecycle: str,
    scene_status: int,
) -> OddsSnapshot:
    win = _horses(horses, odds12=odds12)
    return OddsSnapshot(
        fetched_at=fetched_at,
        date_id=date_id,
        scene_num=scene,
        win=win,
        pla={k: max(1.1, v / 3) for k, v in win.items()},
        pool={"WIN": pool, "PLA": pool / 2},
        lifecycle=lifecycle,
        scene_status=scene_status,
    )


def _seed_two_meetings(store: JsonlSnapshotStore) -> None:
    # Previous meeting 572: 14 horses, scenes 10/11 sealed leftovers.
    for i in range(4):
        sealed = i >= 2
        store.append(
            _snap(
                fetched_at=f"2026-12-20T13:01:0{i}+08:00",
                date_id=572,
                scene=2,
                horses=14,
                odds12=115.0,
                pool=1_000_000 + (0 if sealed else i * 50_000),
                lifecycle="SEALED" if sealed else "AT_POST",
                scene_status=5,
            )
        )
        store.append(
            _snap(
                fetched_at=f"2026-12-20T13:32:0{i}+08:00",
                date_id=572,
                scene=4,
                horses=12,
                odds12=40.0,
                pool=2_000_000,
                lifecycle="SEALED",
                scene_status=5,
            )
        )
    for scene, stamp in ((10, "17:20:00"), (11, "17:55:00")):
        for i in range(3):
            store.append(
                _snap(
                    fetched_at=f"2026-12-20T{stamp[:5]}:0{i}+08:00",
                    date_id=572,
                    scene=scene,
                    horses=12,
                    odds12=20.0,
                    pool=3_000_000,
                    lifecycle="SEALED",
                    scene_status=5,
                )
            )

    # Current meeting 573: 9 races, scene 2 has 12 horses, scene 4 still open.
    for scene in range(1, 10):
        for i in range(4):
            moving = scene != 1
            store.append(
                _snap(
                    fetched_at=f"2026-12-23T18:5{i}:0{scene}+08:00",
                    date_id=573,
                    scene=scene,
                    horses=12,
                    odds12=3.0,
                    pool=4_000_000 + (i * 80_000 if moving else 0),
                    lifecycle="SEALED" if scene == 1 else "OPEN",
                    scene_status=5 if scene == 1 else 0,
                )
            )


def _serve(state: AppState):
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def test_live_scene2_checkpoint_uses_current_meeting_twelve_horses(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    _seed_two_meetings(store)
    state = AppState(
        store_path=str(store_path),
        scenes=list(range(1, 12)),
        default_scene=2,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=2.0,
        min_delta_i=1,
        min_delta_p=1,
    )
    httpd, port = _serve(state)
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=10)

        conn.request("GET", "/api/checkpoints?scene=2")
        live = json.loads(conn.getresponse().read())
        assert live["date_id"] == 573
        horses = {
            row["horse"]
            for frame in live["board"]["frames"]
            for row in frame["leaderboard"]
        }
        assert horses == {str(i) for i in range(1, 13)}
        assert "13" not in horses and "14" not in horses
        odds = {
            row["horse"]: row["odds"]
            for row in live["board"]["frames"][-1]["leaderboard"]
        }
        assert odds["12"] == 3.0
        assert all(
            not str(frame.get("t") or "").startswith("2026-12-20")
            for frame in live["board"]["frames"]
        )

        conn.request("GET", "/api/checkpoints?scene=2&date_id=572")
        hist = json.loads(conn.getresponse().read())
        assert hist["date_id"] == 572
        hist_horses = {
            row["horse"]
            for frame in hist["board"]["frames"]
            for row in frame["leaderboard"]
        }
        assert "13" in hist_horses and "14" in hist_horses
        hist_odds = {
            row["horse"]: row["odds"]
            for row in hist["board"]["frames"][-1]["leaderboard"]
        }
        assert hist_odds["12"] == 115.0

        conn.request("GET", "/api/scenes")
        scenes = json.loads(conn.getresponse().read())
        by_num = {s["scene_num"]: s for s in scenes["scenes"]}
        assert scenes["date_id"] == 573
        assert 10 not in by_num and 11 not in by_num
        assert by_num[4]["sealed"] is False
        assert by_num[4]["race_state"] == "open"
        assert by_num[1]["sealed"] is True
        assert by_num[1]["sealed_zh"] == "封盤"
        assert by_num[1]["sealed_at"] == "2026-12-23T18:50:01+08:00"
        assert by_num[4]["sealed_at"] is None
        assert "密封" not in json.dumps(scenes, ensure_ascii=False)

        conn.request("GET", "/api/curves?scene=2")
        curves = json.loads(conn.getresponse().read())
        assert curves["date_id"] == 573
        last = curves["series"]["points"][-1]
        win_keys = set((last.get("cum_win") or last.get("cum") or {}).keys())
        assert win_keys <= {str(i) for i in range(1, 13)}
        assert "14" not in win_keys

        conn.request("GET", "/api/leaderboard?scene=2")
        board = json.loads(conn.getresponse().read())
        board_horses = {row["horse"] for row in board["leaderboard"]}
        assert board_horses <= {str(i) for i in range(1, 13)}
        assert "14" not in board_horses
    finally:
        httpd.shutdown()
        state.stop_poller()


def test_scenes_status_does_not_rescan_full_file_per_scene(tmp_path, monkeypatch):
    store_path = tmp_path / "big.jsonl"
    store = JsonlSnapshotStore(store_path)
    for scene in range(1, 12):
        for i in range(40):
            store.append(
                _snap(
                    fetched_at=f"2026-12-23T18:00:{i:02d}+08:00",
                    date_id=573,
                    scene=scene,
                    horses=12,
                    odds12=3.0,
                    pool=1_000_000 + i * 1000,
                    lifecycle="OPEN",
                    scene_status=0,
                )
            )
    state = AppState(
        store_path=str(store_path),
        scenes=list(range(1, 12)),
        default_scene=1,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=2.0,
    )
    scenes_status_payload(state)

    import cashflow.store as store_mod

    calls = {"n": 0}
    orig = store_mod.json.loads

    def wrapped(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(store_mod.json, "loads", wrapped)
    t0 = time.perf_counter()
    payload = scenes_status_payload(state)
    elapsed = time.perf_counter() - t0
    assert len(payload["scenes"]) == 11
    assert calls["n"] == 0
    assert elapsed < 0.5


def test_scene_switch_ignores_stale_previous_scene():
    """A late scene-1 response must not repaint after the user picked scene 2."""
    import subprocess
    import tempfile

    html = PAGE_HTML
    start = html.find("<script>") + len("<script>")
    end = html.rfind("</script>")
    script = html[start:end].replace("boot();", "")
    runner = r"""
const fs = require('fs');
const script = fs.readFileSync(process.argv[2], 'utf8');
const els = {};
function el(id) {
  if (!els[id]) {
    els[id] = {
      id,
      innerHTML: '',
      textContent: '',
      className: '',
      classList: { contains: () => false, toggle: () => {} },
      hidden: false,
      disabled: false,
      value: '',
      options: [],
      checked: false,
      querySelectorAll: () => [],
          addEventListener: () => {},
          getAttribute: () => null,
          closest: () => null,
          getContext: () => ({
                clearRect: () => {},
                fillText: () => {},
                beginPath: () => {},
                moveTo: () => {},
                lineTo: () => {},
                stroke: () => {},
                setLineDash: () => {},
                fillRect: () => {},
                measureText: () => ({ width: 0 }),
              }),
              removeAttribute: () => {},
              setAttribute: () => {},
              width: 640,
              height: 220,
            };
  }
  return els[id];
}
global.document = { getElementById: (id) => el(id) };
global.location = { search: '', href: 'http://local/', pathname: '/' };
global.history = { replaceState: () => {} };
global.URL = URL;
global.URLSearchParams = URLSearchParams;

let releaseScene1;
const scene1Gate = new Promise((resolve) => { releaseScene1 = resolve; });
global.fetch = async (url) => {
  const u = String(url);
  if (u.includes('/api/leaderboard') && u.includes('scene=1')) {
    await scene1Gate;
    return {
      ok: true,
      json: async () => ({
        scene_num: 1,
        lifecycle: 'OPEN',
        race_state: 'open',
        leaderboard: [{ rank: 1, horse: '1', delta_investment_est: 111, delta_win: 111, delta_pla: 0, share_of_delta_pool: 1, odds_t2: 9, confidence: 'ok' }],
        delta_pool: 111,
        window: { t1: 't1', t2: 'SCENE1' },
        suggested_refresh_sec: 2,
        meeting_active: true,
      }),
    };
  }
  if (u.includes('/api/leaderboard') && u.includes('scene=2')) {
    return {
      ok: true,
      json: async () => ({
        scene_num: 2,
        lifecycle: 'OPEN',
        race_state: 'open',
        leaderboard: [{ rank: 1, horse: '2', delta_investment_est: 222, delta_win: 222, delta_pla: 0, share_of_delta_pool: 1, odds_t2: 3, confidence: 'ok' }],
        delta_pool: 222,
        window: { t1: 't1', t2: 'SCENE2' },
        suggested_refresh_sec: 2,
        meeting_active: true,
      }),
    };
  }
  return { ok: true, json: async () => ({ scenes: [], points: [], count_board: [], live_board: [], board: null, series: null }) };
};

require('vm').runInThisContext(script);
state.scene = 1;
state.cfg = { scenes: [1, 2] };
const first = load(false);
state.scene = 2;
state.loadSeq += 1;
clearLiveSceneView();
const second = load(false);
await second;
releaseScene1();
await first;
const board = document.getElementById('board').innerHTML;
if (!board.includes('>2<') && !board.includes('222')) {
  console.error('scene 2 board missing', board);
  process.exit(1);
}
if (board.includes('111') || board.includes('SCENE1')) {
  console.error('stale scene 1 painted', board);
  process.exit(1);
}
console.log('ok');
"""
    with tempfile.TemporaryDirectory() as tmp:
        script_path = Path(tmp) / "page.js"
        runner_path = Path(tmp) / "run.cjs"
        script_path.write_text(script, encoding="utf-8")
        runner_path.write_text(
            "const run = async () => {\n" + runner + "\n};\nrun().catch((e) => { console.error(e); process.exit(1); });\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            ["node", str(runner_path), str(script_path)],
            check=False,
            capture_output=True,
            text=True,
        )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ok" in proc.stdout


def test_live_checkpoint_refresh_replaces_provisional_node_and_formats_odds():
    """A later live tick must repaint checkpoint rows from the newest sample."""
    import subprocess
    import tempfile

    html = PAGE_HTML
    start = html.find("<script>") + len("<script>")
    end = html.rfind("</script>")
    script = html[start:end].replace("boot();", "")
    runner = r"""
const fs = require('fs');
const script = fs.readFileSync(process.argv[2], 'utf8');
const els = {};
function el(id) {
  if (!els[id]) {
    els[id] = {
      id,
      innerHTML: '',
      textContent: '',
      className: '',
      classList: { contains: () => false, toggle: () => {} },
      hidden: false,
      disabled: false,
      value: '',
      options: [],
      checked: false,
      querySelectorAll: () => [],
      addEventListener: () => {},
      getAttribute: () => null,
      closest: () => null,
      getContext: () => ({
        clearRect: () => {},
        fillText: () => {},
        beginPath: () => {},
        moveTo: () => {},
        lineTo: () => {},
        stroke: () => {},
        setLineDash: () => {},
        fillRect: () => {},
        measureText: () => ({ width: 0 }),
        arc: () => {},
        fill: () => {},
      }),
      removeAttribute: () => {},
      setAttribute: () => {},
      width: 640,
      height: 220,
    };
  }
  return els[id];
}
global.document = { getElementById: (id) => el(id) };
global.location = { search: '', href: 'http://local/', pathname: '/' };
global.history = { replaceState: () => {} };
global.URL = URL;
global.URLSearchParams = URLSearchParams;

function board(sampleT, odds) {
  return {
    sealed: false,
    latest_label: 'T-4',
    frames: [{
      label: 'T-4',
      t: sampleT,
      target_t: sampleT,
      offset_sec: 0,
      interval_from: 'T-5',
      delta_pool: 1000,
      cum_delta_pool: 2000,
      leaderboard: [{
        rank: 1, horse: '12', delta_investment_est: 10, delta_win: 6, delta_pla: 4,
        share_of_delta_pool: 0.2, cum_combined: 20, odds: odds,
      }],
      cumulative_leaderboard: [],
    }],
    rank_curve: { horses: ['12'], points: [{ label: 'T-4', ranks: { '12': 1 }, amounts: { '12': 10 } }] },
  };
}

let checkpointCalls = 0;
global.fetch = async (url) => {
  const u = String(url);
  if (u.includes('/api/leaderboard')) {
    return {
      ok: true,
      json: async () => ({
        scene_num: 3,
        lifecycle: 'LATE',
        race_state: 'open',
        leaderboard: [{ rank: 1, horse: '12', delta_investment_est: 10, delta_win: 6, delta_pla: 4, share_of_delta_pool: 1, odds_t1: 3, odds_t2: 2.9, confidence: 'ok' }],
        delta_pool: 10,
        window: { t1: 't1', t2: 'LIVE' },
        suggested_refresh_sec: 2,
        meeting_active: true,
      }),
    };
  }
  if (u.includes('/api/checkpoints')) {
    if (u.includes('date_id=')) {
      console.error('live checkpoints must not pin a history date_id', u);
      process.exit(1);
    }
    checkpointCalls += 1;
    const latest = checkpointCalls > 1;
    return {
      ok: true,
      json: async () => ({
        scene_num: 3,
        date_id: 573,
        board: latest
          ? board('2026-12-23T19:25:54.398+08:00', 3.0643814599483203)
          : board('2026-12-23T19:22:31+08:00', 8.720997271540986),
      }),
    };
  }
  return { ok: true, json: async () => ({ scenes: [], points: [], count_board: [], live_board: [], board: null, series: null }) };
};

require('vm').runInThisContext(script);
state.scene = 3;
state.cfg = { scenes: [3] };
state.secondaryAt = Date.now();
await load(false);
const firstMeta = document.getElementById('cpMeta').textContent;
const firstBoard = document.getElementById('cpBoard').innerHTML;
if (!firstMeta.includes('19:22:31')) {
  console.error('first sample time missing', firstMeta);
  process.exit(1);
}
if (!firstBoard.includes('8.72') || firstBoard.includes('8.720997271540986')) {
  console.error('first odds not formatted', firstBoard);
  process.exit(1);
}
state.loadSeq += 1;
await load(false, { light: true });
await new Promise((resolve) => setTimeout(resolve, 20));
const nextMeta = document.getElementById('cpMeta').textContent;
const nextBoard = document.getElementById('cpBoard').innerHTML;
if (!nextMeta.includes('19:25:54')) {
  console.error('refreshed sample time missing', nextMeta);
  process.exit(1);
}
if (nextMeta.includes('19:22:31')) {
  console.error('stale provisional node kept', nextMeta);
  process.exit(1);
}
if (!nextBoard.includes('3.06') || nextBoard.includes('3.0643814599483203')) {
  console.error('refreshed odds not formatted', nextBoard);
  process.exit(1);
}
console.log('ok');
"""
    with tempfile.TemporaryDirectory() as tmp:
        script_path = Path(tmp) / "page.js"
        runner_path = Path(tmp) / "run.cjs"
        script_path.write_text(script, encoding="utf-8")
        runner_path.write_text(
            "const run = async () => {\n" + runner + "\n};\nrun().catch((e) => { console.error(e); process.exit(1); });\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            ["node", str(runner_path), str(script_path)],
            check=False,
            capture_output=True,
            text=True,
        )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ok" in proc.stdout
    assert "/api/checkpoints?scene=' + encodeURIComponent(scene)\n      + '&date_id='" in PAGE_HTML
    assert "密封" not in PAGE_HTML
