import json
import shutil
import subprocess

from test_fund_frames import BROWSER
from test_fund_replay_browser import _serve

HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  const size = async (width, height, mobile) => {
    await send('Emulation.setTouchEmulationEnabled', {enabled: mobile, maxTouchPoints: 5});
    await send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile});
    await sleep(250);
  };
  const out = {};
  for (const [page, query, id] of [['history', '?page=history', 'histMoneyListBoard'], ['live', '?scene=6', 'moneyListBoard']]) {
    await size(360, 780, true);
    await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/' + query});
    let ready = false;
    for (let i = 0; i < 100 && !ready; i++) {
      await sleep(200);
      ready = await run(`typeof setSectionTab === 'function' && (setSectionTab('${page}', 'money'), !!document.querySelector('#${id} table.funds'))`);
    }
    if (!ready) throw new Error(page + ' not loaded');
    await run("flChoose('list')");
    const cols = () => run(`document.querySelector('#${id} thead tr').cells.length`);
    const r = {phone: await cols()};
    r.fits = await run(`(() => { const w = document.querySelector('#${id} .fund-wrap'); return !w.textContent.includes("3'") && w.scrollWidth <= w.clientWidth && (flOpen(fundLayout('${page}' === 'history'), 'help'), !!document.querySelector('#${id} .fund-pools')); })()`);
    r.sorted = await run(`(() => {
      const box = document.getElementById('${id}');
      box.querySelector('[data-fund-sort="odds_win"]').click();
      const s = fundSortState(${page === 'history'});
      const want = fundSortedRows(box.fundArgs[0].rows, s).map((x) => x.horse).join();
      return s.key === 'odds_win' && want === Array.from(box.querySelectorAll('tbody tr')).map((x) => x.dataset.horse).join();
    })()`);
    r.other = [];
    for (const [w, h, m] of [[780, 360, true], [568, 320, true], [744, 1133, true], [1133, 744, true], [1280, 900, false], [500, 900, false]]) {
      await size(w, h, m);
      r.other.push(await cols());
    }
    await size(390, 844, true);
    r.back = await cols();
    out[page] = r;
  }
  out.odds = await run("[999, '999', 12, 9, 4.5].map(fmtFundOddsShort).join()");
  console.log(JSON.stringify(out));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_compact_table_only_on_upright_phones(tmp_path):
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
        assert out.pop("odds") == "999,999,12,9.0,4.5"
        for page in ("history", "live"):
            assert out[page] == {"phone": 5, "fits": True, "sorted": True, "other": [11] * 6, "back": 5}
    finally:
        httpd.shutdown()
