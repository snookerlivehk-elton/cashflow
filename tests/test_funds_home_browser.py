import json
import shutil
import subprocess

from test_fund_frames import BROWSER, _get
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
      const v = alertViews.live;
      for (let i = 0; i < 50 && !v.loaded; i++) await new Promise((r) => setTimeout(r, 100));
      const at = v.data.as_of;
      const one = (h, n) => ({id: 'x' + n, kind: 'green', first_priority: 2, priority: 2, t: Date.parse(at) / 1000 - n, at, horses: [h], title: h + ' 號轉綠', text: '指數 70', brief: '', group: '轉綠', pop: true, extras: []});
      takeAlerts(v, {alerts: [one('2', 2), one('3', 1)], sealed: true});
      const items = Array.from($('liveAlerts').querySelectorAll('.alert-list button'));
      const list = items.length === 2 && items[0].textContent.includes('3 號轉綠') && !v.fold.open;
      items[1].click();
      await new Promise((r) => setTimeout(r, 100));
      const jump = document.querySelector('#moneyListBoard tr.ml-focus').dataset.horse === '2';
      takeAlerts(v, {alerts: [], sealed: true}); state.meetingActive = false;
      renderLiveOverview();
      const empty = $('liveAlerts').textContent.includes('暫無提醒') && !$('offdayHistoryLink').hidden;
      let copied = '';
      Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async (t) => { copied = t; }}});
      $('liveApiCopy').open = true;
      document.querySelector('[data-copy-live-board="rank"]').click();
      await new Promise((r) => setTimeout(r, 50));
      const gone = ['rankCurvePanel', 'checkpointPanel', 'curvePanel', 'consensusPanel'].every((id) => !$(id));
      const kept = ['indexShortenPanel', 'indexGapPanel', 'cumRefPanel', 'countPanel', 'liveAnomalyPanel'].every((id) => $(id) && $(id).hidden);
      const only = Array.from(new Set(tabs)).join() === 'money,calc,interval';
      const safe = ['shorten', 'curve', 'consensus'].every((id) => {
        setSectionTab('live', 'interval'); setSectionTab('live', id);
        const a = !$('moneyListPanel').hidden;
        state.sectionTab.live = id; applySectionTabs('live');
        return a && state.sectionTab.live === 'money' && !$('moneyListPanel').hidden;
      });
      HIDDEN_RACE_TABS.splice(HIDDEN_RACE_TABS.indexOf('shorten'), 1);
      setSectionTab('live', 'shorten');
      const restored = !$('indexShortenPanel').hidden && !!$('indexShortenBoard').textContent;
      const hist = JSON.stringify(sectionTabsFor('history').slice(0, -1)) === JSON.stringify(sectionTabsFor('live').filter((t) => t.id !== 'calc')) && sectionTabsFor('history').pop().id === 'returns';
      setSectionTab('live', 'interval'); setSectionTab('live', 'overview');
      return [home, list, jump, empty, copied.endsWith('/api/v1/live-picks?board=rank&scene=6'), !$('moneyListPanel').hidden, gone, kept, only, safe, restored, hist];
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
        assert json.loads(proc.stdout) == [[True] * 12] * 2
    finally:
        httpd.shutdown()


HIST = r"""
  await send('Page.addScriptToEvaluateOnNewDocument', {source: `window.calls = []; const f0 = window.fetch; window.fetch = (...a) => { calls.push(String(a[0])); return f0(...a); };`});
  await send('Page.enable');
  await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/?page=history'});
  for (let i = 0; i < 100; i++) {
    await sleep(200);
    if (await run(`typeof histIndexFrames !== 'undefined' && !!histIndexFrames.rank && !!histIndexFrames.board && alertViews.hist.loaded && !!document.querySelector('#histMoneyListBoard table.funds')`)) break;
  }
  console.log(JSON.stringify(await run(`(async () => {
    const $ = (id) => document.getElementById(id);
    const names = (id) => Array.from(document.querySelectorAll('#' + id + ' > [data-section]')).map((b) => b.textContent).join();
    const r = {tabs: names('liveSectionTabs') === '資金表（展示）,J18 - 智識算,區間資金指數' && names('histSectionTabs') === '資金表（展示）,區間資金指數,模擬投注回報'
      && !$('histMoneyListPanel').hidden && !$('histRaceChrome').hidden && !!$('dayNav').children.length};
    const v = alertViews.hist;
    const frames = v.data.timeline.frames, at = frames[Math.floor(frames.length / 2)];
    takeAlerts(v, {alerts: [{id: 'h1', kind: 'green', first_priority: 2, priority: 2, t: Date.parse(at) / 1000, at, horses: ['2'], title: '2 號轉綠', text: '', brief: '', group: '轉綠', pop: true, extras: []}], sealed: true});
    document.querySelector('#histAlerts .alert-list button').click();
    for (let i = 0; i < 80 && !document.querySelector('#histMoneyListBoard tr.ml-focus'); i++) await new Promise((r) => setTimeout(r, 100));
    r.jump = document.querySelector('#histMoneyListBoard tr.ml-focus').dataset.horse === '2' && state.histFundReplayAt === at && !v.cur;
    state.histFinish = {byHorse: {'1': '1', '2': '2', '3': '3'}, withdrawn: new Set()};
    setSectionTab('history', 'interval');
    paintLiveInterval(histIndexFrames); renderIntervalCum(histIndexFrames);
    r.interval = $('histBoard').textContent.includes('賽果') && $('histIntervalCumBoard').textContent.includes('賽果')
      && $('histIntervalCumTop6').textContent.includes('合併排名指數');
    for (let i = 0; i < 50 && !histIndexFrames.latest; i++) await new Promise((f) => setTimeout(f, 100));
    document.querySelector('#histIndexTimeline [data-fund-node="T-15"]').click();
    for (let i = 0; i < 50 && !histIndexFrames.view; i++) await new Promise((f) => setTimeout(f, 100));
    r.step = $('histIntervalCumMeta').textContent.includes('T15 節點') && !indexFrames.view;
    r.quiet = !calls.some((u) => /curves|replay|hypothetical-returns|consensus/.test(u));
    document.querySelector('#histSectionTabs [data-section="returns"]').click();
    for (let i = 0; i < 50 && $('histReturnsBoard').textContent.includes('載入模擬'); i++) await new Promise((f) => setTimeout(f, 100));
    r.returns = !$('histReturnsPanel').hidden && $('histRaceChrome').hidden && calls.some((u) => u.includes('hypothetical-returns'))
      && !$('histReturnsBoard').textContent.includes('載入模擬');
    return r;
  })()`)));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_history_matches_live(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome or not shutil.which("node"):
        return
    (tmp_path / "d").mkdir()
    httpd, _state, _s, port = _serve(tmp_path / "d")
    try:
        url = f"http://127.0.0.1:{port}/api/leaderboard?scene=5"
        assert json.loads(_get(url + "&date_id=571")[1])["leaderboard"] == json.loads(_get(url)[1])["leaderboard"]
        assert json.loads(_get(url + "&date_id=999")[1])["leaderboard"] == []
        script = tmp_path / "b.js"
        script.write_text(HEAD + HIST, encoding="utf-8")
        proc = subprocess.run(["node", str(script), chrome, str(port), str(tmp_path / "c")],
                              capture_output=True, text=True, timeout=90)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout) == dict.fromkeys(["tabs", "jump", "interval", "step", "quiet", "returns"], True)
    finally:
        httpd.shutdown()
