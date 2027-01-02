"""Poll only a meeting's own races on the sparse schedule; show race dates."""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path

from cashflow.client import J18Client
from cashflow.models import OddsSnapshot
from cashflow.parse import HKT
from cashflow.poller import Poller, PollerConfig
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, scenes_status_payload, stats_payload

FIRST_POST = datetime(2026, 12, 29, 18, 40, tzinfo=HKT)


def _post(scene: int) -> datetime:
    return FIRST_POST + timedelta(minutes=30 * (scene - 1))


class NineRaceClient(J18Client):
    def __init__(self, *, scene_count: int | None = 9, helper: bool = True, rank_time: bool = False):
        super().__init__()
        self.scene_count = scene_count
        self.helper = helper
        self.rank_time = rank_time
        self.rank_scenes: list[int] = []
        self.odds_scenes: list[int] = []
        self._lock = threading.Lock()

    def fetch_timely(self):
        payload = {
            "running_status": 1,
            "date_id": 575,
            "date_val": "2026-12-29",
            "scene_status": [],
            "scene_result": [],
        }
        if self.scene_count is not None:
            payload["scene_count"] = self.scene_count
        return {"data": {"data": payload}}

    def fetch_helper(self, *, all_races: bool = True):
        if not self.helper:
            return {"code": 0, "data": {}}
        return {
            "code": 0,
            "data": {
                str(n): {"title": _post(n).strftime("%Y年%m月%d日 %H:%M 跑馬地 草地")}
                for n in range(1, 10)
            },
        }

    def fetch_rank(self, scene_num: int):
        with self._lock:
            self.rank_scenes.append(scene_num)
        if scene_num > 9:
            return {"code": -1, "message": "服务器异常", "data": []}
        data = {"scene_status": 0, "date_id": 575, "time_bar": {"30": 0, "start": 0}}
        if self.rank_time:
            data["time"] = int(_post(scene_num).timestamp())
            data["racing_status"] = {str(n): 0 for n in range(1, 10)}
        return {"code": 0, "data": data}

    def fetch_odds(self, scene_num: int):
        with self._lock:
            self.odds_scenes.append(scene_num)
            odds_n = len(self.odds_scenes)
        return {
            "code": 0,
            "data": {
                "date_id": 575,
                "win": {"1": 3.0, "2": 4.0},
                "pla": {"1": 1.5, "2": 1.8},
                "pool": {"WIN": 100_000 + odds_n, "PLA": 80_000},
            },
        }


class _Time:
    def __init__(self, wall: datetime):
        self.mono = 1000.0
        self.wall = wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += timedelta(seconds=seconds)


def _poller(tmp_path, client, clock: _Time) -> Poller:
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    return Poller(
        client,
        store,
        PollerConfig(store_path=str(tmp_path / "s.jsonl"), global_min_interval=2.0),
        sleep_fn=lambda _s: None,
        clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )


def test_nine_race_meeting_does_not_poll_scenes_10_and_11(tmp_path):
    client = NineRaceClient()
    clock = _Time(FIRST_POST - timedelta(hours=5))
    poller = _poller(tmp_path, client, clock)
    assert poller.config.scenes == list(range(1, 12))
    for _ in range(3):
        written = poller.poll_once()
        assert {s.scene_num for s in written} == set(range(1, 10))
        clock.advance(poller.next_sleep_seconds())
    assert set(client.rank_scenes) == set(range(1, 10))
    assert set(client.odds_scenes) == set(range(1, 10))


def test_schedule_limits_scenes_without_scene_count(tmp_path):
    client = NineRaceClient(scene_count=None)
    poller = _poller(tmp_path, client, _Time(FIRST_POST - timedelta(hours=5)))
    poller.poll_once()
    assert set(client.rank_scenes) == set(range(1, 10))


def test_sparse_cadence_follows_five_then_two_minutes(tmp_path):
    client = NineRaceClient()
    clock = _Time(FIRST_POST - timedelta(minutes=200))
    poller = _poller(tmp_path, client, clock)

    assert len(poller.poll_once()) == 9
    assert poller.next_sleep_seconds() == 300.0
    clock.advance(299.0)
    assert poller.poll_once() == []
    clock.advance(1.0)
    assert len(poller.poll_once()) == 9

    # Every race is now inside T-120 to T-30 only if posts are close together.
    poller.schedule = {n: FIRST_POST + timedelta(minutes=n - 1) for n in range(1, 10)}
    clock.advance((FIRST_POST - timedelta(minutes=100) - clock.wall).total_seconds())
    assert len(poller.poll_once()) == 9
    assert poller.next_sleep_seconds() == 120.0
    clock.advance(119.0)
    assert poller.poll_once() == []
    clock.advance(1.0)
    assert len(poller.poll_once()) == 9

    clock.advance((FIRST_POST - timedelta(minutes=20) - clock.wall).total_seconds())
    poller.poll_once()
    assert poller.next_sleep_seconds() == 15.0


