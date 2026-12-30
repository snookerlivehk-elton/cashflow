from __future__ import annotations

import json
import subprocess
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from cashflow.changelog import (
    CURRENT_VERSION,
    LIVE_VERSION,
    MERGED_NOT_DEPLOYED,
    RELEASES,
    UNRELEASED,
    changelog_payload,
)
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, AppState, make_handler

FORBIDDEN = (
    "密封",
    "假設投注",
    "縮短",
    "拉長",
    "綜合號碼",
    "位置錢追上來",
    "突發流入次數",
    "最熱獨贏",
    "最短獨贏",
)


def test_changelog_lists_current_main_and_real_commits():
    payload = changelog_payload()
    assert payload["current_version"] == "ce33695"
    assert payload["live_version"] == "ce33695"
    assert payload["main_version"] == "22ff6b9"
    assert CURRENT_VERSION == "ce33695"
    assert LIVE_VERSION == "ce33695"
    assert payload["current"]["pr"] == 50
    versions = [item["version"] for item in RELEASES]
    assert versions[0] == "ce33695"
    assert "c5df581" not in versions
    assert "22ff6b9" not in versions
    assert len(versions) == len(set(versions))
    repo = Path(__file__).resolve().parents[1]
    for item in RELEASES:
        assert item["date"]
        assert item["version"]
        assert item["summary"]
        subprocess.check_call(
            ["git", "cat-file", "-e", item["version"] + "^{commit}"],
            cwd=repo,
        )
        merged = subprocess.check_output(
            ["git", "merge-base", "--is-ancestor", item["version"], "ce33695"],
            cwd=repo,
        )
        assert merged == b""
    pending = {item["pr"]: item for item in MERGED_NOT_DEPLOYED}
    assert set(pending) == {52, 53}
    assert pending[53]["version"] == "22ff6b9"
    assert pending[52]["version"] == "c5df581"
    assert pending[53]["status"] == "已合入 main，尚未部署"
    assert pending[52]["status"] == "已合入 main，尚未部署"
    subprocess.check_call(
        ["git", "merge-base", "--is-ancestor", "22ff6b9", "HEAD"],
        cwd=repo,
    )
    subprocess.check_call(
        ["git", "merge-base", "--is-ancestor", "c5df581", "HEAD"],
        cwd=repo,
    )
    for word in ("封盤", "模擬投注", "市場熱門對照", "落飛", "回飛"):
        blob = json.dumps(payload, ensure_ascii=False)
        assert word in blob
    blob = json.dumps(payload, ensure_ascii=False)
    for word in FORBIDDEN:
        assert word not in blob


def test_unreleased_work_is_not_marked_live():
    payload = changelog_payload()
    live_versions = {item["version"] for item in payload["releases"]}
    open_prs = {item["pr"] for item in UNRELEASED}
    assert 52 not in open_prs
    assert 53 not in open_prs
    assert {15, 13, 17, 21, 23, 24} <= open_prs
    for item in payload["unreleased"]:
        assert item["status"] == "未上線"
        assert item["pr"] not in {row.get("pr") for row in payload["releases"]}
        if item["pr"] in {15, 13, 17}:
            assert item["version"] not in live_versions
    deployed = {item["pr"]: item for item in payload["merged_not_deployed"]}
    assert set(deployed) == {52, 53}
    for item in deployed.values():
        assert item["status"] == "已合入 main，尚未部署"
        assert "已上線" not in item["status"]
        assert item["version"] not in live_versions
    assert payload["closed_unmerged"][0]["pr"] == 51
    assert "未合入" in payload["closed_unmerged"][0]["status"]


def test_versions_page_and_api(tmp_path):
    store_path = tmp_path / "s.jsonl"
    JsonlSnapshotStore(store_path)
    state = AppState(
        store_path=str(store_path),
        scenes=[1],
        default_scene=1,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        fetch_hkjc_results=False,
    )
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        page = conn.getresponse().read().decode()
        assert 'data-page="versions"' in page
        assert ">版本<" in page
        assert 'id="view-versions"' in page
        assert "changelogCurrent" in page
        assert "ce33695" in page
        assert "c5df581" in page
        assert "22ff6b9" in page
        assert "尚未部署" in page
        assert "未上線" in page
        assert "PR 53" in page
        assert "PR 52" in page
        assert "目前線上版本" in page
        assert "市場熱門對照" in page
        assert "模擬投注" in page
        assert "落飛" in page
        assert "回飛" in page
        assert "封盤" in page
        for word in FORBIDDEN:
            assert word not in page
        assert "<!--CHANGELOG_SECTION-->" not in page
        assert "page === 'versions'" in PAGE_HTML

        conn.request("GET", "/api/changelog")
        res = conn.getresponse()
        payload = json.loads(res.read())
        assert res.status == 200
        assert payload["current_version"] == "ce33695"
        assert payload["releases"][0]["version"] == "ce33695"
        assert payload["main_version"] == "22ff6b9"
        assert any(item["pr"] == 52 and item["status"] == "已合入 main，尚未部署" for item in payload["merged_not_deployed"])
        assert any(item["pr"] == 53 and item["status"] == "已合入 main，尚未部署" for item in payload["merged_not_deployed"])
        assert all(item["pr"] not in {52, 53} for item in payload["unreleased"])
    finally:
        httpd.shutdown()
        state.stop_poller()
