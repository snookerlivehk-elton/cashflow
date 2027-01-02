import json
import shutil
import subprocess

from test_fund_frames import BROWSER
from test_fund_replay_browser import _serve

HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  const out = [];
  for (const width of [1280, 390]) {
    await send('Emulation.setDeviceMetricsOverride', {width, height: 800, deviceScaleFactor: 1, mobile: width < 600});
    await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/?scene=6'});
    await sleep(300);
    for (let i = 0; i < 100; i++) {
      await sleep(200);
      if (await run(`typeof state !== 'undefined' && !state.busy && !!state.liveAnomalies && !!document.querySelector('#moneyListBoard table.funds')`)) break;
    }
    out.push(await run(`(async () => {
      const $ = (id) => document.getElementById(id);
      const tabs = Array.from(document.querySelectorAll('#liveSectionTabs [data-section]')).map((b) => b.dataset.section);
      const home = tabs[0] === 'money' && !tabs.includes('overview') && !$('moneyListPanel').hidden
        && document.querySelector('#liveSectionTabs .active').dataset.section === 'money';
      state.liveAnomalies = {events: [{horse: '3', t: '2026-12-16T20:59:00+08:00', amount: 500000, large_inflow: true, odds_win_t1: 8, odds_win_t2: 7}]};
      state.liveBoard = {window: {t2: '2026-12-16T20:59:30+08:00'}, leaderboard: [
        {horse: '3', odds_t1: 8, odds_t2: 7, delta_win: 1}, {horse: '2', odds_t1: 5, odds_t2: 6, delta_win: 20000}, {horse: '1', odds_t1: 3, odds_t2: 3}]};
      renderLiveOverview();
      const items = Array.from($('liveMoveList').querySelectorAll('button'));
      const list = items.length === 2 && items[0].textContent.includes('3號 · 全彩池 · 50 · 大額') && items[1].textContent.includes('回飛');
      items[1].click();
      const jump = document.querySelector('#moneyListBoard tr.ml-focus').dataset.horse === '2';
      state.liveAnomalies = null; state.liveBoard = {leaderboard: []}; state.meetingActive = false;
      renderLiveOverview();
      const empty = $('liveMoveList').textContent.includes('這一段沒有') && !$('offdayHistoryLink').hidden;
      let copied = '';
      Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async (t) => { copied = t; }}});
      $('liveApiCopy').open = true;
      document.querySelector('[data-copy-live-board="rank"]').click();
      await new Promise((r) => setTimeout(r, 50));
      setSectionTab('live', 'interval'); setSectionTab('live', 'overview');
      return [home, list, jump, empty, copied.endsWith('/api/v1/live-picks?board=rank&scene=6'), !$('moneyListPanel').hidden];
    })()`));
  }
  console.log(JSON.stringify(out));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_funds_home(tmp_path):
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
        assert json.loads(proc.stdout) == [[True] * 6] * 2
    finally:
        httpd.shutdown()