def test_rank_post_times_keep_sparse_cadence_before_helper(tmp_path):
    client = NineRaceClient(scene_count=None, helper=False, rank_time=True)
    clock = _Time(FIRST_POST - timedelta(hours=5))
    poller = _poller(tmp_path, client, clock)
    assert len(poller.poll_once()) == 9
    assert set(client.rank_scenes) == set(range(1, 10))
    assert poller.next_sleep_seconds() == 300.0


def test_unknown_skip_scenes_do_not_force_dense_rotation(tmp_path):
    client = NineRaceClient(scene_count=None, helper=False)
    clock = _Time(FIRST_POST - timedelta(hours=5))
    poller = _poller(tmp_path, client, clock)
    assert len(poller.poll_once()) == 9
    assert poller.next_sleep_seconds() == 120.0
    clock.advance(120.0)
    assert len(poller.poll_once()) == 9


def _state(tmp_path) -> AppState:
    path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(path)
    for did, day in ((574, "2026-12-26"), (575, "2026-12-29")):
        for i, stamp in enumerate(("18:00:00", "18:02:00")):
            store.append(
                OddsSnapshot(
                    fetched_at=f"{day}T{stamp}+08:00",
                    date_id=did,
                    scene_num=1,
                    win={"1": 3.0, "2": 4.0},
                    pla={"1": 1.5, "2": 1.8},
                    pool={"WIN": 100_000 + i * 5_000, "PLA": 80_000 + i * 2_000},
                    lifecycle="LATE",
                    scene_status=1,
                )
            )
    return AppState(
        store_path=str(path),
        scenes=[1],
        default_scene=1,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=2.0,
        fetch_hkjc_results=False,
    )


def test_race_date_comes_from_stored_meeting(tmp_path):
    state = _state(tmp_path)
    days = {d["date_id"]: d["race_date"] for d in state.history_payload()["days"]}
    assert days == {575: "2026-12-29", 574: "2026-12-26"}
    assert scenes_status_payload(state)["race_date"] == "2026-12-29"
    assert stats_payload(state, scene=1, date_id=574)["race_date"] == "2026-12-26"
    ops = state.ops_payload()
    assert (ops["date_id"], ops["race_date"]) == (575, "2026-12-29")
    assert {g["date_id"]: g["race_date"] for g in ops["gaps"]} == days

    state.results.save(576, {"date_id": 576, "race_date": "2027-01-01", "status": "ok", "races": {}})
    assert state.race_date_for(576) == "2027-01-01"


def _open_snap(stamp: str, **extra) -> OddsSnapshot:
    fields = dict(
        fetched_at=stamp,
        date_id=575,
        scene_num=1,
        win={"1": 3.0},
        pla={"1": 1.5},
        pool={"WIN": 1000, "PLA": 500},
        lifecycle="OPEN",
        scene_status=0,
        time_bar={"30": 0, "start": 0},
    )
    fields.update(extra)
    return OddsSnapshot(**fields)


def _empty_state(tmp_path) -> AppState:
    return AppState(
        store_path=str(tmp_path / "s.jsonl"),
        scenes=[1],
        default_scene=1,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=2.0,
        fetch_hkjc_results=False,
    )


def test_day_before_snapshots_do_not_become_the_race_date(tmp_path):
    state = _empty_state(tmp_path)
    state.store.append(_open_snap("2026-12-28T12:05:15+08:00"))
    state.store.append(_open_snap("2026-12-28T12:10:15+08:00"))
    assert state.history_payload()["days"][0]["race_date"] is None
    assert scenes_status_payload(state)["race_date"] is None
    assert state.ops_payload()["race_date"] is None

    # Viewing returns before race day stores the previous day; ignore it.
    state.returns.save(575, {"date_id": 575, "race_date": "2026-12-28", "status": "unsettled", "races": {}})
    assert state.race_date_for(575) is None

    state.store.append(_open_snap("2026-12-29T18:10:17+08:00", time_bar={"30": 1, "start": 1}))
    assert state.race_date_for(575) == "2026-12-29"


