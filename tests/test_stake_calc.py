import json
import shutil
import subprocess
import urllib.error

import pytest
from test_fund_frames import BROWSER, _get, _store
from test_fund_replay_browser import _serve

from cashflow.combo_store import ComboStore, default_combo_dir
from cashflow.stake_calc import calculate, combinations_for, race_odds, split_stakes
from cashflow.store import JsonlSnapshotStore

ROW = {"qin": {"1_8": 10, "8_11": 12, "8_13": 20, "6_8": 26, "8_10": 27},
       "qpl": {"1_8": 4.7, "8_11": 4.8, "8_13": 7.5, "6_8": 9.2, "8_10": 7.7}}
LEGS = ["1", "11", "13", "6", "10"]


def test_combinations():
    assert combinations_for("8", ["10", "1", "8"]) == ["1_8", "8_10"]
    assert combinations_for(None, ["3", "1", "2"]) == ["1_2", "1_3", "2_3"]


def test_stakes_even_out_within_budget():
    odds = [10, 12, 20, 26, 27]
    stakes = split_stakes(odds, 5005)
    assert sum(stakes) == 5000 and all(s % 10 == 0 for s in stakes)
    pays = [s * o for s, o in zip(stakes, odds)]
    assert max(pays) / min(pays) < 1.03
    tight = split_stakes([2, 500, 800], 50)
    assert sum(tight) == 50 and min(tight) == 10


def test_qin_result():
    out = calculate(ROW, mode="QIN", banker="8", legs=LEGS, budget=5005)
    part = out["pools"][0]
    assert out["total"] == 5000 and out["left"] == 5
    assert part["inverse_sum"] == pytest.approx(0.3088, abs=1e-3) and not part["loss"] and part["multi"] is None


def test_qpl_and_both():
    part = calculate(ROW, mode="QPL", banker="8", legs=LEGS, budget=5000)["pools"][0]
    assert part["multi"]["hits"] == 2 and part["multi"]["low"] >= 2 * part["low"] - 1
    both = calculate(ROW, mode="BOTH", banker="8", legs=LEGS, budget=5010)
    assert [p["total"] for p in both["pools"]] == [2510, 2500]
    box = {"qpl": {"1_2": 2, "1_3": 2.5, "2_3": 3}}
    part = calculate(box, mode="QPL", banker=None, legs=["1", "2", "3"], budget=1000)["pools"][0]
    assert part["loss"] and part["multi"]["hits"] == 3


def test_errors_and_capped():
    assert calculate(ROW, mode="QIN", banker="8", legs=LEGS, budget=40)["min_budget"] == 50
    assert calculate(ROW, mode="QIN", banker="8", legs=[], budget=500)["error"]
    assert calculate(ROW, mode="QIN", banker="8", legs=LEGS, budget=0)["error"]
    assert calculate({"qin": {}}, mode="QPL", banker="8", legs=LEGS, budget=500)["error"]
    row = {"qin": {"1_2": 5, "1_3": 999}}
    part = calculate(row, mode="QIN", banker="1", legs=["2", "3", "4"], budget=500)["pools"][0]
    assert part["dropped"] == ["1_3"] and part["missing"] == ["1_4"] and len(part["rows"]) == 1
    part = calculate(row, mode="QIN", banker="1", legs=["2", "3"], budget=500, include=["QIN:1_3"])["pools"][0]
    assert part["rows"][1]["capped"] and not part["dropped"]


def test_race_choice(tmp_path):
    assert not race_odds(JsonlSnapshotStore(tmp_path / "s.jsonl"), live_date=None, live=False)[0]["available"]
    store = _store(tmp_path)
    live, _ = race_odds(store, live_date=571, live=True, scene=5)
    assert live["available"] and not live["trial"] and len(live["horses"]) == 3
    assert not race_odds(store, live_date=572, live=False, scene=1)[0]["available"]
    assert not race_odds(store, live_date=572, live=False, scene=5, follow=True)[0]["available"]
    same, _ = race_odds(store, live_date=571, live=False, scene=5, follow=True)
    assert same["trial"] and not same["live"] and same["scene_num"] == 5
    off, _ = race_odds(store, live_date=572, live=False)
    assert (off["date_id"], off["scene_num"], off["trial"]) == (571, 5, True)
    combos = ComboStore(default_combo_dir(store.path))
    first = combos.load_scene(571, 5)[0]
    locked, _ = race_odds(store, live_date=571, live=True, date_id=571, scene=5, at=first["fetched_at"])
    assert locked["fetched_at"] == first["fetched_at"]
    combos.compress_days([571])
    assert race_odds(store, live_date=None, live=False)[0]["fetched_at"] == live["fetched_at"]


def test_new_meeting_never_serves_old_odds(tmp_path):
    store = _store(tmp_path)
    for day in (572, None):
        for ask in ({"scene": 5}, {"date_id": 571, "scene": 5}):
            body, row = race_odds(store, live_date=day, live=True, **ask)
            assert row is None and not body["available"] and body["stale"] == ("date_id" in ask)
    combos = ComboStore(default_combo_dir(store.path))
    combos.append({"fetched_at": "2027-01-04T12:00:00+08:00", "date_id": 572, "scene_num": 2, "qin": {"1_2": 5.0}})
    body, _ = race_odds(store, live_date=572, live=True, scene=5)
    assert not body["available"] and body["scenes"] == [2]
    assert race_odds(store, live_date=572, live=True, date_id=571, scene=5)[0]["stale"]
    assert race_odds(store, live_date=572, live=True, scene=2)[0]["date_id"] == 572
    assert race_odds(store, live_date=572, live=False, date_id=571, scene=5)[0]["stale"]


