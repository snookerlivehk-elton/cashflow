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
      flChoose('list');
      const r = {start: shown()};
      tap('[data-fund-index-toggle]');
      r.overview = box.querySelector('.fund-index-menu').textContent.includes('總覽');
      const menu = box.querySelector('.fund-index-menu');
      r.fits = menu.scrollWidth <= menu.clientWidth;
      tap('[data-fund-index="consensus"]');
      r.kept = shown();
      tap('[data-fund-index="sudden"]');
      tap('[data-fund-index="shorten"]');
      r.multi = shown();
      tap('[data-fund-index="consensus"]');
      r.removed = shown();
      tap('[data-fund-index-toggle]');
      r.closed = !box.querySelector('.fund-index-menu');
      tap('[data-fund-step="-1"]');
      while (nav.busy) await new Promise((f) => setTimeout(f, 20));
      r.after = shown();
      r.follows = !!box.fundArgs[0].replay && Array.from(box.querySelectorAll('[data-fund-board]')).every((row) => {
        const b = box.fundArgs[0].index_summary.boards.find((x) => x.key === row.dataset.fundBoard);
        const want = b.picks.map((p) => fundPickHtml(p, !!box.fundArgs[0].index_summary.has_results, b.key === 'sudden')).join('') || '<span class="fund-pick">—</span>';
        return row.querySelector('.fund-picks').innerHTML === want && row.querySelector('b').textContent === b.title;
      });
      return r;
    })()`);
  }
  console.log(JSON.stringify(out));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_multi_select_indices(tmp_path):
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
                "start": "consensus", "overview": False, "fits": True, "kept": "consensus",
                "multi": "consensus,shorten,sudden", "removed": "shorten,sudden", "closed": True,
                "after": "shorten,sudden", "follows": True,
            }
    finally:
        httpd.shutdown()
