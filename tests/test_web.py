from __future__ import annotations

import json
import threading
from http.client import HTTPConnection

from cashflow.models import OddsSnapshot
from cashflow.store import JsonlSnapshotStore
from cashflow.web import AppState, leaderboard_payload, make_handler
from http.server import ThreadingHTTPServer


def test_root_main_entrypoint_importable():
    """Railway Railpack detects root main.py as start command."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("cashflow_main_entry", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(mod.main)


def _seed(store: JsonlSnapshotStore) -> None:
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:17:17+08:00",
            date_id=571,
            scene_num=5,
            win={"1": 9.9, "2": 6.4, "7": 2.9},
            pla={},
            pool={"WIN": 3997295},
            lifecycle="LATE",
            scene_status=1,
        )
    )
    store.append(
        OddsSnapshot(
            fetched_at="2026-12-16T20:17:37+08:00",
            date_id=571,
            scene_num=5,
            win={"1": 9.8, "2": 6.4, "7": 2.9},
            pla={},
            pool={"WIN": 4030505},
            lifecycle="LATE",
            scene_status=1,
        )
    )


def test_leaderboard_payload_from_store(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed(store)
    payload = leaderboard_payload(store, scene=5, window=60, min_delta_i=100)
    assert payload["scene_num"] == 5
    assert payload["snapshot_count"] == 2
    assert payload["leaderboard"]
    assert payload["leaderboard"][0]["horse"] in {"1", "2", "7"}
    assert payload["lifecycle"] == "LATE"
    assert payload["delta_pool"] > 0


def test_render_contract_leaderboard_is_array(tmp_path):
    """UI must treat payload.leaderboard as a list, not as the whole board object."""
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    _seed(store)
    payload = leaderboard_payload(store, scene=5, window=60, min_delta_i=100)
    assert isinstance(payload["leaderboard"], list)
    assert "lifecycle" in payload and not isinstance(payload.get("lifecycle"), list)
    # Simulate the old buggy client path — would hide meta/rows
    wrong = payload["leaderboard"] or payload
    assert isinstance(wrong, list)
    assert not getattr(wrong, "get", lambda *_: None)("lifecycle")


def test_http_endpoints(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    _seed(store)
    state = AppState(
        store_path=str(store_path),
        scenes=[5, 6],
        default_scene=5,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=100,
        min_delta_p=1000,
        default_refresh_mode="auto",
    )
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/health")
        assert json.loads(conn.getresponse().read())["ok"] is True

        conn.request("GET", "/")
        html = conn.getresponse().read().decode()
        assert "臨場節點資金排名" in html
        assert "區間排名曲線" in html
        assert "歷史區間排名曲線" in html
        assert "節點重播" in html
        assert "histIntervalRail" in html
        assert "開始賠率" in html
        assert "封盤前 30 分鐘" in html
        assert "最新快照前 " in html
        assert "function checkpointButtonLabel(" in html
        assert "data-label=\"'\n      + f.label" in html or "data-label=\"' + f.label" in html
        assert "「T-30 後」" in html
        assert "T-30 至 T-5 每 30 秒" in html
        assert "到 T-30 仍未達到" in html
        assert "foldHelpText" in html
        assert "help-q" in html
        assert "histNodeReplayScrub" not in html
        assert "rankCurveCanvas" in html
        assert "rankCurvePicks" in html
        assert "histRankCurvePicks" in html
        assert "pick-swatch" in html
        assert "horseCurveColor(h)" in html
        assert "RANK_CURVE_DEFAULT_N = 6" in html
        assert "預設只畫此圖旁邊排名的前 6 匹" in html
        assert "排名表仍列出全場" in html
        assert "區間資金指數" in html
        assert "綜合指數" in html
        assert "綜合號碼" not in html
        assert "最新區間排名" not in html
        assert "累計分數參考" not in html
        assert "位置錢追上來" not in html
        assert "突發流入次數" not in html
        assert "縮短" not in html
        assert "拉長" not in html
        conn.request("GET", "/api/consensus?scene=5")
        consensus = json.loads(conn.getresponse().read())
        assert consensus["title"] == "綜合指數"
        assert "consensusBoard" in html
        assert "histConsensusBoard" in html
        assert "所獲名次" in html
        assert "排序保持上一輪" in html
        assert "保留約 15 個賽馬日" in html
        assert "密封" not in html
        assert "pageNav" in html
        assert "sceneNav" in html
        assert 'data-page="history"' in html
        assert 'data-page="ops"' in html
        assert 'data-page="stats"' in html
        assert 'id="view-stats"' in html
        assert "stats-overview-copy" in html
        assert "data-copy-board" in html
        assert "/api/v1/picks?board=" in html
        assert "statsPicksApiUrl" in html
        assert "live-overview-copy" in html
        assert "data-copy-live-board" in html
        assert "/api/v1/live-picks?board=" in html
        assert "livePicksApiUrl" in html
        assert "scene-live-glow" in html
        assert 'id="scene"' not in html  # no scene dropdown
        # Live is display-only; window/refresh/reload live under 運維 overrides
        live_html = html[html.find('id="view-live"') : html.find('id="view-history"')]
        ops_html = html[html.find('id="view-ops"') :]
        assert 'id="window"' not in live_html
        assert 'id="refreshMode"' not in live_html
        assert 'id="reload"' not in live_html
        assert "liveTune" in live_html
        assert "進階覆寫" in ops_html
        assert 'id="window"' in ops_html
        assert 'id="refreshMode"' in ops_html
        assert 'id="reload"' in ops_html
        assert "setInterval" in html
        assert "/api/scenes" in html
        assert "/api/history" in html
        assert "/api/ops" in html
        assert "maybeJumpScene" in html
        assert "const kept = state.statsPayload" in html
        assert "sceneSwitching" in html
        assert "loadedScene" in html
        assert "currentSceneConfirmedSealed" in html
        assert "beginSceneSwitch" in html
        assert "manualSealedHoldActive" in html
        assert "SEALED_HOLD_MS = 5 * 60 * 1000" in html
        assert "sealed_at" in html
        assert "markSealedHold" in html
        assert "curveCanvas" in html
        assert "replayMode" in html
        assert "/api/curves" in html
        assert "checkpointPanel" in html
        assert "/api/checkpoints" in html
        assert "封盤" in html
        assert "密封" not in html
        assert "syncSceneNavActive" in html
        assert "syncSceneNavActive(targetId, picked)" in html
        assert "syncSceneNavActive('histSceneNav', scene)" in html
        assert "syncSceneNavActive('sceneNav', scene)" in html
        assert "前 12" not in html
        assert "每一匹有可用賠率" in html
        assert "突發流入指數" in html
        assert "大額金額" in html
        assert "即時流入異常" in html
        assert "臨場累積流入曲線" in html
        assert "檢查點區間資金／排名" in html
        assert "累計資金參考" in html
        assert 'id="cumBoard"' not in html
        assert 'id="cumCpBoard"' in html
        assert "參考用" in html
        assert "最近一段滾動時間窗" in html
        assert "封盤前最後一段時間窗" in html
        assert "資金棒形圖" in html
        assert "六項入圍率" in html
        assert "時間軸可回看當時的資金棒形圖、區間資金和累計名次" in html
        assert "柱子按當時獨贏賠率由熱到冷排列" in html
        assert "T30 前累計、T30 後累計和本次流入" in html
        assert "上一個節點到目前這一幀的流入、佔比和傾向" in html
        assert "該區間" in html
        assert "晚窗起點到所選節點" in html
        assert "全彩池流入" in html
        assert "孖寶" in html
        assert "資金表（展示）" in html
        assert "1萬＝0.1分" in html
        assert "觀察指引，不是保證命中" not in html
        assert "資金陰陽燭" in html
        assert "點一筆會跳到該馬在資金表的位置" in html
        assert "不進入正式綜合指數" in html
        assert "該時間窗<strong>全彩池流入</strong>合計" in html
        assert "基準幀到現在，直至封盤" in html
        assert "突發次數" in html
        assert "最新一個固定時間格" in html
        assert "金額門檻" in html
        assert "大額流入" in html
        assert "按該格<strong>合計金額</strong>由大至小" in html
        assert "開跑前 <strong>45 分鐘</strong>" in html
        assert "不是累積金額" in html
        assert "累計名次指數" in html
        assert "歷史累計名次指數" in html
        assert "參考用，不取代區間資金指數" in html
        assert "第 1 名 8 分" in html
        assert "按固定時間格計分" in html
        assert "相對<strong>基準幀</strong>" in html
        assert "只列最高的 6 匹" in html
        assert "落飛是獨贏賠率下跌，回飛是獨贏賠率上升" in html
        money_panel = html.split('id="moneyListPanel"', 1)[1]
        trend_help = money_panel.split("</p>", 1)[0]
        assert 'class="hint help"' in trend_help
        assert "資金趨向指數" in trend_help
        assert "封盤" in trend_help
        assert "不計入綜合指數" in trend_help
        assert "由熱到冷排列" in trend_help
        money_help = money_panel.split("資金表</strong>", 1)[1].split("</p>", 1)[0]
        assert "封盤" in money_help
        assert "1萬＝0.1分" in money_help
        assert "/api/anomalies" in html
        assert "/api/rank-points" in html
        assert "落飛指數" in html
        assert "位置追趕指數" in html
        assert "歷史落飛指數" in html
        assert "歷史位置追趕指數" in html
        assert "/api/index-boards" in html
        assert "模擬投注回報" in html
        assert "假設投注" not in html
        assert 'id="statsPlaceRateBoard"' in html
        assert "function placeRateTableHtml(" in html
        assert "頭 2 名逐匹是否取得位置派彩" in html
        assert "頭 3 名逐匹入位" not in html
        assert "歷史累計名次指數" in html
        live_html_chk = html[html.find('id="view-live"') : html.find('id="view-history"')]
        hist_html_chk = html[html.find('id="view-history"') : html.find('id="view-ops"')]
        assert "模擬投注回報" not in live_html_chk
        assert "模擬投注回報" in hist_html_chk
        assert "/api/hypothetical-returns" in html
        assert "returns-scroll" in html
        assert "histReturnsFrom" in html
        assert "histReturnsTo" in html
        assert 'type="date" id="histReturnsFrom"' in html
        assert 'type="date" id="histReturnsTo"' in html
        assert 'id="histReturnsFrom" inputmode="numeric"' not in html
        assert 'id="histReturnsTo" inputmode="numeric"' not in html
        assert "function isoDateValue(" in html
        assert "累計回報率" in html
        assert "histReturnsSeq" in html
        assert "seq !== state.histReturnsSeq" in html
        assert "未中成本照扣" in html
        assert "開始日期" in html
        assert "歷史命中率見" in html
        assert "赔率缩短" not in html
        assert "位置钱追上来" not in html
        assert "countPanel" in html
        assert "curvePanel" in html
        assert "checkpointPanel" in html

        conn.request("GET", "/api/anomalies?scene=5")
        anomalies = json.loads(conn.getresponse().read())
        assert anomalies["scene_num"] == 5
        assert anomalies["rank_basis"] == "sudden_inflow_event_count"
        assert anomalies["cumulative_amount_ranked"] is False
        assert isinstance(anomalies["count_board"], list)
        assert isinstance(anomalies["live_board"], list)
        assert "重新載入" not in live_html
        assert "視窗（秒）" not in live_html

        conn.request("GET", "/api/config")
        cfg = json.loads(conn.getresponse().read())
        assert cfg["default_scene"] == 5
        assert 5 in cfg["scenes"]
        assert cfg["default_refresh_mode"] == "auto"
        assert "auto" in cfg["refresh_presets"]
        assert "checkpoint_dir" in cfg

        conn.request("GET", "/api/leaderboard?scene=5&window=60")
        board = json.loads(conn.getresponse().read())
        assert board["snapshot_count"] == 2
        assert isinstance(board["leaderboard"], list)
        assert "disclaimer" in board
        assert board["suggested_refresh_sec"] == 8  # LATE
        assert board["allow_live_refresh"] is True
        assert board.get("race_state") == "open"

        conn.request("GET", "/api/scenes")
        scenes = json.loads(conn.getresponse().read())
        assert "scenes" in scenes
        assert "meeting_active" in scenes
        by_num = {s["scene_num"]: s for s in scenes["scenes"]}
        assert by_num[5]["lifecycle"] == "LATE"
        assert by_num[5]["race_state"] == "open"
        assert by_num[6]["race_state"] == "unknown"

        conn.request("GET", "/api/curves?scene=5")
        curves = json.loads(conn.getresponse().read())
        assert curves["scene_num"] == 5
        assert curves.get("series")
        assert curves["series"]["points"]
        assert "horses" in curves["series"]

        conn.request("GET", "/api/curves?scene=5&date_id=571")
        curves_d = json.loads(conn.getresponse().read())
        assert curves_d.get("series")

        conn.request("GET", "/api/checkpoints?scene=5")
        cps = json.loads(conn.getresponse().read())
        assert cps["scene_num"] == 5
        assert cps.get("board")
        assert len(cps["board"]["frames"]) == 9
        assert cps["board"]["frames"][0]["label"] == "T-30"
        assert cps["board"]["frames"][-1]["label"] == "SEALED"
        assert cps["board"]["rank_basis"] == "interval_delta_win_plus_delta_pla"
        assert cps["board"]["rank_curve"]["rank_one_at"] == "top"
        assert cps["board"]["rank_curve"]["horses"]
        for fr in cps["board"]["frames"]:
            assert "missed" not in (fr.get("flags") or [])
            assert fr.get("sample_method") in {"nearest", "interpolate"}
            assert fr.get("t")
            assert fr.get("rank_basis") == "interval_delta_win_plus_delta_pla"
            horses = [row["horse"] for row in fr["leaderboard"]]
            assert set(horses) == {"1", "2", "7"}

        conn.request("GET", "/api/replay?scene=5&index=0")
        replay = json.loads(conn.getresponse().read())
        assert replay["index"] == 0
        assert "cum" in replay
        assert "checkpoints" in replay

        conn.request("GET", "/api/replay?scene=5&label=T-10")
        node_replay = json.loads(conn.getresponse().read())
        assert node_replay["replay_kind"] == "checkpoint_node"
        assert node_replay["label"] == "T-10"
        assert node_replay["leaderboard"]
        assert node_replay["rank_curve"]["points"]

        conn.request("GET", "/api/history")
        history = json.loads(conn.getresponse().read())
        assert 571 in history["date_ids"]
        assert history["days"]
        day = history["days"][0]
        assert day["date_id"] == 571
        assert any(s["scene_num"] == 5 for s in day["scenes"])

        conn.request("GET", "/api/ops")
        ops = json.loads(conn.getresponse().read())
        assert "summary" in ops
        assert "events" in ops
        assert "gaps" in ops
        assert "poller_running" in ops
        assert ops["poller_running"] is False
    finally:
        httpd.shutdown()
        state.stop_poller()


def test_refresh_skips_live_when_sealed(tmp_path):
    store_path = tmp_path / "sealed.jsonl"
    store = JsonlSnapshotStore(store_path)
    for i, win in enumerate([10_000_000, 10_000_000, 10_000_000, 10_000_000]):
        store.append(
            OddsSnapshot(
                fetched_at=f"2026-12-16T20:4{i + 1}:00+08:00",
                date_id=571,
                scene_num=8,
                win={"1": 4.0, "2": 8.0},
                pla={},
                pool={"WIN": win},
                lifecycle="AT_POST",
                scene_status=5,
            )
        )
    state = AppState(
        store_path=str(store_path),
        scenes=[8, 9],
        default_scene=8,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=1,
        min_delta_p=1,
    )
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/refresh?scene=8&window=60")
        res = conn.getresponse()
        body = json.loads(res.read())
        assert res.status == 200
        assert body.get("skipped_live") is True
        assert body.get("race_state") == "sealed"
        assert body.get("allow_live_refresh") is False
        assert "封盤" in (body.get("message") or "")
    finally:
        httpd.shutdown()
        state.stop_poller()


def test_scene_picker_highlight_follows_shown_scene():
    """History used to load the picked scene while the green frame stayed put."""
    from cashflow.web import PAGE_HTML

    assert "function syncSceneNavActive(" in PAGE_HTML
    assert "b.classList.toggle('active'" in PAGE_HTML
    pick = PAGE_HTML[
        PAGE_HTML.find("el.onclick = (ev) => {") : PAGE_HTML.find("function syncOverrideControls")
    ]
    assert "syncSceneNavActive(targetId, picked)" in pick
    assert pick.find("syncSceneNavActive(targetId, picked)") < pick.find("onPick(picked)")
    hist_pick = PAGE_HTML[
        PAGE_HTML.find("renderSceneNav('histSceneNav'") : PAGE_HTML.find("await loadHistScene()")
    ]
    assert "syncSceneNavActive('histSceneNav', n)" in hist_pick
    hist_load = PAGE_HTML[
        PAGE_HTML.find("async function loadHistScene()") : PAGE_HTML.find("async function loadOps()")
    ]
    assert "syncSceneNavActive('histSceneNav', scene)" in hist_load
    live_load = PAGE_HTML[
        PAGE_HTML.find("async function load(live") : PAGE_HTML.find("function render(data)")
    ]
    assert "syncSceneNavActive('sceneNav', scene)" in live_load
    assert "await refreshSceneStatus()" not in live_load
    assert "liveLoadCurrent(seq, scene)" in live_load
    assert "clearLiveSceneView()" in PAGE_HTML
    assert "密封" not in PAGE_HTML
    assert "封盤" in PAGE_HTML
    assert "function fmtOdds(" in PAGE_HTML
    table = PAGE_HTML[
        PAGE_HTML.find("function renderIntervalTable") : PAGE_HTML.find("function frameByLabel")
    ]
    assert "fmtOdds(e.odds)" in table
    assert "(e.odds != null ? e.odds : '—')" not in table
    live_load = PAGE_HTML[
        PAGE_HTML.find("async function load(live") : PAGE_HTML.find("function render(data)")
    ]
    assert "loadCheckpoints(seq, scene)" in live_load
    assert "Keep checkpoint nodes on the latest live sample" in PAGE_HTML


def test_in_page_section_tabs_keep_one_heavy_section():
    from cashflow.web import PAGE_HTML

    assert 'id="liveSectionTabs"' in PAGE_HTML
    assert 'id="histSectionTabs"' in PAGE_HTML
    assert 'id="statsSectionTabs"' in PAGE_HTML
    assert 'id="opsSectionTabs"' in PAGE_HTML
    assert 'id="versionsSectionTabs"' in PAGE_HTML
    assert "sectionTab: { live: 'overview', history: 'returns', stats: 'returns', ops: 'monitor', versions: 'current' }" in PAGE_HTML
    assert "defaultTab: 'overview'" in PAGE_HTML
    assert "{ id: 'overview', title: '總覽' }" in PAGE_HTML
    assert "{ id: 'money', title: '資金表（展示）' }" in PAGE_HTML
    assert "/api/fund-board" in PAGE_HTML
    assert "1萬＝0.1分" in PAGE_HTML
    assert "fundSortHead('馬名', 'name', sort, 'horse-name')" in PAGE_HTML
    assert "12.5rem" not in PAGE_HTML
    assert "var(--fund-name-col, calc(4em + 12px))" in PAGE_HTML
    assert "white-space: nowrap; overflow: visible; text-overflow: clip;" in PAGE_HTML
    assert "function fitFundNameColumn(table)" in PAGE_HTML
    assert "fitFundNameColumn(box.querySelector('table.funds'))" in PAGE_HTML
    assert "text-overflow: ellipsis" not in PAGE_HTML
    assert "table.funds .fund-odds { width: 4.55rem; }" in PAGE_HTML
    assert "function fmtFundOdds(n)" in PAGE_HTML
    assert "fmtFundOdds(odds)" in PAGE_HTML
    assert "item.event_count + '次</span>'" in PAGE_HTML
    assert "table.funds .score { width: 2.55rem; }" in PAGE_HTML
    assert "table.funds .fund-horse { width: 4.15rem; }" in PAGE_HTML
    assert "<th>檔位</th>" not in PAGE_HTML
    assert "fundSortHead('熱錢', 'combined', sort)" in PAGE_HTML
    assert "<th>熱錢</th><th>獨贏</th><th>位置</th>" in PAGE_HTML
    assert "綜合分數" not in PAGE_HTML
    assert "<th>綜合</th>" not in PAGE_HTML
    assert "熱錢＝已有分類估算投注額加總" in PAGE_HTML
    assert "綜合＝" not in PAGE_HTML
    assert "fund-summary-row" in PAGE_HTML
    assert "fund-index-btn" in PAGE_HTML
    assert "data-fund-index=\"overview\"" not in PAGE_HTML
    assert "可多選，至少保留一個" in PAGE_HTML
    assert "綜合指數" in PAGE_HTML
    assert "落飛指數" in PAGE_HTML
    assert "width: 2.55rem; height: 2.55rem" in PAGE_HTML
    assert "min-height: 3.35rem" in PAGE_HTML
    assert "fundSortHead('馬名', 'name', sort, 'horse-name')" in PAGE_HTML
    assert "熱錢是該馬獨贏、位置、連贏、位置Q 估算投注額直接加總後再換算" in PAGE_HTML
    assert "綜合指數" in PAGE_HTML
    assert "展示，非正式綜合指數" not in PAGE_HTML
    assert "fund-banner" not in PAGE_HTML
    assert "孖寶上" in PAGE_HTML and "孖寶下" in PAGE_HTML
    assert "突發次數" in PAGE_HTML
    assert "向上箭頭" not in PAGE_HTML
    assert "累計分數上升" not in PAGE_HTML
    assert "cell.rise" not in PAGE_HTML
    assert '<span class="up">' not in PAGE_HTML
    assert "綠色：異常" in PAGE_HTML
    assert "棕色：非常異常" in PAGE_HTML
    assert "升幅至少 20%" in PAGE_HTML
    assert "升幅至少 30%" in PAGE_HTML
    assert "升幅至少 80%" in PAGE_HTML
    assert "上三角：落飛" in PAGE_HTML
    assert "下三角：回飛" in PAGE_HTML
    assert "「-」：持平" in PAGE_HTML
    assert "深紅粗體數字：突發" in PAGE_HTML
    assert "賠率3'" in PAGE_HTML
    assert "熱錢3'" in PAGE_HTML
    assert "橙色獨贏賠率：落飛" not in PAGE_HTML
    assert "藍色位置賠率：位置追趕" not in PAGE_HTML
    assert "馬號旁「突 N」：合計突發次數" not in PAGE_HTML
    assert "fund-burst-n" in PAGE_HTML
    assert "function fundMoveTag(move)" in PAGE_HTML
    assert "每個選中的指數各列一排前 6" in PAGE_HTML
    assert "落飛指數" in PAGE_HTML
    assert "key: 'combined', dir: 'desc'" in PAGE_HTML
    assert "data-fund-sort" in PAGE_HTML
    assert 'id="liveOverviewPanel" data-section-tab="overview"' in PAGE_HTML
    assert 'id="moneyListPanel" data-section-tab="money" hidden' in PAGE_HTML
    assert "function renderLiveOverview(" in PAGE_HTML
    assert "function fmtScore(" in PAGE_HTML
    assert "return Number(n).toFixed(4);" not in PAGE_HTML[PAGE_HTML.find("function fmtScore("):PAGE_HTML.find("function renderIndexRank(")]
    assert "<th>分數（點）</th>" in PAGE_HTML
    assert "分數以點顯示，1 點＝1%" in PAGE_HTML
    assert "落飛和位置追趕以點" in PAGE_HTML
    assert "moneyWan(row.delta_investment_est)" in PAGE_HTML
    assert 'id="liveOverviewLegend"' in PAGE_HTML
    assert "馬號由熱到冷" in PAGE_HTML
    assert "function winHeatBand(" in PAGE_HTML
    assert "heat-hot" in PAGE_HTML
    assert "heat-mid" in PAGE_HTML
    assert "heat-cold" in PAGE_HTML
    assert "只列目前靠前馬號和數字" in PAGE_HTML
    assert "完整排名留在該指數分頁" in PAGE_HTML
    assert "{ id: 'returns', title: '模擬投注回報' }" in PAGE_HTML
    assert "{ id: 'rankcurve', title: '歷史區間排名曲線' }" in PAGE_HTML
    assert 'data-section-tab="money"' in PAGE_HTML
    assert 'data-section-tab="returns"' in PAGE_HTML
    assert 'id="histRankCurvePanel" data-section-tab="rankcurve" hidden' in PAGE_HTML
    assert 'id="intervalTopPanel" data-section-tab="interval" hidden' in PAGE_HTML
    assert ">更多<" in PAGE_HTML
    assert "data-more-item" in PAGE_HTML
    assert "#liveSectionTabs, #histSectionTabs" in PAGE_HTML
    assert "border-radius: 999px; background: #243140" in PAGE_HTML
    assert "#liveSectionTabs button[data-more-item=\"1\"]" in PAGE_HTML
    assert "單馬彩池曲線" not in PAGE_HTML
    assert "horsePoolCurve" not in PAGE_HTML
    live_html = PAGE_HTML[PAGE_HTML.find('id="view-live"') : PAGE_HTML.find('id="view-history"')]
    assert "flex-wrap: nowrap" in PAGE_HTML
    assert 'id="liveRaceCard"' in live_html
    assert 'id="livePoolFold"' in live_html
    assert live_html.find('id="livePoolFold"') < live_html.find('id="livePoolStrip"')
    assert "<details class=\"header-pool\" id=\"livePoolFold\">" in live_html
    assert "open" not in live_html[live_html.find('id="livePoolFold"') - 40 : live_html.find('id="livePoolFold"') + 20]
    assert live_html.find('id="sceneNav"') < live_html.find('id="liveSectionTabs"')
    assert live_html.find('id="liveSectionTabs"') < live_html.find('id="liveOverviewPanel"')
    assert live_html.find('id="liveOverviewPanel"') < live_html.find('id="moneyListPanel"')
    overview_html = live_html[live_html.find('id="liveOverviewPanel"') : live_html.find('id="moneyListPanel"')]
    assert "<table" not in overview_html
    hist_html = PAGE_HTML[PAGE_HTML.find('id="view-history"') : PAGE_HTML.find('id="view-stats"')]
    assert 'id="histRaceCard"' in hist_html
    assert 'id="histPoolFold"' in hist_html
    assert hist_html.find('id="histHint"') < hist_html.find('id="histSectionTabs"')
    assert "封盤（最後一幀）" in hist_html
    assert "封盤（前1分鐘）" in hist_html
    assert "市場熱門" in PAGE_HTML
    assert "落飛" in PAGE_HTML
    assert "回飛" in PAGE_HTML
    assert "模擬投注" in PAGE_HTML
    assert 'id="window"' in PAGE_HTML
    assert 'id="refreshMode"' in PAGE_HTML
    assert 'id="reload"' in PAGE_HTML
    assert "function setSectionTab(" in PAGE_HTML
    assert "function applySectionTabs(" in PAGE_HTML
    assert "function clearHistSceneView(" in PAGE_HTML
    assert "function histLoadCurrent(" in PAGE_HTML
    assert "histSceneSeq" in PAGE_HTML
    assert "histLoadCurrent(seq, dateId, scene)" in PAGE_HTML
    assert "觀察指引，不是保證命中" not in PAGE_HTML
    assert 'id="liveGuide"' not in PAGE_HTML
    assert "function renderLiveGuide(" not in PAGE_HTML
    overview_js = PAGE_HTML[
        PAGE_HTML.find("function renderLiveOverview()") : PAGE_HTML.find("function render(data)")
    ]
    assert "title: '綜合指數'" in overview_js
    assert "title: '區間資金指數'" in overview_js
    assert "查看最近已存賽日" in PAGE_HTML
    assert 'id="histMoneyListPanel"' in PAGE_HTML
    assert "金額由彩池和賠率估算，不是官方單馬投注額。" in PAGE_HTML
    assert "連贏和位置Q 沒有組合賠率時不顯示每匹馬拆分" in PAGE_HTML
    assert "不顯示每匹馬拆分" in PAGE_HTML
    hist_load = PAGE_HTML[
        PAGE_HTML.find("async function loadHistScene()") : PAGE_HTML.find("async function loadOps()")
    ]
    assert "clearHistSceneView()" in hist_load
    assert hist_load.count("histLoadCurrent(seq, dateId, scene)") >= 6
    assert "if (!state.histFinish) await loadHistScene()" not in PAGE_HTML
    assert "histMeta').innerHTML +=" not in PAGE_HTML


def test_stats_survives_partial_checkpoint_and_concurrent_reads(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    _seed(store)
    state = AppState(
        store_path=str(store_path),
        scenes=[5],
        default_scene=5,
        window=60,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        min_delta_i=100,
        min_delta_p=1000,
        fetch_hkjc_results=False,
    )
    handler = make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=8)
        conn.request("GET", "/api/stats?scene=5")
        first = conn.getresponse()
        payload = json.loads(first.read())
        assert first.status == 200
        assert payload["scene_num"] == 5

        checkpoint = tmp_path / "checkpoints" / "571_scene5.json"
        assert checkpoint.exists()
        checkpoint.write_text("{", encoding="utf-8")
        conn.request("GET", "/api/stats?scene=5")
        rebuilt = conn.getresponse()
        rebuilt_payload = json.loads(rebuilt.read())
        assert rebuilt.status == 200
        assert rebuilt_payload["scene_num"] == 5
        assert rebuilt_payload.get("boards")

        errors: list[BaseException] = []

        def hammer() -> None:
            try:
                local = HTTPConnection("127.0.0.1", port, timeout=8)
                for _ in range(12):
                    local.request("GET", "/api/stats?scene=5")
                    res = local.getresponse()
                    body = json.loads(res.read())
                    assert res.status == 200
                    assert body["scene_num"] == 5
                local.close()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        workers = [threading.Thread(target=hammer) for _ in range(6)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        assert errors == []
    finally:
        httpd.shutdown()
        httpd.server_close()
