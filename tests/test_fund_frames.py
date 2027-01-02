import gzip
import json
import shutil
import subprocess
import urllib.request
from dataclasses import replace
from datetime import timedelta

from conftest import seal_tail
from test_candidates import _series
from test_fund_replay_browser import _serve

from cashflow import fund_frames as ff
from cashflow.combo_store import ComboStore, default_combo_dir
from cashflow.index_cache import INDEX_CACHE
from cashflow.models import parse_fetched_at
from cashflow.result_store import ResultStore, default_results_dir
from cashflow.store import JsonlSnapshotStore
from cashflow.web import fund_board_payload

RACE = (571, 5)


def _store(tmp_path, sealed=True):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    snaps = _series()
    store.extend(seal_tail(snaps) if sealed else snaps)
    combos = ComboStore(default_combo_dir(store.path))
    for i, snap in enumerate(snaps):
        q = {"1_2": 4.0 + i % 3, "1_3": 6.0, "2_3": 9.0}
        combos.append({
            "fetched_at": snap.fetched_at, "date_id": 571, "scene_num": 5,
            "pool": {"QIN": snap.pool_win, "QPL": snap.pool_pla}, "qin": q, "qpl": q,
        })
    return store


def _doc(frames):
    return json.loads(gzip.decompress(frames.get(5, 571)))


def test_frames_match_fund_board_and_only_write_their_folder(tmp_path):
    store = _store(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    frames = ff.FundFrames(store)
    assert frames.get(5, 571) is None
    assert frames.step()
    assert not frames.step()
    after = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert all(after[p] == body for p, body in before.items())
    assert {p.parent.name for p in after.keys() - before.keys()} == {"fund_frames"}

    ResultStore(default_results_dir(store.path)).save(571, {
        "races": {"5": {"runners": [{"horse": "2", "place_zh": "1"}]}}})
    doc = _doc(frames)
    assert doc["places"] == {"2": 1}
    INDEX_CACHE.clear()
    times = doc["timeline"]["frames"]
    for i, at in enumerate(times):
        target = None if i == len(times) - 1 else at
        want = fund_board_payload(store, scene=5, date_id=571, at=target)
        assert doc["frames"][i] == json.loads(json.dumps(ff.pack_frame(want)))
    assert doc["timeline"] == want["timeline"]


def test_changed_data_or_code_invalidates(tmp_path, monkeypatch):
    store = _store(tmp_path)
    frames = ff.FundFrames(store)
    frames.step()
    first = _doc(frames)["key"]
    last = store.load_scene(5, date_id=571)[-1]
    later = (parse_fetched_at(last.fetched_at) + timedelta(seconds=30)).isoformat()
    store.append(replace(last, fetched_at=later, combo=None))
    assert frames.get(5, 571) is None
    assert frames.step()
    assert _doc(frames)["key"] != first
    assert len(list(frames.directory.iterdir())) == 1

    monkeypatch.setattr(ff, "code_fingerprint", lambda: "abc")
    assert ff.FundFrames(store).get(5, 571) is None


def test_broken_file_falls_back_and_rebuilds(tmp_path):
    frames = ff.FundFrames(_store(tmp_path))
    frames.step()
    next(frames.directory.iterdir()).write_bytes(b"[]\nbroken")
    assert frames.get(5, 571) is None
    assert frames.step()
    assert _doc(frames)["ready"]


def test_open_race_is_never_built(tmp_path):
    frames = ff.FundFrames(_store(tmp_path, sealed=False))
    assert frames.get(5, 571) is None
    assert not frames.step()
    assert not frames.directory.exists()


def test_live_meeting_defers_old_days_and_throttles(tmp_path):
    store = _store(tmp_path)
    frames = ff.FundFrames(store, live_meeting=lambda: (True, 572))
    assert frames.next_job() is None
    frames.request(RACE)
    assert frames.next_job()[2] == ff.LIVE_DUTY
    frames.live_meeting = lambda: (True, 571)
    assert frames.next_job()[0] == RACE


def test_prune_drops_removed_days(tmp_path):
    frames = ff.FundFrames(_store(tmp_path))
    frames.directory.mkdir()
    old = frames.path_for((500, 1), "aa-bb")
    old.write_bytes(b"x")
    frames.prune()
    assert not old.exists()


def _get(url, **headers):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers)) as res:
        return res.headers, res.read()


