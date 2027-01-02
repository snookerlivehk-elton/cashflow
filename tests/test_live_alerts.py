import json
import shutil
import subprocess
from datetime import datetime
from urllib.parse import quote

from test_fund_frames import BROWSER, _get, _store
from test_fund_replay_browser import _serve

from cashflow import live_alerts as la
from cashflow.flow_trend import FlowTrend, picks_at
from cashflow.parse import HKT

POST = 1_800_000_000.0


def _iso(t):
    return datetime.fromtimestamp(t, HKT).isoformat()


def _race(move_at=-900, horse="5", to=3.0, combo=False, drop=None):
    base = {"1": 4.0, "2": 6.0, "3": 8.0, "4": 10.0, "5": 12.0, "6": 14.0, "7": 16.0, "8": 25.0}
    frames = []
    for i in range(180):
        rel = -1800 + i * 10
        k = min(max((rel - move_at) / 60, 0.0), 1.0)
        win = dict(base)
        win[horse] = round(base[horse] + (to - base[horse]) * k, 1)
        if drop and rel >= drop[0]:
            del win[drop[1]]
        f = {"t": POST + rel, "win": win, "pla": {h: round(1 + v / 4, 1) for h, v in win.items()},
             "pool_win": 2e6 + i * 6e4, "pool_pla": 2e6 + i * 6e4}
        if combo:
            money = {h: 100.0 * (1 + k if h == horse else 1) for h in win}
            f["combo"] = {"QIN": money, "QPL": dict(money)}
        frames.append(f)
    return frames


def _signals(frames):
    m = FlowTrend(frames, POST, live=True, scaled=True)
    m.scheduled = True
    stamps = [_iso(t) for t in m.times]
    return la._trend_signals(m, stamps, picks_at(m, stamps, sealed=False))


def _kinds(signals, horse=None):
    return [s["kind"] for s in signals if horse is None or s["horse"] == horse]


def test_trend_signals():
    got = _signals(_race(combo=True))
    kinds = _kinds(got, "5")
    assert {"jump", "green", "combo", "favourite"} <= set(kinds)
    assert kinds.count("green") == 1 and kinds.count("combo") == 1
    picks = [s for s in got if s["kind"] == "picks"]
    assert len(picks) == 1 and picks[0]["t"] == POST - 600
    green = next(s for s in got if s["kind"] == "green")
    assert green["t"] >= POST - 900 + la.GREEN_HOLD


def test_quiet_race_only_has_picks():
    assert _kinds(_signals(_race(to=12.0))) == ["picks"]
    assert _signals([dict(_race()[0], t=POST - 4000)]) == []


def test_outsider_and_withdrawal():
    got = _signals(_race(move_at=-400, horse="8", to=8.0, drop=(-200, "7")))
    out = next(s for s in got if s["kind"] == "outsider")
    assert out["horse"] == "8" and "冷門" in out["title"]
    gone = [s for s in got if s["kind"] == "withdrawn"]
    assert len(gone) == 1 and gone[0]["title"] == "7 號退出" and gone[0]["priority"] == 0


def _big(horse, t, **kw):
    return {"horse": horse, "t": POST + t, "known": _iso(POST + t + 5), "amount": 1.5e6, "sec": 30.0,
            "o1": 5.0, "o2": 4.0, **kw}


def test_big_inflow_rules():
    got = la._big_signals([
        _big("1", 0), _big("2", 0, amount=9e5), _big("1", 60), _big("1", 200),
        _big("3", 300, amount=2e5), _big("3", 400, sec=120.0), _big("3", 500, o2=4.9), _big("3", 600, o1=None),
    ])
    assert [(s["horse"], s["t"] - POST) for s in got] == [("1", 5), ("1", 205)]
    assert got[0]["text"] == "30 秒約 150 萬，獨贏 5→4（另有 1 匹）"


def _sig(kind, t, horse):
    return la._signal(kind, POST + t, _iso(POST + t), horse, kind, "x")


def test_merge_group_and_limit():
    got = la.merge_signals([_sig("green", 0, "1"), _sig("jump", 20, "1"), _sig("green", 30, "2"),
                            _sig("green", 35, "3"), _sig("green", 100, "1")])
    assert [a["horses"] for a in got] == [["1"], ["2", "3"], ["1"]]
    assert got[0]["priority"] == 1 and got[0]["extras"][0]["upgrade"]
    cut = la.alerts_until(got, _iso(POST + 32))
    assert [a["horses"] for a in cut] == [["1"], ["2"]]
    assert la.alerts_until(got, _iso(POST + 10))[0]["priority"] == 2

    many = la.merge_signals([_sig("big", i, str(i)) for i in range(6)] + [_sig("picks", 10, None), _sig("big", 70, "9")])
    assert [a["pop"] for a in many] == [True] * 4 + [False, False, True, True]


