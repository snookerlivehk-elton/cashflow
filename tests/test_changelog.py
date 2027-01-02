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
    SCORING_VERSION_NOTE,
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
    assert payload["current_version"] == "ba367aa"
    assert payload["live_version"] == "ba367aa"
    assert payload["main_version"] == "ba367aa"
    assert CURRENT_VERSION == "ba367aa"
    assert LIVE_VERSION == "ba367aa"
    assert payload["current"]["pr"] == 113
    assert payload["current_date"] == "2027-01-03"
    versions = [item["version"] for item in RELEASES]
    assert versions[0] == "ba367aa"
    assert versions[50] == "0103a32"
    assert versions[51] == "5f8668b"
    assert versions[52] == "e2573c8"
    assert versions[53] == "4c63276"
    assert versions[54] == "22ff6b9"
    assert versions[55] == "c5df581"
    assert "ce33695" in versions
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
            ["git", "merge-base", "--is-ancestor", item["version"], "ba367aa"],
            cwd=repo,
        )
        assert merged == b""
    live_prs = {item["pr"]: item for item in RELEASES if item.get("pr") in {52, 53, 54, 55, 56, 57}}
    assert set(live_prs) == {52, 53, 54, 55, 56, 57}
    for item in live_prs.values():
        assert item["date"] == "2026-12-30"
        assert item["version"] in versions
        assert "已合入 main，尚未部署" not in item.get("status", "")
        assert "尚未部署到伺服器" not in item["summary"]
    assert MERGED_NOT_DEPLOYED == []
    assert payload["merged_not_deployed"] == []
    assert "scoring_version 為 6" in SCORING_VERSION_NOTE
    assert "572–576" in SCORING_VERSION_NOTE
    assert "重建" in SCORING_VERSION_NOTE
    assert "連贏和位置Q" in SCORING_VERSION_NOTE
    assert payload["scoring_note"] == SCORING_VERSION_NOTE
    for word in ("封盤", "模擬投注", "市場熱門對照", "落飛", "回飛"):
        blob = json.dumps(payload, ensure_ascii=False)
        assert word in blob
    blob = json.dumps(payload, ensure_ascii=False)
    for word in FORBIDDEN:
        assert word not in blob


def test_unreleased_work_is_not_marked_live():
    payload = changelog_payload()
    live_versions = {item["version"] for item in payload["releases"]}
    live_prs = {item["pr"] for item in payload["releases"] if item.get("pr")}
    open_prs = {item["pr"] for item in UNRELEASED}
    assert 52 in live_prs
    assert 53 in live_prs
    assert 54 in live_prs
    assert 55 in live_prs
    assert 56 in live_prs
    assert 57 in live_prs
    assert 52 not in open_prs
    assert 53 not in open_prs
    assert 54 not in open_prs
    assert 55 not in open_prs
    assert 56 not in open_prs
    assert 57 not in open_prs
    assert {15, 13, 17, 21, 23, 24, 59, 65, 82} <= open_prs
    assert set(range(58, 90)) - {59, 65, 82} <= live_prs
    assert {94, 95, 97, 98, 100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113} <= live_prs
    for item in payload["unreleased"]:
        assert item["status"] == "未上線"
        assert item["pr"] not in {row.get("pr") for row in payload["releases"]}
        if item["pr"] in {15, 13, 17}:
            assert item["version"] not in live_versions
    assert payload["merged_not_deployed"] == []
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
        assert "ba367aa" in page
        assert "0103a32" in page
        assert "2027-01-03 · ba367aa · PR 113 · 已上線" in page
        assert "2027-01-03 · 96c3e34 · PR 112 · 已上線" in page
        assert "2027-01-03 · 7434335 · PR 111 · 已上線" in page
        assert "2027-01-03 · 8406bef · PR 110 · 已上線" in page
        assert "2027-01-03 · 02c4463 · PR 109 · 已上線" in page
        assert "2027-01-03 · be54169 · PR 108 · 已上線" in page
        assert "2027-01-03 · 4a64185 · PR 107 · 已上線" in page
        assert "2027-01-03 · 8e6c93f · PR 106 · 已上線" in page
        assert "2027-01-02 · 173f0dc · PR 105 · 已上線" in page
        assert "2027-01-02 · 4e61b7d · PR 104 · 已上線" in page
        assert "2027-01-02 · 6a9b331 · PR 103 · 已上線" in page
        assert "2027-01-02 · 8c5cc4c · PR 102 · 已上線" in page
        assert "2027-01-02 · ea0ae7b · PR 101 · 已上線" in page
        assert "2027-01-02 · 501de1d · PR 93 · 已上線" in page
        assert "2027-01-02 · 4dca866 · PR 92 · 已上線" in page
        assert "2027-01-02 · 9029eb1 · PR 91 · 已上線" in page
        assert "2027-01-02 · 74a20d7 · PR 89 · 已上線" in page
        assert "5f8668b" in page
        assert "e2573c8" in page
        assert "4c63276" in page
        assert "c5df581" in page
        assert "22ff6b9" in page
        assert "已合入 main，尚未部署" not in page
        assert "changelogMerged" not in page
        assert "未上線" in page
        assert "已上線" in page
        assert "PR 57" in page
        assert "PR 56" in page
        assert "PR 55" in page
        assert "PR 54" in page
        assert "PR 53" in page
        assert "PR 52" in page
        assert "目前線上版本" in page
        assert "目前線上版本是 ba367aa" in page
        assert "2026-12-30 · 0103a32 · PR 57 · 已上線" in page
        assert "2026-12-30 · 5f8668b · PR 56 · 已上線" in page
        assert "2026-12-30 · e2573c8 · PR 55 · 已上線" in page
        assert "2026-12-30 · 4c63276 · PR 54 · 已上線" in page
        assert "2026-12-30 · 22ff6b9 · PR 53 · 已上線" in page
        assert "2026-12-30 · c5df581 · PR 52 · 已上線" in page
        assert "scoring_version 為 6" in page
        assert "572–576" in page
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
        assert payload["current_version"] == "ba367aa"
        assert payload["releases"][0]["version"] == "ba367aa"
        assert payload["main_version"] == "ba367aa"
        assert payload["merged_not_deployed"] == []
        assert any(item["pr"] == 52 for item in payload["releases"])
        assert any(item["pr"] == 53 for item in payload["releases"])
        assert any(item["pr"] == 54 for item in payload["releases"])
        assert any(item["pr"] == 55 for item in payload["releases"])
        assert any(item["pr"] == 56 for item in payload["releases"])
        assert any(item["pr"] == 57 for item in payload["releases"])
        assert all(item["pr"] not in {52, 53, 54, 55, 56, 57} for item in payload["unreleased"])
    finally:
        httpd.shutdown()
        state.stop_poller()
