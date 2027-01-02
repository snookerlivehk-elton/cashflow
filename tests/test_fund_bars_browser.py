import json
import shutil
import subprocess

from test_fund_frames import BROWSER
from test_fund_replay_browser import _serve

HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  const out = {};
  for (const [page, query, id, width] of [['history', '?page=history', 'histMoneyListBoard', 1280], ['live', '?scene=6', 'moneyListBoard', 360]]) {
    await send('Emulation.setDeviceMetricsOverride', {width, height: 800, deviceScaleFactor: 1, mobile: width < 600});
    await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/' + query});
    let ready = false;
    for (let i = 0; i < 100 && !ready; i++) {
      await sleep(200);
      ready = await run(`typeof setSectionTab === 'function' && (setSectionTab('${page}', 'money'), !!document.querySelector('#${id} [data-fund-board]'))`);
    }
    if (!ready) throw new Error(page + ' not loaded');
    out[page] = await run(`(async () => {
      const box = document.getElementById('${id}');
      const nav = fundTimelineState(${page === 'history'});
      const tap = (s) => box.querySelector(s).click();
      const shown = () => Array.from(box.querySelectorAll('[data-fund-board]')).map((r) => r.dataset.fundBoard).join();
      const r = {placed: box.querySelector('[data-fund-replay]').nextElementSibling.classList.contains('fund-bars')};
      const ok = () => {
        const rows = box.fundArgs[0].rows.slice().sort((x, y) => x.horse - y.horse);
        const bars = Array.from(box.querySelectorAll('.fund-bar-col'));
        return bars.length === rows.length && bars.every((el, i) => el.dataset.fundHorse === String(rows[i].horse)
          && !!el.querySelector('.fund-bar-add:not(.none)') === (rows[i].combined.score - rows[i].combined_ref.score >= 0.05));
      };
      const first = box.querySelector('.fund-bar');
      r.moving = first.getAnimations().length > 0;
      await new Promise((f) => setTimeout(f, 1300));
      const add = box.querySelector('.fund-bar .fund-bar-add:not(.none)');
      r.bars = ok() && add.getBoundingClientRect().bottom <= add.previousElementSibling.getBoundingClientRect().top + 0.5;
      const chart = box.querySelector('.fund-bars');
      r.fits = chart.scrollWidth <= chart.clientWidth;
      const before = chart.textContent;
      tap('[data-fund-step="-1"]');
      while (nav.busy) await new Promise((f) => setTimeout(f, 20));
      r.follows = !!box.fundArgs[0].replay && ok() && box.querySelector('.fund-bars').textContent !== before;
      const cell = (score) => ({score, score_text: String(score)});
      const t = document.createElement('div');
      t.innerHTML = fundBarsHtml({}, [{horse: '1', combined: cell(5), combined_ref: cell(7)}, {horse: '2', combined: cell(3)}]);
      r.edge = Array.from(t.querySelectorAll('em')).map((e) => e.textContent).join() + t.querySelectorAll('.fund-bar-col .fund-bar-add:not(.none)').length;
      tap('[data-fund-bars-toggle]');
      r.closed = !box.querySelector('.fund-bars-plot') && !!box.querySelector('table.funds');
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
    httpd, _state, _store, port = _serve(tmp_path / "d")
    try:
        script = tmp_path / "b.js"
        script.write_text(HEAD + BODY, encoding="utf-8")
        proc = subprocess.run(["node", str(script), chrome, str(port), str(tmp_path / "c")],
                              capture_output=True, text=True, timeout=90)
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        for page in ("history", "live"):
            assert out[page] == {
                "placed": True, "moving": True, "bars": True, "fits": True, "follows": True,
                "edge": "-2.0,—0", "closed": True,
            }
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