def test_poller_records_race_date_on_snapshots(tmp_path):
    client = NineRaceClient()
    poller = _poller(tmp_path, client, _Time(FIRST_POST - timedelta(hours=30)))
    written = poller.poll_once()
    assert written[0].raw_meta["race_date"] == "2026-12-29"
    assert written[0].raw_meta["post_time"] == FIRST_POST.isoformat()
    state = _empty_state(tmp_path)
    assert state.race_date_for(575) == "2026-12-29"


def test_recorded_post_time_dates_a_meeting(tmp_path):
    state = _empty_state(tmp_path)
    state.store.append(
        _open_snap("2026-12-28T12:05:15+08:00", raw_meta={"post_time": FIRST_POST.isoformat()})
    )
    assert state.race_date_for(575) == "2026-12-29"


def test_day_controls_show_day_number_and_race_date(tmp_path):
    state = _state(tmp_path)
    payloads = {
        "/api/history": state.history_payload(),
        "/api/scenes": scenes_status_payload(state),
        "/api/ops": state.ops_payload(),
        "/api/stats": stats_payload(state, scene=1, date_id=575),
        "/api/hypothetical-returns": {
            "date_id": 575,
            "meetings": [{"date_id": 575, "race_date": "2026-12-28"}],
            "race_dates": {"575": "2026-12-29"},
            "unsettled": [{"date_id": 575, "scene_num": 1}],
            "rows": [],
        },
    }
    start = PAGE_HTML.find("<script>") + len("<script>")
    script = PAGE_HTML[start : PAGE_HTML.rfind("</script>")].replace("boot();", "")
    runner = r"""
const fs = require('fs');
const script = fs.readFileSync(process.argv[2], 'utf8');
const payloads = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const els = {};
const ctx = new Proxy({}, { get: (t, k) => (k === 'measureText' ? () => ({ width: 0 }) : () => {}) });
function el(id) {
  if (!els[id]) els[id] = {
    id, innerHTML: '', textContent: '', className: '', value: '', options: [],
    hidden: false, disabled: false, checked: false, width: 640, height: 220,
    classList: { contains: () => false, toggle: () => {}, add: () => {}, remove: () => {} },
    querySelectorAll: () => [], addEventListener: () => {}, getAttribute: () => null,
    setAttribute: () => {}, removeAttribute: () => {}, closest: () => null,
    getContext: () => ctx, style: {}, dataset: {},
  };
  return els[id];
}
global.document = { getElementById: el };
global.location = { search: '', href: 'http://local/', pathname: '/' };
global.history = { replaceState: () => {} };
global.fetch = async (url) => {
  const path = String(url).split('?')[0];
  const body = payloads[path] || { scenes: [], points: [], count_board: [], live_board: [], board: null, series: null };
  return { ok: true, json: async () => body };
};
(async () => {
  require('vm').runInThisContext(script);
  state.scene = 1;
  state.cfg = { scenes: [1] };
  await refreshSceneStatus();
  await loadHistory();
  await loadHypotheticalReturns();
  await loadStatsPage();
  await loadStatsReturns();
  await loadOps();
  clearInterval(state.statsTimer);
  const out = {};
  for (const id of ['liveTune', 'dayNav', 'histMeta', 'histReturnsMeta', 'histReturnsUnsettled',
    'statsDayNav', 'statsMeta', 'statsReturnsUnsettled', 'opsCards', 'opsGaps']) {
    out[id] = el(id).innerHTML;
  }
  rememberRaceDate(580, null);
  out.unknown = raceDayLabel(580);
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "page.js").write_text(script, encoding="utf-8")
        (d / "data.json").write_text(json.dumps(payloads, ensure_ascii=False), encoding="utf-8")
        (d / "run.cjs").write_text(runner, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(d / "run.cjs"), str(d / "page.js"), str(d / "data.json")],
            capture_output=True,
            text=True,
            timeout=30,
        )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = json.loads(proc.stdout)
    assert out.pop("unknown") == "580"
    assert "overflow-x: auto" in PAGE_HTML.split(".day-nav button.active", 1)[1][:400]
    for key, html in out.items():
        assert "575 · 2026-12-29" in html, (key, html)
    for key in ("dayNav", "statsDayNav", "opsGaps"):
        assert "574 · 2026-12-26" in out[key], (key, out[key])
    assert "密封" not in PAGE_HTML
    assert "模擬投注" in PAGE_HTML