def test_replay_matches_live(tmp_path):
    snaps = _store(tmp_path).load_scene(5, date_id=571)
    full = la.build_alerts(snaps)
    assert full["sealed"] and full["alerts"]
    assert la.build_alerts([])["alerts"] == []
    part = la.build_alerts(snaps[: len(snaps) * 3 // 4])
    assert part["alerts"] == la.alerts_until(full["alerts"], part["as_of"])


def test_endpoint(tmp_path):
    httpd, _state, _s, port = _serve(tmp_path)
    try:
        url = f"http://127.0.0.1:{port}/api/alerts?scene=6"
        now = json.loads(_get(url)[1])
        assert now["date_id"] == 571 and not now["sealed"] and now["alerts"][0]["kind"] == "picks"
        assert json.loads(_get(url + "&at=" + quote("2026-12-16T20:49:00+08:00"))[1])["alerts"] == []
        assert json.loads(_get(url.replace("=6", "=9"))[1])["alerts"] == []
    finally:
        httpd.shutdown()


HEAD = BROWSER[: BROWSER.index("  await send('Page.navigate'")]
BODY = r"""
  await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/?scene=6'});
  await sleep(300);
  for (let i = 0; i < 100; i++) {
    await sleep(200);
    if (await run(`typeof alertViews !== 'undefined' && alertViews.live && alertViews.live.loaded && !!document.querySelector('#flowTrend .trend-bar')`)) break;
  }
  console.log(JSON.stringify(await run(`(async () => {
    const v = alertViews.live, r = {};
    const wait = (ms) => new Promise((f) => setTimeout(f, ms));
    v.busy = true; // hold off real reloads
    const now = Date.parse(v.data.as_of) / 1000;
    let n = 0;
    const mk = (age, p, h) => ({id: 'a' + (++n), kind: 'green', first_priority: p || 2, priority: p || 2, t: now - age, at: v.data.as_of,
      horses: [h || '2'], title: 'T' + n, text: 'x', brief: 'b', group: 'g', pop: true, extras: []});
    const list = [mk(300), mk(100), mk(5)];
    const feed = () => takeAlerts(v, {alerts: list.slice(), sealed: false, now});
    sessionStorage.clear(); v.seen = new Set(); v.loaded = false; v.catchUp = true;
    feed();
    r.enter = v.cur && v.cur.id === 'a3' && !v.queue.length && v.pop.parentNode.id === 'flowTrend';
    const card = flowTrends.live.el.querySelector('.trend-card'), grid = card.querySelector('.trend-grid');
    const fits = () => { const p = v.pop.getBoundingClientRect(), c = card.getBoundingClientRect();
      return Math.abs(p.width - c.width) < 2 && p.bottom <= card.querySelector('.trend-picks, .trend-grid').getBoundingClientRect().top; };
    const y0 = grid.getBoundingClientRect().top;
    r.header = fits() && Math.abs(v.pop.getBoundingClientRect().top - card.getBoundingClientRect().top) < 1;
    const keep = v.cur.text;
    v.cur.text = '很長的內容'.repeat(80); paintAlertPop(v);
    r.tall = fits() && grid.getBoundingClientRect().top === y0;
    v.cur.text = keep; paintAlertPop(v);
    v.pop.querySelector('.alert-body').click();
    r.focus = !v.cur && flowTrends.live.horse === '2';
    feed();
    r.dedup = !v.cur;
    list.push(mk(0, 2)); feed();
    list.push(mk(0, 1)); feed();
    r.queued = v.cur.id === 'a4' && v.queue.length === 1;
    await wait(2300);
    r.preempt = v.cur.id === 'a5';
    v.pop.dispatchEvent(new MouseEvent('mousemove', {movementX: 3}));
    r.pause = v.paused;
    v.pop.dispatchEvent(new Event('mouseleave'));
    v.left = 50; alertArm(v); await wait(600);
    r.expire = !v.cur && !v.pop.isConnected;
    list.push(Object.assign(mk(0), {pop: false})); feed();
    r.limit = !v.cur && v.unread === 1;
    v.catchUp = true; list.push(mk(60), mk(50)); feed();
    r.missed = v.cur.missed && v.cur.title.includes('2 則');
    v.pop.querySelector('.alert-body').click();
    r.open = v.fold.open && v.unread === 0;
    v.el.querySelector('.alert-mute').click();
    list.push(mk(0)); feed();
    r.mute = !v.cur && v.list.children.length === list.length;
    v.el.querySelector('.alert-mute').click();
    const frames = v.data.timeline.frames;
    const at = (i) => Date.parse(frames[i]) / 1000;
    takeAlerts(v, {alerts: [Object.assign(mk(0), {t: at(3), at: frames[3]})], sealed: false, now});
    alertClear(v);
    await fundTimelineState(false).go(2, null);
    r.before = v.list.querySelectorAll('button').length === 0 && !v.cur;
    document.querySelector('#moneyListBoard [data-fund-step="1"]').click();
    for (let i = 0; i < 50 && !v.cur; i++) await wait(100);
    r.step = !!v.cur && v.list.querySelectorAll('button').length === 1;
    await fundTimelineState(false).go(1, null);
    await fundTimelineState(false).go(5, null);
    r.jump = !v.cur;
    resetAlerts(false);
    r.reset = v.el.hidden && !v.alerts.length;
    return r;
  })()`)));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_popup_in_browser(tmp_path):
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
        got = json.loads(proc.stdout)
        assert len(got) == 17 and not [k for k, ok in got.items() if not ok]
    finally:
        httpd.shutdown()
