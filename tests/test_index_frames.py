import gzip
import json
import shutil
import subprocess

from test_fund_frames import BROWSER, _get, _store
from test_fund_replay_browser import _serve

from cashflow import fund_frames as ff
from cashflow.index_cache import INDEX_CACHE
from cashflow.index_frames import COMBINED_KEYS, INTERVAL_KEYS, pack_interval, pack_points
from cashflow.leaderboard import build_live_leaderboard
from cashflow.pool_index import build_pool_index
from cashflow.rank_points import build_interval_rank_points
from cashflow.web import PAGE_HTML, leaderboard_payload


def test_index_frames_match_direct_builds(tmp_path):
    store = _store(tmp_path)
    frames = ff.FundFrames(store)
    assert frames.get(5, 571, index=True) is None
    assert frames.step()
    assert len(list(frames.directory.iterdir())) == 1
    doc = json.loads(gzip.decompress(frames.get(5, 571, index=True)))
    fund = json.loads(gzip.decompress(frames.get(5, 571)))
    assert doc["timeline"] == fund["timeline"]
    assert doc["categories"] == ["", "WIN", "PLA", "QIN", "QPL"]
    INDEX_CACHE.clear()
    snaps = store.load_scene(5, date_id=571)
    times = doc["timeline"]["frames"]
    def scope_at(at):
        return snaps if at == times[-1] else [s for s in snaps if s.fetched_at <= at]

    labels = {n["fetched_at"]: n["label"] for n in doc["timeline"]["nodes"] if n["fetched_at"]}
    assert [(n[0], n[1]) for n in doc["nodes"]] == [(labels[t], t) for t in sorted(labels)]
    assert doc["nodes"][-1][0] == "封盤"
    for _label, at, boards in doc["nodes"]:
        scope = scope_at(at)
        pools = build_pool_index(scope)["pools"]
        want = [build_interval_rank_points(scope)] + [p["rank_points"] for p in pools.values()]
        assert boards == [pack_points(w) for w in want]
    assert doc["frames"][0][0] is None
    for at, (node, cells) in zip(times, doc["frames"]):
        past = [i for i, n in enumerate(doc["nodes"]) if n[1] <= at]
        assert node == (past[-1] if past else None)
        scope = scope_at(at)
        board = build_live_leaderboard(scope) if len(scope) > 1 else None
        pools = build_pool_index(scope)["pools"]
        want = [pack_interval(board.to_dict(), COMBINED_KEYS) if board else None]
        want += [pack_interval(p["interval"], INTERVAL_KEYS) for p in pools.values()]
        for iv, a in zip(want, cells):
            if iv is not None:
                assert doc["intervals"][a] == json.loads(json.dumps(iv))
    final = leaderboard_payload(store, scene=5, date_id=571)
    assert doc["intervals"][doc["frames"][-1][1][0]] == json.loads(
        json.dumps(pack_interval(final, COMBINED_KEYS)))


def test_index_frames_endpoint(tmp_path):
    httpd, state, _s, port = _serve(tmp_path)
    url = f"http://127.0.0.1:{port}/api/index-frames?scene=5&date_id=571"
    try:
        state.fund_frames = ff.FundFrames(state.store)
        assert json.loads(_get(url)[1]) == {"ready": False, "pending": True}
        state.fund_frames.step()
        assert json.loads(_get(url)[1])["ready"] is True
    finally:
        httpd.shutdown()


def test_live_rank_tab_folded_into_interval():
    assert 'id="rankPointsPanel"' not in PAGE_HTML
    assert "{ id: 'rank', title: '累計名次指數' }" not in PAGE_HTML
    assert 'id="histRankPointsPanel"' not in PAGE_HTML
    assert 'id="histIntervalTopPanel"' in PAGE_HTML


HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/?scene=5'});
  let ready = false;
  for (let i = 0; i < 100 && !ready; i++) {
    await sleep(200);
    ready = await run("typeof setSectionTab === 'function' && (setSectionTab('live', 'interval'), !!indexFrames.doc)");
  }
  if (!ready) throw new Error('index frames not loaded');
  console.log(JSON.stringify(await run(`(async () => {
    const $ = (id) => document.getElementById(id);
    const text = (id) => $(id).textContent;
    const tap = (s) => document.querySelector('#intervalTopPanel ' + s).click();
    const doc = indexFrames.doc.raw;
    const times = doc.timeline.frames;
    const out = {sealed: text('intervalCumMeta').includes('已封盤')};
    indexFrames.at = times[0]; showIndexFrame(0);
    out.before = text('intervalCumTop6').includes('T30 節點開始') && text('intervalCumBoard').includes('T30 節點開始')
      && !$('intervalCumBoard').querySelector('table');
    tap('[data-fund-node="T-15"]');
    const table = text('intervalCumBoard');
    const iv = indexFrames.view[''].interval;
    out.node = text('intervalCumTop6').includes('T15 節點') && text('intervalCumMeta').includes('T15 節點');
    tap('[data-fund-step="1"]');
    out.held = text('intervalCumBoard') === table && text('intervalCumMeta').includes('T15 節點');
    out.moved = JSON.stringify(iv) !== JSON.stringify(indexFrames.view[''].interval);
    tap('[data-pool="WIN"]');
    out.pool = text('intervalCumTop6').includes('獨贏排名指數') && text('intervalCumMeta').includes('T15 節點');
    tap('[data-fund-node="SEALED"]');
    for (let i = 0; i < 50 && !poolIndexState.live.data; i++) await new Promise((r) => setTimeout(r, 100));
    out.back = text('intervalCumMeta').includes('封盤 節點');
    return out;
  })()`)));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_browser_holds_rank_between_nodes(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome or not shutil.which("node"):
        return
    (tmp_path / "d").mkdir()
    httpd, state, _s, port = _serve(tmp_path / "d")
    try:
        state.fund_frames = ff.FundFrames(state.store)
        assert state.fund_frames.build((571, 5))
        script = tmp_path / "b.js"
        script.write_text(HEAD + BODY, encoding="utf-8")
        proc = subprocess.run(["node", str(script), chrome, str(port), str(tmp_path / "c")],
                              capture_output=True, text=True, timeout=90)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout) == dict.fromkeys(
            ["sealed", "before", "node", "held", "moved", "pool", "back"], True)
    finally:
        httpd.shutdown()
