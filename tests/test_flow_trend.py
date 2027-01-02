import copy
import gzip
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_fund_frames import BROWSER, _get, _store
from test_fund_replay_browser import _serve

from cashflow import fund_frames as ff
from cashflow.flow_trend import FlowTrend, pack_trend, race_trend, trend_at

FIX = Path(__file__).parent / "fixtures"
FRAMES = json.loads((FIX / "flow-trend-frames.json").read_text())
EXPECTED = json.loads((FIX / "flow-trend-expected.json").read_text())
END = FRAMES[-1]["t"]


def test_matches_prototype():
    got = FlowTrend(FRAMES, END).build()
    assert (got["start"], got["end"]) == (EXPECTED["start"], EXPECTED["end"])
    assert len(got["rows"]) == len(EXPECTED["rows"])
    for g, e in zip(got["rows"], EXPECTED["rows"]):
        for key in ("horse", "odds", "odds_start", "green", "marks"):
            assert g[key] == e[key]
        for key in ("index", "base", "trend", "gain", "persistence"):
            assert g[key] == pytest.approx(e[key], abs=1e-6)
        assert (g["circle"] is None) == (e["circle"] is None)
        if e["circle"]:
            assert g["circle"]["color"] == e["circle"]["color"]
            assert g["circle"]["rise"] == pytest.approx(e["circle"]["rise"], abs=1e-6)


def _circles(out):
    return {r["horse"]: r["circle"]["color"] for r in out["rows"] if r["circle"]}


def test_delayed_start_counts_circles_back_from_now():
    # Scheduled 10 minutes early, so fixed circle windows would be long past.
    post = END - 600
    model = FlowTrend(FRAMES, post, live=True)
    got = model.build()
    assert got["delayed"] and not FlowTrend(FRAMES, post).build()["delayed"]
    a = model.index_at(post - 1800)
    now = model.score(a, len(FRAMES) - 1)
    want = {}
    for color, minutes in (("white", 5), ("red", 2)):
        then = model.score(a, model.index_at(END - minutes * 60))
        want.update({h: color for h in now if now[h]["index"] - then[h]["index"] >= 5})
    assert want and _circles(got) == want
    assert not FlowTrend(FRAMES, END + 60, live=True).build()["delayed"]


def test_withdrawal_moves_start_after_the_change():
    frames = copy.deepcopy(FRAMES)
    cut = next(i for i, f in enumerate(frames) if f["t"] > END - 180)
    for f in frames[cut:]:
        for table in (f["win"], f["pla"], *f["combo"].values()):
            table.pop("8")
    frames[cut].pop("combo")
    got = FlowTrend(frames, END).build()
    assert got["field_changed"] and got["start"] == frames[cut]["t"]
    assert "8" not in {r["horse"] for r in got["rows"]}
    assert all(not r["marks"] for r in got["rows"])
    model = FlowTrend(frames, END)
    first = model.build(cut)
    assert all(r["trend"] == 0 and not r["circle"] for r in first["rows"])
    assert not model.build(cut - 1)["field_changed"]


def test_early_and_empty_frames():
    got = FlowTrend(FRAMES, END + 7200).build()
    assert got["early"] and all(r["trend"] == 0 and not r["circle"] for r in got["rows"])
    assert FlowTrend([], END).build() is None
    assert pack_trend(*race_trend([])) is None


def test_t30_starts_with_base_only(tmp_path):
    from cashflow.fund_board import fund_timeline

    snaps = _store(tmp_path).load_scene(5, date_id=571)
    at = {n["label"]: n["fetched_at"] for n in fund_timeline(snaps)["nodes"]}
    model, stamps = race_trend(snaps)
    start, end, flags, rows = pack_trend(model, stamps, at["T30"])
    assert flags == "s" and start == end == at["T30"] and all(r[4] == 0 for r in rows)
    # Nothing after the frame is read.
    cut = FlowTrend([f for f in FRAMES if f["t"] <= END - 300], END)
    full = FlowTrend(FRAMES, END)
    assert cut.build() == full.build(len(cut.frames) - 1)