def test_endpoint(tmp_path):
    httpd, state, _store_, port = _serve(tmp_path)
    url = f"http://127.0.0.1:{port}/api/fund-frames?scene=5&date_id=571"
    try:
        assert json.loads(_get(url)[1]) == {"ready": False, "pending": False}
        state.fund_frames = ff.FundFrames(state.store)
        assert json.loads(_get(url)[1]) == {"ready": False, "pending": True}
        state.fund_frames.step()
        headers, body = _get(url, **{"Accept-Encoding": "gzip"})
        assert headers["Content-Encoding"] == "gzip"
        assert json.loads(gzip.decompress(body)) == json.loads(_get(url)[1])
    finally:
        httpd.shutdown()


BROWSER = r"""
const {spawn} = require('child_process');
const [chrome, port, dir] = process.argv.slice(2);
const child = spawn(chrome, ['--headless=new', '--disable-gpu', '--no-sandbox',
  '--remote-debugging-port=0', '--user-data-dir=' + dir, 'about:blank'], {stdio: 'ignore'});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  let page;
  for (let i = 0; i < 100 && !page; i++) {
    try {
      const dbg = require('fs').readFileSync(dir + '/DevToolsActivePort', 'utf8').split('\n')[0];
      page = (await (await fetch('http://127.0.0.1:' + dbg + '/json/list')).json()).find((t) => t.type === 'page');
    } catch (e) {}
    if (!page) await sleep(150);
  }
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => ws.onopen = r);
  let id = 0; const waiting = new Map();
  ws.onmessage = (e) => { const m = JSON.parse(e.data); if (waiting.has(m.id)) waiting.get(m.id)(m); };
  const send = (method, params) => new Promise((r) => { waiting.set(++id, r); ws.send(JSON.stringify({id, method, params})); });
  const run = async (expression) => {
    const out = (await send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true})).result;
    if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception.description);
    return out.result.value;
  };
  await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/?page=history'});
  let ready = false;
  for (let i = 0; i < 100 && !ready; i++) {
    await sleep(200);
    ready = await run("typeof setSectionTab === 'function' && (setSectionTab('history', 'money'), !!fundFramesState.hist.doc)");
  }
  if (!ready) throw new Error('frames not loaded');
  console.log(JSON.stringify(await run(`(async () => {
    const box = document.getElementById('histMoneyListBoard');
    const meta = document.getElementById('histMoneyListMeta');
    const ids = ['histMoneyListBoard', 'histMoneyListMeta', 'histFundHorseDetail'];
    const doc = fundFramesState.hist.doc;
    const times = doc.timeline.frames;
    const table = box.querySelector('table');
    const real = window.fetch; let calls = 0;
    window.fetch = (...a) => { if (String(a[0]).includes('fund-board')) calls++; return real(...a); };
    const back = box.querySelector('[data-fund-step="-1"]');
    back.focus(); back.click(); back.click();
    const kept = box.querySelector('table') === table && document.activeElement === back;
    const stepped = state.histFundReplayAt === times[times.length - 3];
    window.fetch = real;
    fundIndexView(true).selected = doc.boards.map((b) => b[0]);
    let diff = 0;
    const snap = () => {
      const copy = box.cloneNode(true);
      copy.querySelectorAll('#histFlowTrend, .fl-tools, .fl-drop').forEach((el) => el.remove());
      copy.querySelectorAll('*').forEach((el) => Array.from(el.attributes)
        .sort((a, b) => a.name < b.name ? -1 : 1)
        .forEach((a) => { el.removeAttribute(a.name); el.setAttribute(a.name, a.value); }));
      return copy.innerHTML + meta.textContent;
    };
    for (let i = 0; i < times.length; i += 7) {
      const at = times[i];
      state.histFundReplayAt = at;
      const want = await (await real('/api/fund-board?scene=5&date_id=571&at=' + encodeURIComponent(at))).json();
      renderFundBoard(unpackFundFrame(doc, i), ...ids, true);
      const got = snap();
      renderFundBoard(want, ...ids);
      if (got !== snap()) diff++;
    }
    return {calls, kept, stepped, diff};
  })()`)));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_browser_steps_without_requests(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome or not shutil.which("node"):
        return
    (tmp_path / "d").mkdir()
    httpd, state, _store_, port = _serve(tmp_path / "d")
    try:
        state.fund_frames = ff.FundFrames(state.store)
        assert state.fund_frames.build(RACE)
        script = tmp_path / "b.js"
        script.write_text(BROWSER, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(script), chrome, str(port), str(tmp_path / "c")],
            capture_output=True, text=True, timeout=90,
        )
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout) == {"calls": 0, "kept": True, "stepped": True, "diff": 0}
    finally:
        httpd.shutdown()