def _with_combos(tmp_path):
    httpd, state, store, port = _serve(tmp_path)
    combos = ComboStore(default_combo_dir(store.path))
    for scene in (5, 6):
        snap = store.load_scene(scene, date_id=571)[-1]
        combos.append({"fetched_at": snap.fetched_at, "date_id": 571, "scene_num": scene,
                       "pool": {"QIN": 1e6, "QPL": 1e6},
                       "qin": {"1_2": 4.0, "1_3": 8.0, "2_3": 999.0}, "qpl": {"1_2": 1.8, "1_3": 2.0, "2_3": 2.5}})
    return httpd, state, port


def test_endpoint(tmp_path):
    httpd, state, port = _with_combos(tmp_path)
    url = f"http://127.0.0.1:{port}/api/stake-calc"
    try:
        state.poller.meeting_active = False
        body = json.loads(_get(url + "?scene=5")[1])
        assert body["trial"] and body["scene_num"] == 5 and body["scenes"] == [5, 6]
        body = json.loads(_get(url + "?date_id=571&scene=5&pool=QIN&banker=1&legs=2,3&budget=600")[1])
        assert [r["stake"] for r in body["result"]["pools"][0]["rows"]] == [400, 200]
        with pytest.raises(urllib.error.HTTPError):
            _get(url + "?pool=X")
    finally:
        httpd.shutdown()


BODY = r"""
  await send('Emulation.setDeviceMetricsOverride', {width: 360, height: 800, deviceScaleFactor: 1, mobile: true});
  await send('Page.navigate', {url: 'http://127.0.0.1:' + port + '/?scene=5'});
  await sleep(500);
  for (let i = 0; i < 100; i++) { if (await run("typeof state !== 'undefined' && state.scene != null && !!document.querySelector('#liveSectionTabs button')")) break; await sleep(200); }
  console.log(JSON.stringify(await run(`(async () => {
    const wait = (ms) => new Promise((f) => setTimeout(f, ms));
    const until = async (fn) => { for (let i = 0; i < 100 && !fn(); i++) await wait(100); return !!fn(); };
    const q = (s) => document.querySelector(s), tap = (s) => q(s).click();
    const go = async () => { tap('[data-calc=run]'); await until(() => !calc.busy); };
    tap('#liveSectionTabs [data-section=calc]');
    await until(() => q('[data-calc-horse]'));
    const r = {off: !q('#calcScene') && calc.data.trial && calc.data.scene_num === 5};
    tap('#sceneNav [data-scene="6"]');
    r.follows = await until(() => calc.data && calc.data.scene_num === 6);
    setSectionTab('live', 'money'); tap('#sceneNav [data-scene="5"]'); setSectionTab('live', 'calc');
    r.follows = r.follows && await until(() => calc.data && calc.data.scene_num === 5 && !!q('[data-calc-horse]'));
    tap('[data-calc-horse="1"]'); tap('[data-calc-horse="2"]'); tap('[data-calc-horse="3"]');
    await go();
    r.dropped = !!q('[data-calc-add="QIN:2_3"]') && document.querySelectorAll('.calc-table tbody tr').length === 2;
    tap('[data-calc-add]'); await until(() => !calc.busy);
    r.added = document.querySelectorAll('.calc-table tr.capped').length === 1;
    tap('[data-calc-horse="1"]');
    r.banker = q('#calcPick').textContent === '1 > 2+3' && q('#calcOut').textContent.includes('選擇已更改');
    tap('[data-calc-mode=BOTH]'); await go();
    r.both = document.querySelectorAll('.calc-table').length === 2;
    r.fits = document.documentElement.scrollWidth <= 360;
    const inp = q('#calcBudget'); inp.value = '20'; inp.dispatchEvent(new Event('input', {bubbles: true}));
    await go();
    r.short = q('#calcOut').textContent.includes('本金不足');
    tap('[data-calc=clear]');
    r.cleared = q('[data-calc=run]').disabled;
    tap('[data-calc-horse="1"]'); tap('[data-calc-horse="2"]'); await go();
    await fetch('/_newday');
    await calcWatch(); await until(() => calc.data);
    r.moved = !calc.result && !calc.data.available && !calc.legs.length && q('#calcBody').textContent.includes('暫時未有組合賠率');
    await fetch('/_odds');
    await calcWatch();
    r.arrived = calc.data.available && calc.data.date_id === 572 && !calc.data.trial;
    return r;
  })()`)));
  child.kill(); process.exit(0);
})().catch((e) => { console.error(e); child.kill(); process.exit(1); });
"""


def test_browser(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome or not shutil.which("node"):
        return
    httpd, state, port = _with_combos(tmp_path)
    state.poller.meeting_active = False
    base = httpd.RequestHandlerClass

    class Handler(base):
        def do_GET(self):
            if self.path == "/_newday":
                state.poller.date_id, state.poller.meeting_active = 572, True
            elif self.path == "/_odds":
                ComboStore(default_combo_dir(state.store.path)).append(
                    {"fetched_at": "2027-01-04T12:00:00+08:00", "date_id": 572, "scene_num": 5, "qin": {"1_2": 5.0}})
            else:
                return super().do_GET()
            self._json(200, {})

    httpd.RequestHandlerClass = Handler
    try:
        script = tmp_path / "c.js"
        script.write_text(BROWSER[: BROWSER.index("  await send('Page.navigate'")] + BODY, encoding="utf-8")
        proc = subprocess.run(["node", str(script), chrome, str(port), str(tmp_path / "c")],
                              capture_output=True, text=True, timeout=90)
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert all(out.values()), out
    finally:
        httpd.shutdown()