def test_precomputed_and_single_step_agree(tmp_path):
    store = _store(tmp_path)
    frames = ff.FundFrames(store)
    assert frames.build((571, 5))
    doc = json.loads(gzip.decompress(frames.get(5, 571)))
    snaps = store.load_scene(5, date_id=571)
    times = doc["timeline"]["frames"]
    assert len(doc["trend"]) == len(times) and doc["trend"][-1]
    assert trend_at(snaps) == doc["trend"][-1]
    for i in range(0, len(times) - 1, 6):
        assert trend_at(snaps, times[i]) == doc["trend"][i]


def test_endpoint(tmp_path):
    httpd, _state, _s, port = _serve(tmp_path)
    try:
        url = f"http://127.0.0.1:{port}/api/flow-trend?scene=6"
        now = json.loads(_get(url)[1])
        assert now["date_id"] == 571 and len(now["trend"][3]) == 3
        assert json.loads(_get(url + "&at=2026-12-16T20:50:00%2B08:00")[1])["trend"][1].startswith("2026-12-16T20:50")
        assert json.loads(_get(url.replace("=6", "=9"))[1])["trend"] is None
    finally:
        httpd.shutdown()


HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  const out = [];
  for (const [page, query, id, scope, width] of [['history', '?page=history', 'histMoneyListBoard', 'hist', 1280],
    ['live', '?scene=6', 'moneyListBoard', 'live', 360], ['live', '?scene=5', 'moneyListBoard', 'live', 390]]) {
    await send('Emulation.setDeviceMetricsOverride', {width, height: 800, deviceScaleFactor: 1, mobile: width < 600});
    await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/' + query});
    await sleep(300);
    for (let i = 0; i < 100; i++) {
      await sleep(200);
      if (await run(`typeof setSectionTab === 'function' && (setSectionTab('${page}', 'money'), !!document.querySelector('#${id} .trend-bar') && ('${query}' === '?scene=6' || !!fundFramesState['${scope}'].doc))`)) break;
    }
    out.push(await run(`(async () => {
      const box = document.getElementById('${id}');
      const st = flowTrends['${scope}'];
      const tap = (s) => box.querySelector(s).click();
      const until = async (fn) => { for (let i = 0; i < 100 && !fn(); i++) await new Promise((r) => setTimeout(r, 100)); };
      const card = box.querySelector('.trend-card');
      const shown = st.el.previousElementSibling.hasAttribute('data-fund-replay')
        && getComputedStyle(card).backgroundColor === 'rgb(251, 252, 251)' && card.scrollWidth <= card.clientWidth
        && !document.querySelector('#intervalTopPanel .trend-card');
      const kept = box.querySelector('.trend-col');
      const real = window.fetch; let calls = 0;
      window.fetch = (...a) => { if (String(a[0]).includes('flow-trend')) calls++; return real(...a); };
      const nodes = Array.from(box.querySelectorAll('[data-fund-node]:not([disabled])')).map((n) => n.dataset.fundNode).slice(0, -1);
      let walked = nodes.length > 0;
      for (const key of nodes) {
        tap('[data-fund-node="' + key + '"]');
        const at = fundReplayTarget(st.hist);
        await until(() => st.data.replay_at === at && !st.busy);
        const want = (await (await real('/api/flow-trend?scene=' + st.data.scene_num + '&at=' + encodeURIComponent(at))).json()).trend;
        const got = Array.from(box.querySelectorAll('.trend-col')).map((c) => c.dataset.trendHorse + '=' + c.querySelector('.trend-text b').textContent).join();
        walked = walked && got === want[3].map((r) => r[0] + '=' + Math.round(r[7])).join() && want[1] <= at;
        if ('${query}' !== '?scene=6') walked = walked && kept.isConnected && calls === 0;
      }
      window.fetch = real;
      tap('.trend-col');
      const detail = document.getElementById(st.detailId);
      await until(() => detail.querySelector('table'));
      return [shown, walked, !!detail.querySelector('table')];
    })()`));
  }
  console.log(JSON.stringify(out));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_trend_tab_in_browser(tmp_path):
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
                              capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout) == [[True, True, True]] * 3
    finally:
        httpd.shutdown()
