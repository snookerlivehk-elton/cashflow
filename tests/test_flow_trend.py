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
from cashflow.flow_trend import (
    FlowTrend, node_scale, pack_trend, picks_at, race_picks, race_trend, top_picks, trend_at,
)
from cashflow.trend_picks import PicksLocker, load_picks, picks_for

FIX = Path(__file__).parent / "fixtures"
FRAMES = json.loads((FIX / "flow-trend-frames.json").read_text())
EXPECTED = json.loads((FIX / "flow-trend-expected.json").read_text())
END = FRAMES[-1]["t"]


def test_matches_prototype(monkeypatch):
    # The prototype weighted 獨贏 and 位置 60/40.
    monkeypatch.setattr("cashflow.flow_trend.WEIGHTS", (("win", 0.6), ("pla", 0.4)))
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
    from cashflow.sampling import scene_post_time

    assert fund_timeline(snaps)["nodes"]
    model, stamps = race_trend(snaps)
    assert model.ref == scene_post_time(snaps).timestamp()
    t30 = stamps[model.index_at(model.ref - 1800)]
    start, end, flags, rows = pack_trend(model, stamps, t30)
    assert flags == "s" and start == end == t30 and all(r[4] == 0 for r in rows)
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


def test_scale_by_node():
    assert node_scale(40) == node_scale(30) == node_scale(15) == 0.11
    assert node_scale(12.5) == pytest.approx(0.115) and node_scale(0.5) == pytest.approx(0.135)
    assert node_scale(-3) == 0.15
    model = FlowTrend(FRAMES, END, live=True, scaled=True)
    b = model.index_at(END - 600)
    a = model.index_at(END - 1800)
    plain = FlowTrend(FRAMES, END).score(a, b)
    assert max(r["trend"] for r in model.score(a, b).values()) > max(r["trend"] for r in plain.values())
    late = FlowTrend(FRAMES, END - 300, live=True, scaled=True)
    assert 0.15 <= late.scale(late.index_at(END - 2100), len(FRAMES) - 1) <= 0.4


def _flat(rise):
    out = []
    for i in range(40):
        k = 1 + rise * i / 39
        win = {"1": 4.0, "2": 6.0 / k, "3": 8.0, "4": 9.0}
        out.append({"t": 1000.0 + i * 45, "win": win, "pla": {h: 1 + v / 4 for h, v in win.items()},
                    "pool_win": 1e6 + i * 5e4, "pool_pla": 1e6 + i * 5e4})
    return out


def test_no_green_without_a_real_move():
    frames = _flat(0.03)
    got = FlowTrend(frames, frames[-1]["t"] + 600, live=True, scaled=True).build()
    assert all(r["trend"] < 5 for r in got["rows"])
    frames = _flat(0.8)
    got = FlowTrend(frames, frames[-1]["t"] + 600, live=True, scaled=True).build()
    top = max(got["rows"], key=lambda r: r["trend"])
    assert top["horse"] == "2" and top["green"] and not top["by_place"] and top["times"] > 1


def test_place_led_mark():
    frames = _flat(0.0)
    for i, f in enumerate(frames):
        f["pla"]["3"] = 3.0 - i * 0.03
    got = FlowTrend(frames, frames[-1]["t"] + 600, live=True, scaled=True).build()
    assert [r["horse"] for r in got["rows"] if r["by_place"]] == ["3"]


def test_win_and_place_weigh_the_same():
    import math

    frames = _flat(0.8)
    for i, f in enumerate(frames):
        f["pla"]["3"] = 3.0 - i * 0.03
    model = FlowTrend(frames, frames[-1]["t"] + 600, live=True, scaled=True)
    (w0, p0), (w1, p1) = model._share(0), model._share(39)
    rows = model.score(0, 39)
    for h, r in rows.items():
        up_w, up_p = math.log(w1[h] / w0[h]), math.log(p1[h] / p0[h])
        assert r["gain"] == pytest.approx((up_w + up_p) / 2)
        assert r["share0"] == pytest.approx((w0[h] + p0[h]) / 2)
        assert r["share1"] == pytest.approx((w1[h] + p1[h]) / 2)
        assert r["by_place"] == (r["trend"] >= 5 and up_p > up_w)


def test_top_picks_order():
    rows = [{"horse": str(i), "index": 90 - i * 5, "trend": t} for i, t in enumerate([0, 4.9, 8, 0, 20, 5, 1, 0], 1)]
    assert [(p[0], p[3]) for p in top_picks(rows)] == [("5", False), ("3", False), ("6", False),
                                                       ("1", True), ("2", True), ("4", True)]


def test_picks_lock_once(tmp_path):
    from datetime import timedelta

    from cashflow.sampling import scene_post_time

    store = _store(tmp_path)
    snaps = store.load_scene(5, date_id=571)
    model, stamps = race_trend(snaps)
    got = race_picks(snaps)
    assert got["status"] == "ready" and len(got["picks"]) == 3
    i = model.index_at(model.ref - 600)
    early = FlowTrend(model.frames[:i], model.ref, live=True, scaled=True)
    early.scheduled = True
    assert picks_at(early, stamps[:i], sealed=False)["status"] == "pending"
    post = scene_post_time(snaps)
    assert PicksLocker(store).check(571, [5], post + timedelta(days=1), every=0) == 0
    assert PicksLocker(store).check(571, [5], post, every=0) == 1
    assert PicksLocker(store).check(571, [5], post, every=0) == 0
    saved = load_picks(store.path, 571, 5)
    assert saved["locked"] and saved["picks"] == got["picks"]
    assert picks_for(store.path, [], 571, 5) == saved


def test_endpoint(tmp_path):
    httpd, _state, _s, port = _serve(tmp_path)
    try:
        url = f"http://127.0.0.1:{port}/api/flow-trend?scene=6"
        now = json.loads(_get(url)[1])
        assert now["date_id"] == 571 and len(now["trend"][3]) == 3 and now["picks"]["status"] == "ready"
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
      const shown = st.el.closest('.fl-body').previousElementSibling.querySelector('[data-fund-replay]')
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
      const pick = box.querySelector('.trend-picks button');
      if (!pick) return [shown, walked, false];
      pick.click();
      if (!box.querySelector('.trend-info').textContent.includes('佔比')) return [shown, walked, false];
      tap('.trend-col:not(.picked)');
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
