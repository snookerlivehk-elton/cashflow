import gzip
import json
import os
import shutil
import subprocess

from test_fund_frames import BROWSER, _get
from test_fund_replay_browser import _serve

from cashflow import fund_frames as ff
from cashflow.result_store import ResultStore
from cashflow.web import HISTORY_VIEWS

Q = "?scene=5&date_id=571"


def _attach(state):
    state.fund_frames = ff.FundFrames(state.store)
    state.attach_history_views()
    return state.fund_frames


def _files(folder):
    return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file() and "fund_frames" not in p.parts}


def test_views_match_live_responses_and_write_nothing_else(tmp_path):
    httpd, state, _store, port = _serve(tmp_path)
    base = f"http://127.0.0.1:{port}/api/"
    try:
        want = {name: json.loads(_get(base + name + Q)[1]) for name in HISTORY_VIEWS}
        before = _files(tmp_path)
        frames = _attach(state)
        assert frames.step()
        assert _files(tmp_path) == before
        for name in HISTORY_VIEWS:
            assert frames.views.get(name, 5, 571) is not None, name
            headers, body = _get(base + name + Q, **{"Accept-Encoding": "gzip"})
            assert headers["Content-Encoding"] == "gzip"
            assert json.loads(gzip.decompress(body)) == want[name], name
            assert json.loads(_get(base + name + Q)[1]) == want[name]
        assert frames.views.get("rank-points", 6, 571) is None
        assert frames._views_job() is None
    finally:
        httpd.shutdown()


def test_views_follow_changed_inputs(tmp_path):
    httpd, state, _store, _port = _serve(tmp_path)
    try:
        frames = _attach(state)
        frames.step()
        ResultStore(tmp_path / "results").save(571, {
            "races": {"5": {"runners": [{"horse": "2", "place_zh": "1"}]}}})
        assert frames.views.get("fund-board", 5, 571) is None
        assert frames.step()
        board = json.loads(gzip.decompress(frames.views.get("fund-board", 5, 571)))
        assert board["index_summary"]["has_results"] is True
        assert len(list(frames.directory.glob("views_*"))) == 1

        cp = state.checkpoints._path(5, 571)
        os.utime(cp, ns=(1, 1))
        assert frames.views.get("consensus", 5, 571) is None
        cp.unlink()
        assert frames.step()
        assert frames.views.get("consensus", 5, 571) is None
        assert frames.views.get("rank-points", 5, 571) is not None
        assert not cp.exists()
    finally:
        httpd.shutdown()


def test_cached_history_and_returns_refresh(tmp_path):
    httpd, state, _store, port = _serve(tmp_path)
    base = f"http://127.0.0.1:{port}/api/"
    try:
        first = json.loads(_get(base + "history")[1])
        assert json.loads(_get(base + "history")[1]) == first
        stamp = state._data_stamp(state.results.directory)
        state.results.save(571, {"race_date": "2026-12-16", "races": {}})
        assert state._data_stamp(state.results.directory) != stamp
        assert _get(base + "hypothetical-returns?pool=WIN")[1]
    finally:
        httpd.shutdown()


HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  await send('Page.enable', {});
  await send('Page.addScriptToEvaluateOnNewDocument', {source: `
    window.seen = []; const real = window.fetch;
    window.fetch = (u, o) => { seen.push(String(u));
      return String(u).includes('fund-frames') ? new Promise((r) => setTimeout(() => r(real(u, o)), 1500)) : real(u, o); };`});
  await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/?page=history'});
  let ready = false;
  for (let i = 0; i < 100 && !ready; i++) {
    await sleep(100);
    ready = await run("typeof setSectionTab === 'function' && (setSectionTab('history', 'money'), !!document.querySelector('#histMoneyListBoard [data-fund-step]'))");
  }
  if (!ready) throw new Error('not loaded');
  console.log(JSON.stringify(await run(`(async () => {
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
    const count = (s) => seen.filter((u) => u.includes(s)).length;
    const out = {early: count('/api/anomalies') === 1, noCandles: count('/api/candles') === 0};
    const box = document.getElementById('histMoneyListBoard');
    box.querySelector('[data-fund-step="-1"]').click();
    box.querySelector('[data-fund-step="-1"]').click();
    const nav = fundTimelineState(true);
    while (nav.busy) await wait(50);
    const t = fundFramesState.hist.doc.timeline.frames;
    out.stepped = nav.data.replay_at === t[t.length - 3] && count('&at=') === 0;
    for (let i = 0; i < 50 && !document.querySelector('#histIntervalCumBoard table'); i++) await wait(100);
    out.once = count('/api/rank-points') === 1 && count('/api/curves') === 0;
    HIDDEN_RACE_TABS.splice(HIDDEN_RACE_TABS.indexOf('candles'), 1);
    setSectionTab('history', 'candles');
    for (let i = 0; i < 50 && !state.histCandles; i++) await wait(100);
    out.candles = count('/api/candles') === 1 && !!state.histCandles;
    return out;
  })()`)));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_browser_loads_history_together(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome or not shutil.which("node"):
        return
    (tmp_path / "d").mkdir()
    httpd, state, _store, port = _serve(tmp_path / "d")
    try:
        frames = _attach(state)
        assert frames.build((571, 5))
        script = tmp_path / "b.js"
        script.write_text(HEAD + BODY, encoding="utf-8")
        proc = subprocess.run(["node", str(script), chrome, str(port), str(tmp_path / "c")],
                              capture_output=True, text=True, timeout=90)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout) == dict.fromkeys(
            ["early", "noCandles", "stepped", "once", "candles"], True)
    finally:
        httpd.shutdown()
