import json
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_poller import FakeClient, _Clock

from cashflow import poller as poller_mod
from cashflow.client import J18Client, RateLimited, parse_retry_after
from cashflow.parse import HKT
from cashflow.poller import Poller, PollerConfig, retry_waits
from cashflow.store import JsonlSnapshotStore


def _poller(tmp_path, fixtures_dir, scenes=(1,), at=(18, 20), **cfg):
    client, clock, sleeps = FakeClient(fixtures_dir), _Clock(1000.0), []
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    poller = Poller(client, store, PollerConfig(scenes=list(scenes), **cfg), sleep_fn=sleeps.append,
                    clock=clock, wall_clock=lambda: datetime(2026, 12, 16, *at, tzinfo=HKT))
    return poller, client, clock, sleeps


@pytest.mark.parametrize("at,gap,waits,limit", [
    ((18, 38), 5.0, [0.5], 3.0), ((18, 39), 3.05, [0.5], 3.0), ((18, 20), 15.0, [1.0, 2.0], 3.0), ((10, 0), 300.0, [1.0, 3.0, 6.0], 8.0)])
def test_retries_then_next_schedule(tmp_path, fixtures_dir, at, gap, waits, limit):
    poller, client, clock, sleeps = _poller(tmp_path, fixtures_dir, at=at)
    limits = []
    client.set_timeout = limits.append
    assert len(poller.poll_once()) == 1
    assert limit in limits
    life = poller.runtime[1].lifecycle
    for kind in ("rank", "odds"):
        setattr(client, f"fail_{kind}_scenes", {1})
        before = getattr(client, f"{kind}_calls")
        sleeps.clear()
        clock.t += gap
        assert poller.poll_once() == []
        assert getattr(client, f"{kind}_calls") == before + 1 + len(waits)
        assert sleeps == waits
        assert poller.runtime[1].lifecycle == life
        assert poller.next_sleep_seconds() == gap
        setattr(client, f"fail_{kind}_scenes", set())
    assert poller.store.count() == 1
    clock.t += gap
    assert len(poller.poll_once()) == 1


@pytest.mark.parametrize("gap,count", [(2, 1), (5, 1), (10, 2), (15, 2), (120, 3)])
def test_retry_time_stays_within_interval(tmp_path, fixtures_dir, gap, count):
    assert len(retry_waits(gap)) == count
    poller, client, clock, _ = _poller(tmp_path, fixtures_dir)
    poller.sleep_fn = lambda sec: setattr(clock, "t", clock.t + sec)
    limits = []
    client.set_timeout = limits.append

    def hang():
        clock.t += limits[-1]
        raise TimeoutError("timed out")

    poller._begin_round(gap)
    start = clock.t + poller_mod.fetch_timeout(gap)
    with pytest.raises(TimeoutError):
        poller._fetch(hang)
    assert clock.t - start <= gap


def test_retry_success_and_timely_give_up(tmp_path, fixtures_dir):
    poller, client, clock, sleeps = _poller(tmp_path, fixtures_dir, at=(10, 0))
    real, calls = client.fetch_timely, []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("timed out")
        return real()

    client.fetch_timely = flaky
    assert len(poller.poll_once()) == 1 and len(calls) == 2
    client.fetch_timely = real
    client.fail_timely = True
    clock.t += 300
    before = client.timely_calls
    assert poller.poll_once() == []
    assert client.timely_calls == before + 4
    assert poller.next_sleep_seconds() == 300.0


def test_rate_limit_pauses_every_request(tmp_path, fixtures_dir):
    poller, client, clock, sleeps = _poller(tmp_path, fixtures_dir)
    poller.poll_once()
    calls = []

    def limited(wait):
        def call(_n):
            calls.append(wait)
            raise RateLimited("HTTP 429", wait)
        return call

    client.fetch_rank = limited(30.0)
    clock.t += 15
    assert poller.poll_once() == []
    assert calls == [30.0] and poller.next_sleep_seconds() == 30.0
    timely = client.timely_calls
    clock.t += 10
    poller.poll_once()
    assert client.timely_calls == timely
    clock.t += 20
    client.fetch_rank = limited(1.0)
    poller.poll_once()
    assert calls == [30.0, 1.0, 1.0, 1.0] and sleeps == [1.0, 2.0]


def test_slow_scene_does_not_hold_later_cycles(tmp_path, fixtures_dir, monkeypatch):
    monkeypatch.setattr(poller_mod, "CYCLE_WAIT_SEC", 0.3)
    poller, client, clock, _ = _poller(tmp_path, fixtures_dir, scenes=(1, 2), detach_slow_scenes=True)
    hold = threading.Event()
    client.block_rank_scenes = {2: hold}
    assert [s.scene_num for s in poller.poll_once()] == [1]
    clock.t += 300
    assert [s.scene_num for s in poller.poll_once()] == [1]
    hold.set()
    poller._inflight[2].result(timeout=5)
    assert len(poller.store.load_scene(2)) == 1


@pytest.fixture
def server():
    state = {"mode": "ok"}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            mode = state["mode"]
            if mode == "429":
                self.send_response(429)
                self.send_header("Retry-After", "7")
                self.end_headers()
                return
            body = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                if mode == "drip":
                    for b in body:
                        self.wfile.write(bytes([b]))
                        self.wfile.flush()
                        time.sleep(0.1)
                elif mode == "cut":
                    self.wfile.write(body[:4])
                else:
                    self.wfile.write(body)
            except OSError:
                pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield state, J18Client(f"http://127.0.0.1:{httpd.server_address[1]}")
    httpd.shutdown()


def test_client_limits(server):
    state, client = server
    client.set_timeout(0.3)
    assert client.fetch_timely() == {"ok": True}
    state["mode"] = "429"
    with pytest.raises(RateLimited) as err:
        client.fetch_timely()
    assert err.value.retry_after == 7.0
    state["mode"] = "drip"
    with pytest.raises(TimeoutError):
        client.fetch_timely()
    state["mode"] = "cut"
    with pytest.raises(ConnectionError):
        client.fetch_timely()
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0.0
    assert parse_retry_after("soon") is None


@pytest.mark.parametrize("at,gap", [((18, 38), 5.0), ((18, 39), 3.05)])
def test_final_minutes_wait_full_interval_even_for_focus(tmp_path, fixtures_dir, at, gap):
    from cashflow.anomalies import nominal_gap_sec
    from cashflow.fetch_monitor import gap_limit
    from cashflow.lifecycle import ui_refresh_seconds

    poller, client, clock, _ = _poller(tmp_path, fixtures_dir, at=at)
    poller.focus_scene = 1
    snap = poller.poll_once()[0]
    assert poller.next_sleep_seconds() == gap
    assert poller._scene_budget(1, gap) == 2.0
    clock.t += gap - 0.5
    assert poller.poll_once() == []
    clock.t += 0.6
    assert len(poller.poll_once()) == 1
    assert ui_refresh_seconds("NEAR", minutes_to_post=0.5) == 3.05
    assert ui_refresh_seconds("NEAR", minutes_to_post=2) == 5
    assert gap_limit(3.05) == gap_limit(2.0)
    post = datetime.fromisoformat(snap.fetched_at)
    assert nominal_gap_sec(snap, 30, post_dt=post) == 2.0
    assert poller.refresh_too_soon(1)
