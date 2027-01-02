import gzip
import json
import shutil
import subprocess

from test_fund_frames import BROWSER, _get, _store
from test_fund_replay_browser import _serve

from cashflow import fund_frames as ff
from cashflow.fund_bars import pack_bars, segment_start, segment_starts, t30_frame
from cashflow.fund_board import CATEGORY_KEYS, build_fund_board, fund_timeline
from cashflow.index_frames import build_index_step

HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  const out = {};
  for (const [page, query, id, tab, scope, width] of [
    ['history', '?page=history', 'histMoneyListBoard', 'interval', 'hist', 1280],
    ['live', '?scene=6', 'moneyListBoard', 'interval', 'live', 360],
    ['live', '?scene=5', 'moneyListBoard', 'interval', 'live', 1280]]) {
    await send('Emulation.setDeviceMetricsOverride', {width, height: 800, deviceScaleFactor: 1, mobile: width < 600});
    await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/' + query});
    await sleep(300);
    let ready = false;
    for (let i = 0; i < 100 && !ready; i++) {
      await sleep(200);
      ready = await run(`typeof setSectionTab === 'function' && (setSectionTab('${page}', 'money'), !!document.querySelector('#${id} [data-fund-board]'))`);
    }
    if (!ready) throw new Error(query + ' not loaded');
    out[query] = await run(`(async () => {
      const wait = (ms) => new Promise((f) => setTimeout(f, ms));
      const until = async (fn) => { for (let i = 0; i < 100 && !fn(); i++) await wait(100); return !!fn(); };
      const f = indexFramesOf('${scope}');
      const r = {removed: !document.querySelector('#${id} .fund-bars') && !!document.querySelector('#${id} table.funds')};
      setSectionTab('${page}', '${tab}');
      const box = document.getElementById(f.prefix + 'Bars');
      const panel = box.parentElement;
      const tap = (s) => panel.querySelector(s).click();
      await until(() => box.querySelector('.fund-bar') && ('${query}' === '?scene=6' || f.doc));
      r.moving = box.querySelector('.fund-bar').getAnimations().length > 0;
      await wait(1300);
      const src = f.doc ? f.doc.raw : f.latest;
      const ok = () => {
        const packed = f.view ? f.view.bars : f.doc ? src.bars[src.bars.length - 1] : f.latest.bars;
        const cells = packed[4][src.categories.indexOf(poolIndexState['${scope}'].pool)];
        const bars = Array.from(box.querySelectorAll('.fund-bar-col'));
        if (!cells) return !bars.length && box.textContent.includes('組合賠率');
        const order = packed[3].map((_, i) => i).sort((x, y) => packed[5][x] - packed[5][y] || packed[3][x] - packed[3][y]);
        const axis = box.querySelector('.fund-bars-axis').textContent;
        const flows = packed[6] && packed[6][2][src.categories.indexOf(poolIndexState['${scope}'].pool)];
        const level = Math.abs(box.querySelector('.fund-bars-axis .fund-row-odds').getBoundingClientRect().top
          - bars[0].querySelector('.fund-row-odds').getBoundingClientRect().top) < 1;
        return level && axis.includes('馬號獨贏') && !!flows === !!box.querySelector('.fund-row-lean')
          && bars.length === packed[3].length && bars.every((el, k) => { const i = order[k]; return el.dataset.fundHorse === String(packed[3][i])
          && el.querySelector('.fund-row-odds').textContent === fmtFundOddsShort(packed[5][i])
          && el.querySelector('.fund-bar-total').textContent === fundScoreText(cells[0][i] / 100000)
          && !!el.querySelector('.fund-bar-add:not(.none)') === (cells[1][i] != null && cells[0][i] - cells[1][i] >= 5000); });
      };
      const add = box.querySelector('.fund-bar .fund-bar-add:not(.none)');
      r.bars = ok() && !!add && add.getBoundingClientRect().bottom <= add.previousElementSibling.getBoundingClientRect().top + 0.5;
      const chart = box.querySelector('.fund-bars');
      r.fits = chart.scrollWidth <= chart.clientWidth;
      r.styled = getComputedStyle(chart).backgroundColor === 'rgb(251, 252, 251)'
        && box.querySelectorAll('.fund-bars-axis .fund-bar-track span').length === 9
        && fundAxisTop(19) === 20 && fundAxisTop(0) === 8;
      r.pools = true;
      for (const [pool, title] of [['WIN', '獨贏'], ['PLA', '位置'], ['QIN', '連贏'], ['QPL', 'QP'], ['', '總']]) {
        tap('[data-pool="' + pool + '"]');
        r.pools = r.pools && ok() && box.querySelector('b').textContent === '每匹馬' + title + '資金';
      }
      const before = box.textContent;
      const real = window.fetch; let calls = 0;
      window.fetch = (...a) => { if (String(a[0]).includes('index-step')) calls++; return real(...a); };
      tap('[data-fund-step="-1"]');
      await until(() => f.view);
      r.follows = ok() && box.textContent !== before && calls === (f.doc ? 0 : 1);
      window.fetch = real;
      if ('${scope}' === 'hist') {
        tap('[data-pool="WIN"]');
        r.follows = r.follows && ok() && document.getElementById('histPoolIntervalBoard').textContent !== '載入中…';
        tap('[data-pool=""]');
      }
      tap('[data-fund-step="1"]');
      r.back = !f.view && ok();
      tap('.fund-bar-col');
      r.detail = await until(() => document.querySelector('#' + f.prefix + 'Horse table'));
      r.split = document.querySelectorAll('#' + f.prefix + 'Split .fund-split-parts span').length === 4;
      const cell = (score) => ({score, score_text: String(score)});
      const t = document.createElement('div');
      const cut = (now, ref, t30, past) => { const s = fundBarSplit({combined: {score: now}, combined_ref: {score: ref}, t30}, past); return [s.pre, s.mid, s.added].join('/'); };
      r.parts = [cut(10, 8, null, null), cut(10, 6, 7, 'x'), cut(10, 8, 5, 'x'), cut(10, 12, 5, 'x')].join(' ');
      t.innerHTML = fundBarsHtml({segment: {label: 'T10', to: 'T5', flows: true}}, [
        {horse: '1', odds: 30, combined: cell(5), flow: 40, held: 100}, {horse: '2', odds: 3, combined: cell(9), flow: 60, held: 900}]);
      const col = (c) => Array.from(t.querySelectorAll('.fund-bar-col ' + c)).map((e) => e.textContent).join();
      r.lean = [col('.fund-bar-no'), col('.fund-row-odds'), col('.fund-row-share'), col('.fund-row-lean'), col('.fund-row-times'),
        t.querySelector('.fund-seg-head b').textContent].join('|');
      t.innerHTML = fundBarsHtml({}, [{horse: '1', combined: cell(5), combined_ref: cell(7)}, {horse: '2', combined: cell(3)}]);
      r.edge = Array.from(t.querySelectorAll('em')).map((e) => e.textContent).join() + t.querySelectorAll('.fund-bar-col .fund-bar-add:not(.none)').length;
      tap('[data-fund-bars-toggle]');
      r.closed = !box.querySelector('.fund-bars-plot') && !document.getElementById(f.prefix + 'Split').innerHTML && document.getElementById(f.prefix + 'Horse').hidden;
      tap('[data-fund-bars-toggle]');
      return r;
    })()`);
  }
  console.log(JSON.stringify(out));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_fund_bars(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome or not shutil.which("node"):
        return
    (tmp_path / "d").mkdir()
    httpd, state, _store_, port = _serve(tmp_path / "d")
    try:
        state.fund_frames = ff.FundFrames(state.store)
        assert state.fund_frames.build((571, 5))
        script = tmp_path / "b.js"
        script.write_text(HEAD + BODY, encoding="utf-8")
        proc = subprocess.run(["node", str(script), chrome, str(port), str(tmp_path / "c")],
                              capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert len(out) == 3
        for query, got in out.items():
            want = dict.fromkeys(
                ["removed", "split", "styled", "moving", "bars", "fits", "pools", "follows", "back", "detail", "closed"], True)
            assert got == {**want, "edge": "-2.0,—0", "parts": "8/0/2 6/0/4 5/3/2 5/5/0", "lean": "2,1|3.0,30|60,40|-30,+30|0.7,4.0|T10 → T5 流入"}, query
    finally:
        httpd.shutdown()


def test_bars_match_fund_board(tmp_path):
    snaps = _store(tmp_path).load_scene(5, date_id=571)
    times = fund_timeline(snaps)["frames"]
    marks = {None: "0", "burst": "1", "large": "2"}
    for at in [*times[::5], None]:
        board = build_fund_board(snaps, at=at, with_timeline=False)
        ref = build_fund_board(snaps, at=board["ref_at"]) if board["ref_at"] else {"rows": []}
        past = {r["horse"]: r for r in ref["rows"]}
        as_of, ref_at, lookback, horses, cells, odds, seg, t30 = pack_bars([s for s in snaps if not at or s.fetched_at <= at])
        assert (as_of, ref_at, lookback) == (board["as_of"], board["ref_at"], board["ref_lookback_sec"])
        assert horses == [r["horse"] for r in board["rows"]]
        assert odds == [r["odds_win"] for r in board["rows"]] and seg is None and t30 is None
        for c, key in enumerate(("combined", *CATEGORY_KEYS)):
            for i, row in enumerate(board["rows"]):
                before = row["combined_ref"] if c == 0 else (past.get(row["horse"]) or {}).get(key)
                assert cells[c][0][i] == round(row[key]["money"])
                assert cells[c][1][i] == (None if before is None else round(before["money"]))
                assert cells[c][2][i] == marks[row[key]["mark"]]


def test_segment_runs_from_previous_node(tmp_path):
    from cashflow.pool_index import pool_flows

    snaps = _store(tmp_path).load_scene(5, date_id=571)
    tl = fund_timeline(snaps)
    starts = segment_starts(tl)
    at = {n["label"]: n["fetched_at"] for n in tl["nodes"]}
    assert segment_start(starts, tl["frames"][0]) is None
    assert segment_start(starts, at["T30"]) == (tl["frames"][0], "起點")
    assert segment_start(starts, at["T5"]) == (at["T10"], "T10")
    assert segment_start(starts, at["封盤"]) == (at["T1"], "T1")
    bars = pack_bars([s for s in snaps if s.fetched_at <= at["T5"]], starts)
    label, begin, cells = bars[6]
    assert (label, begin) == ("T10", at["T10"])
    by = {s.fetched_at: s for s in snaps}
    flows, delta = pool_flows(by[begin], by[at["T5"]], "WIN")
    assert cells[1][0] == [round(flows[h]) for h in bars[3]]
    assert abs(sum(cells[1][0]) - delta) <= len(bars[3])
    assert abs(sum(cells[0][0]) - sum(sum(c[0]) for c in cells[1:] if c)) <= 4 * len(bars[3])


def test_holdings_at_t30(tmp_path):
    snaps = _store(tmp_path).load_scene(5, date_id=571)
    tl = fund_timeline(snaps)
    t30 = t30_frame(tl)
    at = pack_bars([s for s in snaps if s.fetched_at <= t30], [], t30)
    assert at[7] is None
    later = pack_bars(snaps, [], t30)
    assert later[7] == [t30, [c[0] for c in at[4]]]
    assert t30_frame({"frames": ["a"], "nodes": [{"key": "T-30", "status": "missing"}]}) == "a"
    assert t30_frame({"frames": ["a"], "nodes": [{"key": "T-30", "status": "pending"}]}) is None


def test_single_step_matches_precomputed_frames(tmp_path):
    store = _store(tmp_path)
    frames = ff.FundFrames(store)
    assert frames.build((571, 5))
    doc = json.loads(gzip.decompress(frames.get(5, 571, index=True)))
    snaps = store.load_scene(5, date_id=571)
    times = doc["timeline"]["frames"]
    assert len(doc["bars"]) == len(times) and "names" in doc
    assert build_index_step(snaps)["bars"] == doc["bars"][-1]
    for i in range(0, len(times) - 1, 4):
        step = json.loads(json.dumps(build_index_step(snaps, times[i])))
        node, cells = doc["frames"][i]
        assert step["bars"] == doc["bars"][i]
        assert step["intervals"] == [doc["intervals"][c] for c in cells]
        assert step["node"] == (None if node is None else doc["nodes"][node])


def test_index_step_endpoint(tmp_path):
    httpd, _state, _s, port = _serve(tmp_path)
    try:
        url = f"http://127.0.0.1:{port}/api/index-step?scene=6"
        now = json.loads(_get(url)[1])
        assert now["sealed"] is False and now["date_id"] == 571 and now["bars"][4][3] is None
        at = now["timeline"]["frames"][3].replace("+", "%2B")
        step = json.loads(_get(url + "&at=" + at)[1])
        assert len(step["intervals"]) == 5 and step["bars"][0] == now["timeline"]["frames"][3]
        assert json.loads(_get(url.replace("=6", "=9"))[1])["bars"] is None
    finally:
        httpd.shutdown()



def test_live_fund_board_is_cached(tmp_path, monkeypatch):
    from test_candidates import _series

    from cashflow import web
    from cashflow.index_cache import INDEX_CACHE
    from cashflow.store import JsonlSnapshotStore

    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(_series())
    INDEX_CACHE.clear()
    calls = []
    real = web.build_fund_board
    monkeypatch.setattr(web, "build_fund_board", lambda *a, **k: calls.append(1) or real(*a, **k))
    one = web.fund_board_payload(store, scene=5, date_id=571)
    assert web.fund_board_payload(store, scene=5, date_id=571) == one
    assert len(calls) == 1
