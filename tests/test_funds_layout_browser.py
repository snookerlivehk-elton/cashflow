import json
import shutil
import subprocess

from test_fund_frames import BROWSER
from test_fund_replay_browser import _serve

HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  const size = async (width, height) => {
    await send('Emulation.setTouchEmulationEnabled', {enabled: true, maxTouchPoints: 5});
    await send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: true});
    await sleep(250);
  };
  const swipe = async (a, b, y) => {
    await send('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [{x: a, y}]});
    await send('Input.dispatchTouchEvent', {type: 'touchMove', touchPoints: [{x: b, y: y + 5}]});
    await send('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []});
    await sleep(100);
  };
  const out = [];
  for (const [page, query, key] of [['history', '?page=history', 'hist'], ['live', '?scene=6', 'live']]) {
    await size(390, 844);
    await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/' + query});
    await sleep(300);
    for (let i = 0; i < 100; i++) {
      await sleep(200);
      if (await run(`typeof fundLayouts !== 'undefined' && (setSectionTab('${page}', 'money'), !!fundLayouts['${key}'] && !!fundLayouts['${key}'].chart.querySelector('.trend-bar'))`)) break;
    }
    await run(`(async () => {
      window.L = fundLayouts['${key}']; window.R = {};
      flChoose('chart');
      const nav = fundTimelineState(L.hist);
      L.bar.querySelector('[data-fund-step="-1"]').click();
      while (nav.busy) await new Promise((f) => setTimeout(f, 20));
      window.at0 = L.box.fundArgs[0].replay_at;
      const s = L.bar.querySelectorAll('[data-fund-step]');
      R.arrows = s[0].nextElementSibling === s[1] && !!at0;
      R.chart = L.chart.offsetHeight > 0 && !L.list.offsetHeight && !L.panel.querySelector('h2').offsetHeight;
      window.scrollTo(0, L.box.getBoundingClientRect().top + scrollY);
    })()`);
    await swipe(300, 120, 300);
    await run(`(() => {
      R.swiped = L.box.dataset.flMode === 'list' && L.list.offsetHeight > 0 && !L.chart.offsetHeight && L.box.fundArgs[0].replay_at === at0;
      fundRates.data = {checkpoint: 'T-5', n_races: 9, scoring_versions: [], metrics: [{id: 'w', short_zh: '獨贏', label_zh: '獨贏', rule_zh: ''}], boards: {consensus: {w: {sample: 9, rate: 0.5, hits: 4}}}};
      renderFundBoard(...L.box.fundArgs, true);
      const hidden = !L.list.querySelector('.fund-rates');
      L.list.querySelector('.fund-index-label').click();
      R.rates = hidden && L.list.querySelector('.fund-rates').textContent.includes('50%');
      L.list.querySelector('.fund-index-label').click();
      L.bar.querySelector('.fl-q').click();
      R.help = !L.help.hidden && !!L.help.querySelector('.fund-pools') && L.help.textContent.includes('幀');
      document.body.click();
      R.closed = L.help.hidden;
      L.bar.querySelector('.fl-bell').click();
      R.log = L.bar.querySelector('.alert-log').offsetHeight > 0;
      L.bar.querySelector('.fl-bell').click();
      L.body.style.minHeight = '3000px';
      window.scrollBy(0, 600);
      R.sticky = Math.abs(L.bar.getBoundingClientRect().top) < 1;
      L.body.style.minHeight = '';
      R.fits = document.documentElement.scrollWidth <= innerWidth;
    })()`);
    await swipe(100, 300, await run(`(window.scrollTo(0, L.box.getBoundingClientRect().top + scrollY), L.list.querySelector('tbody tr').getBoundingClientRect().top + 10)`));
    await run(`R.back = L.box.dataset.flMode === 'chart'`);
    await size(820, 1180);
    await run(`R.ipad = L.box.dataset.flMode === 'chart' && L.bar.querySelector('[data-fl-tab="split"]').hidden`);
    await run(`localStorage.removeItem('cashflow.fundLayout'); flPref = 'split'`);
    await size(1180, 820);
    await run(`R.split = L.box.dataset.flMode === 'split' && L.chart.offsetHeight > 0 && L.list.offsetHeight > 0 && L.bar.offsetHeight < 60
      && document.querySelector('main').classList.contains('fl-wide') && document.documentElement.scrollWidth <= innerWidth`);
    await run(`(() => {
      const d = document.getElementById(L.box.fundArgs[3]);
      const [a, b] = Array.from(L.chart.querySelectorAll('.trend-col')).map((c) => c.dataset.trendHorse);
      const col = (h) => L.chart.querySelector('.trend-col[data-trend-horse="' + h + '"]').click();
      const row = (h) => L.list.querySelector('[data-fund-horse="' + h + '"]').click();
      const now = () => [Array.from(L.list.querySelectorAll('tr.ml-focus')).map((r) => r.dataset.horse).join(),
        Array.from(L.chart.querySelectorAll('.trend-col.picked')).map((c) => c.dataset.trendHorse).join(), !d.hidden].join();
      const on = (h) => now() === [h, h, true].join(), off = () => now() === ',,false';
      col(a); let ok = on(a);
      col(a); ok = ok && off();
      row(a); ok = ok && on(a);
      row(b); ok = ok && on(b);
      renderFundBoard(...L.box.fundArgs, true); ok = ok && now() === [b, b, false].join();
      col(b); ok = ok && off();
      col(a); row(a); ok = ok && off();
      renderFundBoard(...L.box.fundArgs, true);
      R.toggle = ok && off();
    })()`);
    await run(`setSectionTab('${page}', 'interval'); R.narrow = !document.querySelector('main').classList.contains('fl-wide'); setSectionTab('${page}', 'money');
      L.box.innerHTML = '';`);
    await sleep(50);
    await run(`R.cleared = !L.panel.classList.contains('fl-on')`);
    out.push(await run('R'));
  }
  console.log(JSON.stringify(out));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_funds_layout(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome or not shutil.which("node"):
        return
    (tmp_path / "d").mkdir()
    httpd, _state, _s, port = _serve(tmp_path / "d")
    try:
        script = tmp_path / "b.js"
        script.write_text(HEAD + BODY, encoding="utf-8")
        proc = subprocess.run(["node", str(script), chrome, str(port), str(tmp_path / "c")],
                              capture_output=True, text=True, timeout=90)
        assert proc.returncode == 0, proc.stderr
        for got in json.loads(proc.stdout):
            assert len(got) == 15 and not [k for k, ok in got.items() if not ok]
    finally:
        httpd.shutdown()
