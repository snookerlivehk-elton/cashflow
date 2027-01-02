import json
from datetime import datetime, timedelta

from conftest import seal_tail
from test_candidates import _series, _snap
from test_fund_frames import _get
from test_fund_replay_browser import _serve
from test_poller import FakeClient, _Clock

from cashflow.fetch_monitor import FetchLog, MonitoredPoller, build_report, final_check, scene_report
from cashflow.parse import HKT
from cashflow.poller import PollerConfig
from cashflow.store import JsonlSnapshotStore


def _poller(tmp_path, fixtures_dir):
    client, clock = FakeClient(fixtures_dir), _Clock(1000.0)
    wall = {"now": datetime(2026, 12, 16, 18, 38, tzinfo=HKT)}
    poller = MonitoredPoller(client, JsonlSnapshotStore(tmp_path / "s.jsonl"), PollerConfig(scenes=[1]),
                             sleep_fn=lambda _s: None, clock=clock, wall_clock=lambda: wall["now"])
    return poller, client, clock, wall


def test_logs_each_fetch(tmp_path, fixtures_dir):
    poller, client, clock, _ = _poller(tmp_path, fixtures_dir)
    poller.poll_once()
    clock.t += 5
    poller.poll_once()
    client.fail_odds_scenes = {1}
    clock.t += 5
    poller.poll_once()
    rows = poller.fetch_log.read(571)
    assert [r["api"] for r in rows] == ["timely", "rank", "odds"] * 3
    assert rows[2]["chg"] is True and rows[5]["chg"] is False and rows[2]["s"] == 1
    assert rows[-1]["ok"] is False and rows[-1]["err"] == "HTTP 502" and rows[-1]["r"] == 1
    report = build_report(poller.store, poller.combos, type("R", (), {"load": lambda *_: None})(), poller.fetch_log, 571)
    scene = report["scenes"][0]
    assert scene["failed"] == 1 and scene["reasons"] == {"HTTP 502": 1}
    assert report["timely"]["success_rate"] == 1.0


def test_logging_errors_do_not_stop_polling(tmp_path, fixtures_dir):
    poller, *_ = _poller(tmp_path, fixtures_dir)
    (tmp_path / "fetch_log").write_text("blocked")
    assert len(poller.poll_once()) == 1


def test_delay_status(tmp_path, fixtures_dir):
    poller, _, _, wall = _poller(tmp_path, fixtures_dir)
    snap = poller.poll_once()[0]
    at = datetime.fromisoformat(snap.fetched_at)
    wall["now"] = at + timedelta(seconds=10)
    assert not poller.delay_status(1, snap)["delayed"]
    wall["now"] = at + timedelta(seconds=45)
    assert poller.delay_status(1, snap)["delayed"]
    poller.meeting_active = False
    assert not poller.delay_status(1, snap)["delayed"]


def test_retention(tmp_path):
    log = FetchLog(tmp_path, keep_days=2, max_day_bytes=40)
    for d in (1, 2, 3):
        for _ in range(10):
            log.write(d, {"t": d})
    assert log.days() == [2, 3] and log.path_for(3).stat().st_size <= 40


def test_gaps_and_final_check():
    snaps = _series()
    cut = seal_tail([_snap(10 - i / 6, 1e6 + i * 100) for i in range(60) if not 20 <= i < 40])
    report = scene_report(cut, [])
    assert len(report["gaps"]) == 1 and report["gaps"][0]["sec"] == 210
    race = {"runners": [{"horse": h, "odds_win": v} for h, v in snaps[-1].win.items()],
            "payouts": {"WIN": [{"combo": "1", "amount": 30}], "PLACE": [{"combo": "1", "amount": 15}],
                        "QUINELLA": [{"combo": "2,1", "amount": 145.5}]}}
    snaps = seal_tail(snaps)
    good = final_check(snaps, [{"qin": {"1_2": 14.0}}], race)
    assert good["payouts_ok"] and good["win_ok"] and good["combo_ok"]
    assert final_check(snaps, [{"qin": {"1_2": 12.0}}], race)["combo_ok"] is False
    assert final_check(snaps, [], None)["payouts_ok"] is False


def test_endpoints(tmp_path):
    httpd, _state, _s, port = _serve(tmp_path)
    try:
        body = json.loads(_get(f"http://127.0.0.1:{port}/api/fetch-monitor")[1])
        assert body["date_id"] == 571 and body["scenes"]
        assert json.loads(_get(f"http://127.0.0.1:{port}/api/data-delay?scene=5")[1])["delayed"] is False
    finally:
        httpd.shutdown()
