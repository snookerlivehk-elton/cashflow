"""Version history shown on the 版本 page.

Entries are seeded from commits that landed on ``main`` and from handover notes.
Open pull requests are listed separately and are not treated as live.
"""

from __future__ import annotations

import html
from typing import Any

# Server version. Do not treat a later ``main`` commit as live until it is on the server.
LIVE_VERSION = "4a64185"
CURRENT_VERSION = LIVE_VERSION
CURRENT_DATE = "2027-01-03"
SCORING_VERSION_NOTE = (
    "線上計分版本 scoring_version 為 6，區間流入改用滾動時間窗和頭尾相減，孖寶不併入獨贏。"
    "572–576 已存的檢查點和模擬投注仍是計分版本 4，標為舊版計分，沒有重建。"
    "這四個賽日仍沒有連贏和位置Q 組合賠率的時間序列，576 起才有。"
    "PR 81 改了區間流入分配，已存的檢查點和模擬投注沒有重建。"
)

# Merged to main, not yet on the server.
MERGED_NOT_DEPLOYED: list[dict[str, Any]] = []

# Newest first. ``pr`` is set only when GitHub records that pull request as merged.
# These commits are on the server, through the live version.
RELEASES: list[dict[str, Any]] = [
    {
        "date": "2027-01-03",
        "version": "4a64185",
        "pr": 107,
        "title": "臨場頁新增 J18 - 智識算",
        "summary": "選膽、選腳並輸入本金，按連贏和位置Q 賠率把本金分到各組合，令預計派彩盡量一致。按下計算時鎖定賠率，可重新計算。非賽馬日用最近一場有組合賠率的資料試算，新賽日開始後自動改用當日賠率。只作模擬計算，計分不變。",
        "features": [
            "J18 - 智識算等派彩注碼計算機",
            "新增 /api/stake-calc",
        ],
    },
    {
        "date": "2027-01-03",
        "version": "8e6c93f",
        "pr": 106,
        "title": "資金表取代總覽，臨場和歷史分頁統一",
        "summary": "臨場頁預設打開資金表，移除總覽分頁。異動列搬到資金表上方，內容和點擊跳到該馬的行為不變。休市時的「查看最近已存賽日」和複製 API 地址也一併搬過去。臨場和歷史頁共用同一套分頁，刪除累積流入曲線、檢查點區間資金／排名、綜合指數和區間排名曲線分頁，並隱藏落飛、位置追趕、累計資金參考、突發流入和即時流入異常分頁。歷史頁加入相同的區間資金指數頁和異動列，保留賽日選擇和賽果，另保留模擬投注回報分頁，暫時隱藏資金陰陽燭。已壓縮賽日也可查看資金表和區間資金指數。資金表指數卡、計分和對外 API 不變。",
        "features": [
            "資金表成為預設首頁並保留異動列",
            "臨場和歷史共用分頁",
            "已壓縮賽日可看資金表",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "173f0dc",
        "pr": 105,
        "title": "資金表頁新增資金趨向指數",
        "summary": "臨場和歷史資金表頁新增獨立的資金趨向指數圖，以 0–100 分顯示每匹馬的基礎份額和開跑前 30 分鐘起的持續超額流入，並跟隨資金表時間軸逐節點、逐幀顯示當時的指數。有馬匹退出時由變動後起計，延遲開跑時圓圈由目前幀往回算。獨立展示，計分不變。",
        "features": [
            "資金表頁新增資金趨向指數",
            "逐節點、逐幀顯示當時指數",
            "新增 /api/flow-trend",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "4e61b7d",
        "pr": 104,
        "title": "資金棒形圖按熱門排序並顯示間隔段流入",
        "summary": "棒形圖底部列出馬號和當時獨贏賠率，所有分頁都按獨贏賠率由熱到冷排列。另顯示上一個節點到目前這一幀的流入、流入佔比、相對原有佔比的超額和倍數。每條柱分為 T30 前累計、T30 後累計和本次流入三段，點擊可看三段數值。圖表改用白底和刻度格線。計分不變。",
        "features": [
            "柱子分為 T30 前、T30 後和本次流入三段",
            "按獨贏賠率由熱到冷排列",
            "顯示間隔段流入和傾向",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "6a9b331",
        "pr": 103,
        "title": "資金棒形圖移到區間資金指數頁並按分類顯示",
        "summary": "每匹馬資金棒形圖由資金表移到區間資金指數頁。合併分頁顯示總資金，獨贏、位置、連贏、QP 分頁只顯示該分類金額。未封盤場次也可回看，歷史累計名次指數頁加入同樣的棒形圖和時間軸。計分不變。",
        "features": [
            "資金棒形圖移到區間資金指數頁",
            "獨贏、位置、連贏、QP 各自的棒形圖",
            "未封盤場次可回看",
            "新增 /api/index-step",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "8c5cc4c",
        "pr": 102,
        "title": "資金表指數卡顯示 T-5 入圍率",
        "summary": "資金表上方的指數卡顯示六項 T-5 入圍率，合計全部已結算賽日（含舊版計分），並註明場數和計分版本。累計資金參考沒有統計，留空。計分不變。",
        "features": [
            "指數卡顯示六項 T-5 入圍率",
            "新增 /api/index-rates",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "ea0ae7b",
        "pr": 101,
        "title": "區間流入改用滾動時間窗和頭尾相減",
        "summary": "負差額改為歸零，其餘按比例分攤彩池增量。區間資金指數改看滾動時間窗：T-120 前 20 分鐘，T-120 至 T-30 10 分鐘，T-30 至 T-5 1 分鐘，T-5 起 30 秒，每次更新都重算。一段時間的累計流入改用頭尾直接相減。突發流入的時間格、門檻和綜合指數權重不變，scoring_version 提高到 6。已鎖定的資料保持原樣。",
        "features": [
            "負差額歸零再按比例縮放",
            "區間資金改用滾動時間窗",
            "累計流入頭尾直接相減",
            "scoring_version 提高到 6",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "241ce19",
        "pr": 98,
        "title": "歷史頁改讀預算快照",
        "summary": "已封盤場次的資金表、各指數、曲線和檢查點預先存成快照，歷史頁同時載入各部分並壓縮傳輸。陰陽燭在打開該分頁時才載入。計分不變。",
        "features": [
            "歷史頁預算快照",
            "並行載入並壓縮傳輸",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "affc4ac",
        "pr": 97,
        "title": "累計排名改為只在八個節點更新",
        "summary": "區間資金指數頁的累計排名只在時間軸八個節點更新，逐幀時顯示最近一個已過的節點並註明節點。第一個節點之前不顯示排名。區間資金表仍逐幀更新。計分不變。",
        "features": [
            "累計排名只在八個節點更新",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "cd1f6bc",
        "pr": 100,
        "title": "收斂資金表指數卡片高度",
        "summary": "減少資金表上方指數卡片的內距、間距和選擇按鈕佔位，適度縮小馬號圓圈，W、P、Q 標記完整顯示。只改樣式，指數計算不變。",
        "features": [
            "收斂資金表指數卡片高度",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "35b4df2",
        "pr": 95,
        "title": "新增數據更新監察和資料延遲提示",
        "summary": "每次抓取的結果按賽日記錄。運維頁可看各場成功率、空檔、更新間隔，以及最終賠率和派彩是否收齊。臨場頁在資料延遲時提示。計分和抓取間隔不變。",
        "features": [
            "運維頁數據更新監察",
            "臨場資料延遲提示",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "ec6b814",
        "pr": 94,
        "title": "抓取失敗按間隔分級重試，各場互不等待",
        "summary": "抓取失敗後按該輪間隔最多重試 1 至 3 次，重試總時間不超過間隔，仍失敗就等下一輪。臨場逾時改為 3 秒，慢的場次不再拖住其他場次，遇到限流會暫停。抓取間隔和計分不變。",
        "features": [
            "抓取失敗分級重試",
            "各場抓取互不等待",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "501de1d",
        "pr": 93,
        "title": "孖寶獨立，不再併入獨贏計分",
        "summary": "區間資金、累計名次、累計資金參考、突發流入和檢查點的獨贏流入只計獨贏池，孖寶保持獨立，不納入正式指數。綜合指數權重不變，scoring_version 提高到 5。已存的檢查點和模擬投注保持原樣。",
        "features": [
            "孖寶不併入獨贏計分",
            "scoring_version 提高到 5",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "4dca866",
        "pr": 92,
        "title": "資金表新增每匹馬總資金棒形圖",
        "summary": "資金表時間軸下方新增直向棒形圖。下方實心是之前累計的熱錢，上方空心是對照窗內（3 分鐘或 30 秒）新增的部分，跟隨時間軸平滑過渡。計分不變。",
        "features": [
            "每匹馬總資金直向棒形圖",
            "跟隨時間軸平滑過渡",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "9029eb1",
        "pr": 91,
        "title": "資金表指數選單改為多選",
        "summary": "資金表上方的指數選單改為可多選，並移除總覽。每個選中的指數各顯示一排前 6，內容跟隨時間軸。預設綜合指數，至少保留一個。計分不變。",
        "features": [
            "指數可多選",
            "每個指數一排前 6",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "74a20d7",
        "pr": 89,
        "title": "資金表在手機直向改用精簡版",
        "summary": "手機直向時，資金表改用 7 欄精簡版，不用橫向捲動。賠率欄上為獨贏、下為位置，保留落飛、回飛標記和警示顏色。精簡版不顯示賠率3'、熱錢3' 和孖寶欄。電腦、iPad 和手機橫向維持原版。計分不變。",
        "features": [
            "手機直向 7 欄精簡資金表",
            "旋轉螢幕時保留目前的幀和排序",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "495a3d7",
        "pr": 88,
        "title": "區間資金指數頁併入累計名次指數，並加入時間軸",
        "summary": "臨場的累計名次指數併入區間資金指數頁，獨立分頁移除。時間軸下方顯示目前分類的累計名次前 6，標為獨贏、位置、連贏、QP 等排名指數。已封盤場次可用時間軸回看。歷史頁保留累計名次分頁。計分不變。",
        "features": [
            "累計名次前 6 排名指數",
            "已封盤場次可逐幀回看區間資金和累計名次",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "6c06872",
        "pr": 87,
        "title": "已封盤場次的資金表逐幀快照預先計算",
        "summary": "已封盤場次的每一幀資金表由背景預先算好。頁面一次載入整場，逐幀切換不再逐次請求。快照未備妥時沿用原本方式。計分不變。",
        "features": [
            "背景預先計算資金表快照",
            "新增 /api/fund-frames",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "12c6613",
        "pr": 86,
        "title": "新增各彩池獨立的區間資金和累計名次指數",
        "summary": "獨贏、位置、連贏、位置Q 各自計算區間資金和累計名次，只作展示，不計入綜合指數。原本的合併指數保留。指數計算加入快取，減少重複計算。計分不變。",
        "features": [
            "指數頁可切換彩池",
            "新增 /api/pool-index",
            "指數計算快取",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "dbc00cd",
        "pr": 85,
        "title": "資金表時間軸改為主要節點加逐幀箭頭",
        "summary": "資金表的 1 分鐘滑桿改為 T30、T15、T10、T5、T3、T2、T1、封盤八個節點，左右箭頭每次移動一幀。未封盤場次也可回看已到達的節點。計分不變。",
        "features": [
            "八個主要時間節點",
            "左右箭頭逐幀查看",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "2d5c09e",
        "pr": 84,
        "title": "資金表改為 3 分鐘或 30 秒對照",
        "summary": "開跑前 5 分鐘以前對照 3 分鐘前，之後對照 30 秒前。列表新增賠率3' 和熱錢3'。落飛用上三角，回飛用下三角。異常警示同時看升幅和增加金額。列表取消「落」「追」和馬號旁的突發次數。正式計分不變。",
        "features": [
            "新增賠率3' 和熱錢3'",
            "警示按升幅和金額判斷",
            "突發流入指數前 6 顯示次數",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "ccbf40d",
        "pr": 83,
        "title": "請求失敗後盡快重試，各場並行取樣",
        "summary": "向上游取資料失敗後約 2 秒重試。同一輪各場並行取樣，一場逾時不再拖住其他場。成功時的取樣間距不變。",
        "features": [
            "失敗後盡快重試",
            "各場並行取樣",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "4fb0457",
        "pr": 81,
        "title": "區間負差額改以最低的一匹為基線分配",
        "summary": "區間流入有負差額時，以最負的一匹為基線 0，其餘按比例分配，全場合計等於彩池差額。區間資金、累計名次、累計資金和突發流入的數字可能改變。熱錢分數和綜合指數權重不變，scoring_version 仍為 4。",
        "features": [
            "各彩池區間流入統一用基線分配",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "1c02197",
        "pr": 80,
        "title": "資金表取消分數上升箭頭",
        "summary": "分數很少下跌，上升箭頭幾乎每格都出現，所以從資金表和圖例移除。計分不變。",
        "features": [
            "移除上升箭頭",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "8183822",
        "pr": 79,
        "title": "修復歷史資金表時間軸不更新分數",
        "summary": "歷史頁拉動資金表時間軸後，累計分數、熱錢和彩池會跟著更新。",
        "features": [
            "歷史時間軸正常更新",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "fc504b7",
        "pr": 78,
        "title": "資金表收窄馬名欄，指數摘要可選類別",
        "summary": "馬名欄寬度按該場最長馬名調整。表上方可選擇指數查看前 6，按總覽列出各類前 6。計分不變。",
        "features": [
            "馬名欄自動調整寬度",
            "指數選擇和總覽",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "e8a0914",
        "pr": 77,
        "title": "資金表改稱熱錢，加入排序和場次橫牌",
        "summary": "資金表的加總分數稱為熱錢，預設由高至低，可點欄名排序。表上方加入指數前 6 圓形馬號，有賽果時標出頭四名。場次和分頁改為可左右拉動的橫列。計分不變。",
        "features": [
            "熱錢排序",
            "指數前 6 圓形馬號",
            "場次橫牌",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "5dbb0f4",
        "pr": 76,
        "title": "新增展示用資金表",
        "summary": "臨場和歷史的資金分頁改為一匹馬一行的資金表，分數按 1萬＝0.1分 換算。點馬號可看詳細。已跑完場次可回放。正式計分不變。",
        "features": [
            "一馬一行資金表",
            "新增 /api/fund-board 和 /api/fund-horse",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "b47497e",
        "pr": 75,
        "title": "統計頁加入六條入圍率",
        "summary": "統計頁新增入圍率表，涵蓋獨贏、位置、連贏、位置Q、頭 5 名包 3 甲和頭 6 名包 4 甲。位置改看頭 2 名。計分不變。",
        "features": [
            "六條入圍率",
            "位置命中改看頭 2 名",
        ],
    },
    {
        "date": "2027-01-02",
        "version": "8345129",
        "pr": 74,
        "title": "即時流入異常改按金額排列",
        "summary": "即時流入異常改按合計金額由大至小排列，總覽前 6 和接口同步。突發門檻和計分不變。",
        "features": [
            "按合計金額排序",
        ],
    },
    {
        "date": "2027-01-01",
        "version": "32e746d",
        "pr": 73,
        "title": "臨場總覽可複製推薦馬號接口",
        "summary": "臨場總覽每行右側加入複製按鈕，複製該行該場的接口網址。接口回傳的馬號與畫面一致。",
        "features": [
            "新增 /api/v1/live-picks",
        ],
    },
    {
        "date": "2027-01-01",
        "version": "b7021e0",
        "pr": 72,
        "title": "歷史陰陽燭新增綜合資金",
        "summary": "資金陰陽燭新增「綜合」，先加總獨贏、位置、本場孖寶、連贏和位置Q 的流入再算百分比。孖寶下不併入。計分不變。",
        "features": [
            "綜合資金陰陽燭",
        ],
    },
    {
        "date": "2027-01-01",
        "version": "cc4fb96",
        "pr": 71,
        "title": "歷史頁可讀 15 個賽日以前的壓縮快照",
        "summary": "歷史頁列出已壓縮的舊賽日，可查看資金陰陽燭和檢查點節點。沒有壓縮快照時寫明原因。計分不變。",
        "features": [
            "已壓縮賽日可在歷史頁查看",
        ],
    },
    {
        "date": "2027-01-01",
        "version": "c8d75d7",
        "pr": 69,
        "title": "模擬投注日期改回日曆選擇",
        "summary": "模擬投注回報的開始和結束日期改用日曆選擇，手機也能點選。計分不變。",
        "features": [
            "日曆選擇日期",
        ],
    },
    {
        "date": "2027-01-01",
        "version": "49f77fb",
        "pr": 68,
        "title": "資金列表以半份金額顯示連贏和位置Q",
        "summary": "有組合賠率時，綜合資金列表的連贏和位置Q 改顯示半份估算金額，全場合計等於彩池總額。計分不變。",
        "features": [
            "連贏、位置Q 顯示半份金額",
        ],
    },
    {
        "date": "2026-12-31",
        "version": "27e023c",
        "pr": 70,
        "title": "檢查點按鈕改標最新快照前或封盤前分鐘",
        "summary": "未封盤時節點標「最新快照前 N 分鐘」，封盤後標「封盤前 N 分鐘」，並顯示時間。計分不變。",
        "features": [
            "節點名稱和時間更清楚",
        ],
    },
    {
        "date": "2026-12-31",
        "version": "0ea6f79",
        "pr": 67,
        "title": "移除臨場總覽的觀察指引",
        "summary": "臨場總覽不再顯示觀察指引文字，其餘內容保留。計分不變。",
        "features": [
            "移除觀察指引",
        ],
    },
    {
        "date": "2026-12-31",
        "version": "99a7f9c",
        "pr": 66,
        "title": "綜合資金列表棒形圖改用藍色系",
        "summary": "分段柱改用藍色系，圖例改為小色樣。計分不變。",
        "features": [
            "藍色系棒形圖",
        ],
    },
    {
        "date": "2026-12-31",
        "version": "a570d46",
        "pr": 64,
        "title": "窄螢幕燭圖加寬並可左右滑動",
        "summary": "手機上的資金陰陽燭加寬，可左右滑動。百分比標籤分開排列，不再互相遮住。",
        "features": [
            "燭圖可左右滑動",
        ],
    },
    {
        "date": "2026-12-31",
        "version": "c222735",
        "pr": 63,
        "title": "燭圖加入時間刻度和點選明細",
        "summary": "資金陰陽燭加上時間刻度，點一格可看明細。普通流入燭身同一顏色，以空心和實心區分升跌。",
        "features": [
            "時間刻度",
            "點選查看明細",
        ],
    },
    {
        "date": "2026-12-31",
        "version": "00a3b5d",
        "pr": 62,
        "title": "新增每匹馬資金陰陽燭",
        "summary": "歷史頁新增資金陰陽燭，每根燭是該馬 30 秒內流入佔該彩池流入的百分比。燭圖在封盤後寫入，打開頁面不重算。計分不變。",
        "features": [
            "歷史頁資金陰陽燭",
            "新增 /api/candles",
        ],
    },
    {
        "date": "2026-12-31",
        "version": "fbc22cb",
        "pr": 61,
        "title": "賽日完結後結算模擬投注",
        "summary": "模擬投注改在賽日完結、賽果和派彩齊備後由背景結算。歷史頁、統計頁和已封盤檢查點改讀已存檔。計分不變。",
        "features": [
            "背景結算模擬投注",
            "已封盤資料改讀存檔",
        ],
    },
    {
        "date": "2026-12-31",
        "version": "cd09ec7",
        "pr": 60,
        "title": "修正歷史頁串場，加入異動列和分彩池持份",
        "summary": "切換歷史賽日或場次時先清空舊內容。總覽下方加入異動列。各彩池持份分開顯示，金額統一用萬。計分不變。",
        "features": [
            "修正歷史頁串場",
            "總覽異動列",
            "分彩池持份",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "d5d38e4",
        "pr": 58,
        "title": "版本頁改為列出已上線的 PR 55、PR 56 和 PR 57",
        "summary": "版本頁目前線上版本改為當時伺服器上的版本。PR 55、PR 56 和 PR 57 已合入並部署，列在已上線。線上計分版本 scoring_version 仍為 4。572–575 已重建為計分版本 4。這四個賽日仍沒有連贏和位置Q 組合賠率的時間序列。",
        "features": [
            "已上線只列伺服器上的版本",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "0103a32",
        "pr": 57,
        "title": "各頁改為頁內分頁，臨場預設總覽",
        "summary": "臨場、歷史、統計、運維和版本頁改為頁內分頁，一次只顯示一個重區塊。臨場預設總覽，列出各指數目前靠前的馬。落飛指數和位置追趕指數的畫面分數改以點顯示，排名仍按原來分數。計分不變。",
        "features": [
            "窄屏只留常用分頁，其餘收入「更多」",
            "歷史和統計預設模擬投注回報",
            "總覽馬號按目前獨贏由熱到冷上色",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "5f8668b",
        "pr": 56,
        "title": "歷史區間節點時間軸，並收合全站長說明",
        "summary": "歷史頁的歷史區間排名曲線改為可點擊時間軸，節點為開始賠率、30'、15'、10'、5'、4'、3'、2'、1'、0'。點節點會用已存檢查點或開始賠率回看該區間；沒有紀錄的節點不補。臨場、歷史、統計、運維和版本頁的長說明預設收合，點問號才顯示。計分不變。",
        "features": [
            "歷史區間曲線可按節點回看",
            "各頁長說明預設收合",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "e2573c8",
        "pr": 55,
        "title": "版本頁改為列出已上線的 PR 52、PR 53 和 PR 54",
        "summary": "版本頁目前線上版本改為當時伺服器上的版本。PR 52、PR 53 和 PR 54 已合入並部署，列在已上線。線上計分版本 scoring_version 為 4。572–575 已重建為計分版本 4。這四個賽日仍沒有連贏和位置Q 組合賠率的時間序列。",
        "features": [
            "已上線只列伺服器上的版本",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "4c63276",
        "pr": 54,
        "title": "新增版本紀錄頁，列出已上線版本和未上線改動",
        "summary": "網站新增「版本」頁，按日期列出已上線版本和變更。已上線只列伺服器上的版本。已合入 main 但尚未部署的改動分開列出。未合入的改動列在未上線。",
        "features": [
            "新增「版本」頁",
            "新增 /api/changelog",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "22ff6b9",
        "pr": 53,
        "title": "孖寶併入獨贏側計分，並收緊綜合資金列表",
        "summary": "資金流入指數在保留連贏和位置Q 的同時，把孖寶池併入獨贏側，孖寶不單獨計分。落飛指數和位置追趕指數仍按賠率變化排名。綜合資金列表維持精簡金額，並在上方為每匹馬畫一條分段柱。計分版本升為 4。",
        "features": [
            "綜合資金列表顯示孖寶上、孖寶下和各池份額",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "c5df581",
        "pr": 52,
        "title": "連贏和位置Q 流入加入資金類指數",
        "summary": "資金類指數在兩幀都有已存組合賠率時，把連贏和位置Q 流入加進 ΔWIN＋ΔPLA。缺少組合賠率的間隔仍只用 ΔWIN＋ΔPLA。落飛指數和位置追趕指數仍按賠率變化排名。計分版本升為 3。572–575 仍沒有連贏和位置Q 組合賠率的時間序列，這些間隔仍只用 ΔWIN＋ΔPLA。",
        "features": [
            "區間資金指數、累計名次指數、突發流入指數和累計資金參考可計入組合流入",
            "綜合指數只因讀取這些名次而跟著變",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "ce33695",
        "pr": 50,
        "title": "綜合資金列表金額改用萬顯示",
        "summary": "綜合資金列表的金額改用「萬」顯示並保留兩位小數，例如 34,800 顯示為 3.48萬。小於 100 的金額仍保留整數。只改這張列表的顯示，其他頁面、接口數值和計分不變。",
        "features": [
            "獨贏、位置、流入，以及列表上方的突發和大額門檻，都用萬顯示",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "b64d834",
        "pr": 49,
        "title": "賠率用語改為落飛和回飛",
        "summary": "畫面用語改為落飛和回飛。落飛是獨贏賠率下跌，回飛是獨贏賠率上升。臨場、歷史和統計頁的指數名稱、說明、綜合指數分項和模擬投注都改用這套用語。計分和內部鍵名不變。",
        "features": [
            "賠率動向顯示落飛、持平、回飛",
            "即時流入異常改標獨贏落飛",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "74020ca",
        "pr": 48,
        "title": "臨場頁新增綜合資金列表",
        "summary": "臨場頁最上方新增綜合資金列表，每匹馬一行，同時看獨贏、位置、合計流入，以及連贏和位置Q 的占比與變化。金額由彩池總額和賠率估算。列表只供參考，不進入正式指數。封盤後停在封盤時的數字。",
        "features": [
            "流入達到突發門檻標「突發」，超過門檻 4 倍標「大額」",
            "已保存組合賠率時才顯示連贏和位置Q 欄",
            "新增 /api/money-list",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "ef2b2d3",
        "pr": 47,
        "title": "保存連贏和位置Q 組合賠率",
        "summary": "每次輪詢寫入快照時，另外保存連贏和位置Q 的組合賠率、彩池總額和時間。原有快照格式不變。正式指數和權重不變。",
        "features": [
            "組合資料寫到 data/combos/",
            "新增 cashflow combos 讀回某場組合賠率",
            "超過保留期的賽日會壓縮保存",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "fbf997d",
        "pr": 46,
        "title": "加入候選指數、唯讀評估和參考資料",
        "summary": "每個檢查點另外保存候選指數，供之後評估。新增唯讀指令 cashflow evaluate，比較候選指數、正式指數和市場熱門對照。候選指數不出現在模擬投注頁。正式指數、綜合指數權重和突發門檻不變。",
        "features": [
            "綜合指數下方顯示各指數頭 3 名重疊",
            "累計名次指數加入「T-30 後」參考欄",
            "騎練、檔位、評分和近績保存為參考資料，不參與計分",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "1cd0102",
        "pr": 45,
        "title": "改用市場熱門名稱",
        "summary": "模擬投注的對照改稱市場熱門對照，綜合指數旁改稱市場熱門名次。說明寫明指數名次按分數排列，市場熱門名次按當時獨贏賠率由熱到冷排列。桌面寬度下模擬投注表不再需要橫向捲動。",
        "features": [
            "市場熱門對照取代舊的對照名稱",
            "市場熱門名次取代舊的名次名稱",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "40aa1cc",
        "pr": 44,
        "title": "修正榜面並補上市場對照和歷史賽果",
        "summary": "統計總覽和選馬接口的落飛指數只列正分馬。封盤分成「封盤（最後一幀）」和「封盤（前1分鐘）」。歷史頁各榜顯示官方賽果名次。綜合指數權重和突發門檻不變。",
        "features": [
            "檢查點標明封盤前相對最新快照，封盤後固定為封盤前 N 分鐘",
            "歷史頁讀取唯讀的官方賽果",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "e1b4857",
        "pr": 42,
        "title": "模擬投注加入命中率和市場對照",
        "summary": "模擬投注表加入命中率、樣本數和市場熱門對照。含退出馬的注碼退回。封盤獨贏賠率與官方最終賠率不符的場次標為資料不完整，可以勾選排除。",
        "features": [
            "保存退出馬和官方最終獨贏賠率",
            "賠率已消失的馬移出累計名次和突發流入榜",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "19a4566",
        "pr": 41,
        "title": "長期保存檢查點、賽果和模擬投注",
        "summary": "原始快照和曲線仍保留最近 15 個賽日，刪除前先壓縮。檢查點、官方賽果和模擬投注改為長期保存。背景會為已結束的賽日寫入這些紀錄。計分不變。",
        "features": [
            "過期快照壓縮到 data/archive/snapshots/",
            "原始快照已刪除的賽日，仍可從檢查點或壓縮快照補算模擬投注",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "6b574c6",
        "pr": 40,
        "title": "移除累計資金參考下的殘留載入列",
        "summary": "臨場頁累計資金參考下方不再一直顯示「載入中…」。檢查點累計表不變。",
        "features": [],
    },
    {
        "date": "2026-12-30",
        "version": "e63d512",
        "pr": 39,
        "title": "修正封盤判定、基準和抽樣，並加入計分版本",
        "summary": "封盤改為開跑後獨贏池和位置池都靜止 90 秒才確認。尾段小於最終兩池合計 0.5% 的調整不移動封盤錨點。落飛指數和位置追趕指數改用彩池達到門檻的基準幀。累計名次和突發流入改按固定時間格計分。新紀錄的計分版本為 2。綜合指數權重不變。",
        "features": [
            "新增 scoring_version，舊紀錄標為舊版計分",
            "新增 cashflow rebuild，可重建舊賽日",
            "T-15 至 T-5、T-5 至 T-3 的 30 秒突發門檻分別調為 $40,000 和 $60,000",
        ],
    },
    {
        "date": "2026-12-30",
        "version": "dd1e371",
        "pr": 38,
        "title": "只輪詢實際場次，並顯示賽日日期",
        "summary": "輪詢只處理該賽日實際存在的場次，避免不存在的場次拖慢其他場。每個賽日編號旁顯示日期，例如 575 · 2026-12-29。手機上的歷史和統計賽日按鈕改為可橫向捲動。",
        "features": [
            "臨場和運維顯示賽日日期",
            "輪詢節奏本身不變",
        ],
    },
    {
        "date": "2026-12-29",
        "version": "c15399f",
        "pr": 30,
        "title": "回報文案改為模擬投注",
        "summary": "歷史頁和統計頁的回報標題、說明和空狀態改稱模擬投注。接口路徑和內部名稱不變。",
        "features": [
            "畫面統一使用模擬投注",
        ],
    },
    {
        "date": "2026-12-29",
        "version": "d94aa48",
        "pr": 29,
        "title": "賽果不完整時重新讀取官方結果",
        "summary": "已存賽果若場數不足，或缺少名次和派彩，模擬投注結算前會重新讀取馬會官方賽果。完整檔案繼續沿用，已結算場次不會被覆寫。",
        "features": [],
    },
    {
        "date": "2026-12-29",
        "version": "265f704",
        "pr": 37,
        "title": "檢查點寫入改為先寫暫存再取代",
        "summary": "檢查點和曲線先寫入暫存檔再取代正式檔，避免統計頁讀到寫到一半的檔案。讀取失敗時會從快照重建。統計刷新失敗時保留上一輪總覽。",
        "features": [],
    },
    {
        "date": "2026-12-29",
        "version": "8e73605",
        "pr": 36,
        "title": "撤銷兩段區間對照榜",
        "summary": "撤銷稍早加入的兩段區間資金指數對照榜。臨場頁回到只顯示區間資金指數。封盤後跳場的修正保留。",
        "features": [],
    },
    {
        "date": "2026-12-29",
        "version": "9a38af9",
        "pr": 35,
        "title": "短暫加入兩段區間對照榜",
        "summary": "臨場頁曾在區間資金指數旁加入兩段區間資金指數，把最近兩個有變動的間隔加總。統計、綜合指數和選馬接口仍用單一段區間。這項顯示隨後由下一筆紀錄撤銷。",
        "features": [],
    },
    {
        "date": "2026-12-29",
        "version": "4362b14",
        "pr": 34,
        "title": "封盤後不再連續跳兩場",
        "summary": "正在看的場次封盤後，仍跳到下一場未結束的賽事，並停在該場。不會因為沿用上一場的封盤狀態而立刻再跳一次。",
        "features": [],
    },
    {
        "date": "2026-12-29",
        "version": "109297d",
        "pr": 33,
        "title": "手動回到已封盤場次時先停留",
        "summary": "手動點回已封盤場次時先停留。封盤未滿 5 分鐘不跳走；滿 5 分鐘後若仍停在該場，再跳到下一場。封盤已超過 5 分鐘後才點回，打開時也不立刻跳走。",
        "features": [
            "場次狀態加入封盤時間，供頁面判斷停留時間",
        ],
    },
    {
        "date": "2026-12-29",
        "version": "a465e00",
        "pr": 32,
        "title": "快照沒有變動時保留區間排名",
        "summary": "區間資金指數停在最近一次彩池或賠率有變動的間隔。新快照若內容相同，不再把全場流入清成零。臨場、統計總覽和選馬接口使用同一排名。",
        "features": [],
    },
    {
        "date": "2026-12-27",
        "version": "5e85a33",
        "pr": 31,
        "title": "統計總覽可複製選馬接口",
        "summary": "統計頁指數總覽每一列加上複製按鈕，複製該指數的選馬接口地址。地址只帶指數和場次，預設使用最新賽日。",
        "features": [
            "新增 /api/v1/picks",
        ],
    },
    {
        "date": "2026-12-26",
        "version": "f34fdc6",
        "pr": 28,
        "title": "統計頁切換賽日後重載封盤模擬投注",
        "summary": "統計頁更換賽日後，重新載入該日目前檢查點和彩池的模擬投注。上一天的較晚回應不會蓋掉目前表格。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "03e0b7c",
        "pr": 27,
        "title": "統計頁賽日與 T-5 回報修正",
        "summary": "統計頁更換賽日後，標題和總覽跟隨所選賽日。T-5 等檢查點的模擬投注補上區間資金指數。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "3a7f62b",
        "pr": 25,
        "title": "統計總覽馬號改為圓形標記",
        "summary": "統計總覽的馬號改為圓形標記，樣式接近參考畫面。同一版本也納入統計總覽的後續排列調整。",
        "features": [
            "統計總覽以指數列顯示頭幾匹馬號",
        ],
    },
    {
        "date": "2026-12-26",
        "version": "f991b8e",
        "pr": None,
        "title": "統計總覽改為指數列，並加入綜合指數回報",
        "summary": "統計總覽改為每個指數一列。封盤模擬投注加入綜合指數。這筆提交直接進入 main，沒有對應的已合併拉取請求編號。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "918c6ca",
        "pr": None,
        "title": "統計總覽改為六張卡片",
        "summary": "統計總覽改為六張卡片，不另標 1 至 6 的名次，手機改為直向排列。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "5970627",
        "pr": None,
        "title": "統計頁新增指數總覽",
        "summary": "統計頁新增指數總覽，列出各指數目前靠前的馬號和即時名次變化。這筆提交直接進入 main。",
        "features": [
            "統計總覽成為統計頁的預設內容",
        ],
    },
    {
        "date": "2026-12-26",
        "version": "be8ef2e",
        "pr": None,
        "title": "榜面改用指數名稱",
        "summary": "畫面上的排名榜改稱指數。後來落飛指數再改用現名。這筆提交直接進入 main；內容與仍開啟的拉取請求 24 相同。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "36f7bc7",
        "pr": None,
        "title": "綜合排名改稱綜合指數",
        "summary": "畫面把綜合排名的舊稱改為綜合指數。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "7bbf4bb",
        "pr": None,
        "title": "檢查點改為一次計分",
        "summary": "檢查點節點改為一次計分，封盤日的模擬投注可以正常回應。這筆提交直接進入 main；內容與仍開啟的拉取請求 23 相同。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "fe6a782",
        "pr": None,
        "title": "進行中場次按鈕加上光暈",
        "summary": "臨場、近開和開跑中的場次按鈕加上可見光暈。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "1c59b96",
        "pr": None,
        "title": "未封盤場次保留檢查點回報",
        "summary": "檢查點模擬投注保持可見，尚未封盤的場次不再重建。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "242bd7b",
        "pr": None,
        "title": "新增統計頁",
        "summary": "新增統計頁，顯示檢查點分數、已鎖定節點，以及各檢查點的模擬投注。這筆提交直接進入 main。",
        "features": [
            "網站由臨場、歷史、運維擴為包含統計頁",
        ],
    },
    {
        "date": "2026-12-26",
        "version": "8748610",
        "pr": None,
        "title": "綜合指數缺賠率時沿用上一幀",
        "summary": "綜合指數的馬若最新一幀沒有賠率，改用最後一次可用賠率。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "118b461",
        "pr": None,
        "title": "綜合指數下方顯示分項名次",
        "summary": "綜合指數的馬號下方顯示賠率和各指數名次。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-26",
        "version": "496132a",
        "pr": None,
        "title": "臨場和歷史加入綜合指數",
        "summary": "臨場頁和歷史頁加入加權綜合排名，當時尚未使用綜合指數這個名稱。這筆提交直接進入 main。",
        "features": [
            "綜合排名按各指數名次加權",
        ],
    },
    {
        "date": "2026-12-26",
        "version": "00b0b2a",
        "pr": 20,
        "title": "排名曲線按鈕顯示線條顏色",
        "summary": "排名曲線的選馬按鈕底部加上色條，顏色與該馬曲線相同。臨場和歷史都適用。",
        "features": [],
    },
    {
        "date": "2026-12-24",
        "version": "cbb6801",
        "pr": None,
        "title": "模擬投注可按日期範圍看累計回報",
        "summary": "歷史頁的模擬投注可選日期範圍，查看期間累計回報。這筆提交直接進入 main。當時畫面尚未改用模擬投注這個名稱。",
        "features": [
            "開始日期和結束日期篩選",
        ],
    },
    {
        "date": "2026-12-24",
        "version": "c8837a0",
        "pr": None,
        "title": "忽略過期的模擬投注回應",
        "summary": "歷史頁更改篩選後，較早送出的回報結果不會蓋掉目前表格。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-24",
        "version": "2c27823",
        "pr": None,
        "title": "歷史回報表可在窄螢幕捲動",
        "summary": "歷史頁回報表在窄螢幕可以橫向捲動。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-24",
        "version": "810d225",
        "pr": None,
        "title": "歷史頁加入封盤模擬投注",
        "summary": "歷史頁按封盤時的指數名次，計算並保存模擬投注回報。這筆提交直接進入 main。當時畫面尚未改用模擬投注這個名稱。",
        "features": [
            "獨贏、位置、連贏、位置Q 按指數名單結算",
        ],
    },
    {
        "date": "2026-12-23",
        "version": "6c05464",
        "pr": None,
        "title": "落飛和位置追趕統計改為固定抽樣",
        "summary": "落飛指數和位置追趕指數的統計維持固定間隔抽樣，0 分不給名次。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-23",
        "version": "08ad239",
        "pr": None,
        "title": "新增落飛指數和位置追趕指數",
        "summary": "新增從基準幀累計到當下的落飛指數和位置追趕指數，只作參考。落飛越多分數越高。這筆提交直接進入 main。",
        "features": [
            "兩個指數封盤後凍結",
        ],
    },
    {
        "date": "2026-12-23",
        "version": "5798998",
        "pr": None,
        "title": "新增累計名次指數",
        "summary": "新增按相鄰時間格排名再累加分數的參考榜，後來定名為累計名次指數。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-23",
        "version": "141166b",
        "pr": None,
        "title": "早期突發門檻調高",
        "summary": "開跑前較早時段的突發流入門檻調高到 100,000。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-23",
        "version": "3428249",
        "pr": None,
        "title": "臨場檢查點跟隨刷新",
        "summary": "臨場檢查點節點跟隨最新樣本刷新，並統一賠率顯示格式。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-23",
        "version": "09f5780",
        "pr": None,
        "title": "臨場榜留在目前賽日",
        "summary": "臨場各榜留在目前賽日，接近封盤時重新整理。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-21",
        "version": "6dfb689",
        "pr": None,
        "title": "排名曲線預設顯示前 6 匹",
        "summary": "排名曲線預設只畫旁邊排名的前 6 匹，排名表仍列出全場。切換歷史場次時重設選馬。這筆合併直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-21",
        "version": "e52d32e",
        "pr": None,
        "title": "突發榜顯示大額金額",
        "summary": "突發流入榜顯示超過門檻的大額金額。這筆合併直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-21",
        "version": "dd753d9",
        "pr": None,
        "title": "場次按鈕對準目前顯示的場次",
        "summary": "場次按鈕的高亮改為目前畫面上的場次，避免歷史頁已切場但按鈕仍停在舊場。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-21",
        "version": "c4a1b57",
        "pr": None,
        "title": "突發流入改按金額門檻",
        "summary": "突發流入改按間隔長短對應的金額門檻計算，不再用相對自身基線的跳升。這筆提交直接進入 main。",
        "features": [],
    },
    {
        "date": "2026-12-21",
        "version": "caaa8e6",
        "pr": None,
        "title": "臨場改按相鄰快照排名，並保留 15 個賽日",
        "summary": "臨場流入改按每一次相鄰快照排名。原始資料保留由約 10 個賽日增至 15 個賽日。這筆提交直接進入 main。",
        "features": [
            "保留期內保存全部場次快照，方便重建曲線",
        ],
    },
    {
        "date": "2026-12-20",
        "version": "0d9d107",
        "pr": 19,
        "title": "臨場輪詢再加密",
        "summary": "T-30 至 T-15 改為每 15 秒，其後依序為 10 秒、5 秒，T-3 至封盤每 2 秒。2 秒下限改為按單場快照計算。",
        "features": [],
    },
    {
        "date": "2026-12-20",
        "version": "5020d48",
        "pr": 16,
        "title": "排名榜列出全場",
        "summary": "排名榜列出每一匹有可用賠率的馬，不再只列部分名次。零流入和負流入也列出。",
        "features": [],
    },
    {
        "date": "2026-12-20",
        "version": "e992165",
        "pr": 18,
        "title": "檢查點改按區間排名，並可回放名次曲線",
        "summary": "主要紀錄改為 T-30 至封盤各檢查點區間的資金和名次。累計金額只作參考。臨場和歷史可按節點回放，並畫出區間排名曲線。",
        "features": [
            "區間排名曲線以名次 1 在最上",
        ],
    },
    {
        "date": "2026-12-20",
        "version": "ce4b02e",
        "pr": 14,
        "title": "每場按自身節奏輪詢，並新增突發流入榜",
        "summary": "開盤後每一場按自身間隔輪詢。新增突發流入榜和即時流入異常，只作參考。其後突發改為絕對金額門檻。",
        "features": [
            "開盤至 T-120 每場每 5 分鐘輪詢",
            "T-120 至 T-30 每場每 2 分鐘輪詢",
        ],
    },
    {
        "date": "2026-12-19",
        "version": "a62803e",
        "pr": 12,
        "title": "已有賠率時提前結束休市",
        "summary": "即使上游仍標示未開跑，只要當日已有獨贏、位置賠率和彩池，且最後一場尚未結束，就視為賽日進行中，不再誤顯示休市。",
        "features": [],
    },
    {
        "date": "2026-12-17",
        "version": "1c660f9",
        "pr": 11,
        "title": "臨場頁改為只供顯示",
        "summary": "臨場頁拿掉視窗、自動刷新和重新載入。這些調整改放到運維頁的進階覆寫，不影響後端輪詢。",
        "features": [],
    },
    {
        "date": "2026-12-17",
        "version": "6751100",
        "pr": 10,
        "title": "新增場次列、歷史頁和運維頁",
        "summary": "臨場改用場次按鈕，不再使用下拉選單。新增歷史頁查看已存賽日，以及運維頁查看輪詢事件和間隔缺口。",
        "features": [
            "休市和封盤狀態更清楚",
        ],
    },
    {
        "date": "2026-12-17",
        "version": "8e0c9ac",
        "pr": 9,
        "title": "新增 J18 接口說明文件",
        "summary": "新增簡體中文的 J18 資金流接口說明，方便對接 /api/v1。",
        "features": [],
    },
    {
        "date": "2026-12-17",
        "version": "3b613bd",
        "pr": 8,
        "title": "新增 /api/v1 拉取接口",
        "summary": "新增給 J18 使用的 /api/v1 接口，包括健康檢查、賽日、場次、排名、曲線、檢查點和回放。網頁本身的接口維持開放。",
        "features": [
            "health、meeting、scenes、leaderboard、curves、checkpoints、replay",
        ],
    },
    {
        "date": "2026-12-17",
        "version": "637f2b1",
        "pr": 7,
        "title": "排名改為獨贏加位置，並保存多個賽日",
        "summary": "臨場排名改為 ΔWIN＋ΔPLA。曲線把獨贏和位置分開畫。檢查點使用封盤一詞。原始快照開始保留多個賽日。",
        "features": [
            "位置權重為 1.0，位置流入不打折",
        ],
    },
    {
        "date": "2026-12-17",
        "version": "83b4d14",
        "pr": 6,
        "title": "輪詢節奏加密",
        "summary": "按距開跑時間加密輪詢：較早每 5 分鐘或 2 分鐘，接近開跑後逐步加密到封盤前每 2 秒。",
        "features": [],
    },
    {
        "date": "2026-12-17",
        "version": "336a1d4",
        "pr": 5,
        "title": "新增檢查點排名",
        "summary": "新增 T-30、T-15、T-10、T-5、T-4、T-3、T-2、T-1 和封盤的檢查點榜。缺樣本時取最近一幀或內插。",
        "features": [],
    },
    {
        "date": "2026-12-17",
        "version": "c78284f",
        "pr": 4,
        "title": "新增臨場累積流入曲線和回放",
        "summary": "新增約最近 45 分鐘的每匹馬累積流入曲線，以及賽後回放。曲線資料另外保存。",
        "features": [
            "新增 /api/curves 和 /api/replay",
        ],
    },
    {
        "date": "2026-12-17",
        "version": "eea985b",
        "pr": 3,
        "title": "休市休眠和按開跑時間輪詢",
        "summary": "休市時降低輪詢。賽日中按距開跑時間調整讀取頻率，並從場次資料讀取開跑時間。",
        "features": [],
    },
    {
        "date": "2026-12-16",
        "version": "8eff0bc",
        "pr": 2,
        "title": "加入伺服器熱更新流程",
        "summary": "加入推送到 main 後嘗試熱更新伺服器的流程。目前該流程因未設定主機資料而不會成功，上線仍靠手動熱更新。",
        "features": [],
    },
    {
        "date": "2026-12-16",
        "version": "bdba473",
        "pr": 1,
        "title": "臨場獨贏資金流入排名初版",
        "summary": "第一版從 J18 讀取賠率和彩池，按獨贏占比估算每匹馬流入並排名。網頁可自動刷新，封盤後顯示已封盤並跳到下一場。",
        "features": [
            "命令列和網頁介面",
            "封盤後軟刷新仍回傳最後排名",
        ],
    },
    {
        "date": "2026-12-16",
        "version": "d40cb00",
        "pr": None,
        "title": "初始提交",
        "summary": "程式庫初始提交。這筆提交直接進入 main。",
        "features": [],
    },
]

# Open or otherwise not live. Status text must not describe these as already online.
UNRELEASED: list[dict[str, Any]] = [
    {
        "pr": 108,
        "version": "",
        "status": "未上線",
        "title": "T-3 至 T-1 抓取間隔改為 5 秒，T-1 起改為 3.05 秒",
        "summary": "抓取和前端刷新間隔：表定開跑前 3 至 1 分鐘由 2 秒改為 5 秒，前 1 分鐘起至封盤（包括延遲開跑）改為 3.05 秒。焦點場次和手動刷新也不快於 3.05 秒，其餘間隔不變。突發門檻改用獨立的間隔表，重試、監察和計分不變。",
    },
    {
        "pr": 82,
        "version": "940ae4d",
        "status": "未上線",
        "title": "獨贏、位置反推排除 999",
        "summary": "擬在獨贏和位置反推時排除 999 賠率。做法已獲同意，尚未決定上線，分支與 main 有衝突。",
    },
    {
        "pr": 65,
        "version": "099f70f",
        "status": "未上線",
        "title": "臨場頁 T-30 後顯示資金陰陽燭",
        "summary": "擬在臨場頁加入資金陰陽燭。負責人決定先不上線。",
    },
    {
        "pr": 59,
        "version": "51358eb",
        "status": "未上線",
        "title": "版本頁列出 PR 58",
        "summary": "較早的版本頁更新，沒有合入。內容已包含在目前的版本紀錄。",
    },
    {
        "pr": 15,
        "version": "e134cf3",
        "status": "未上線",
        "title": "各榜說明和 J18 拉取",
        "summary": "擬為臨場各榜加上繁體中文說明，並新增數個拉取接口。交接時仍在等待審閱，尚未合入目前的 main。",
    },
    {
        "pr": 13,
        "version": "3b2563b",
        "status": "未上線",
        "title": "早期的榜面說明",
        "summary": "只涵蓋少數榜面說明，已被拉取請求 15 取代。仍開啟，未合入 main。",
    },
    {
        "pr": 17,
        "version": "6d2f5b5",
        "status": "未上線",
        "title": "突發榜標記大熱和累計前四",
        "summary": "這項功能已放棄，分支與 main 衝突，沒有合入。",
    },
    {
        "pr": 23,
        "version": "7bbf4bb",
        "status": "未上線",
        "title": "統計頁和檢查點回報",
        "summary": "拉取請求仍開啟，因為目標分支不是 main。其最新提交 7bbf4bb 已在 main 歷史中，不是另一套尚未上線的統計頁。",
    },
    {
        "pr": 24,
        "version": "a376261",
        "status": "未上線",
        "title": "榜名改為指數名稱",
        "summary": "拉取請求仍開啟。其內容已以 36f7bc7、be8ef2e 進入 main，後來又改用落飛指數。",
    },
    {
        "pr": 21,
        "version": "0a90d49",
        "status": "未上線",
        "title": "早期的綜合指數",
        "summary": "綜合指數的早期版本，主要內容已進入 main。仍開啟，剩下的撤銷提交沒有合入。當時權重與現行不同。",
    },
]

CLOSED_UNMERGED: list[dict[str, Any]] = [
    {
        "pr": 51,
        "status": "已關閉，未合入",
        "title": "所有指數改用全彩池流入",
        "summary": "這項改動已關閉，沒有合入 main。位置流入本來就沒有打折。它會把落飛指數和位置追趕指數改為按流入計分，兩個指數因此幾乎相同。",
    },
]


def changelog_payload() -> dict[str, Any]:
    """JSON for the version page and tests."""
    current = next(item for item in RELEASES if item["version"] == LIVE_VERSION)
    main_head = MERGED_NOT_DEPLOYED[0] if MERGED_NOT_DEPLOYED else current
    return {
        "current_version": LIVE_VERSION,
        "live_version": LIVE_VERSION,
        "main_version": main_head["version"],
        "current_date": CURRENT_DATE,
        "scoring_note": SCORING_VERSION_NOTE,
        "current": current,
        "releases": RELEASES,
        "merged_not_deployed": MERGED_NOT_DEPLOYED,
        "unreleased": UNRELEASED,
        "closed_unmerged": CLOSED_UNMERGED,
        "source_note": "已上線只列伺服器上的版本。已合入 main 但尚未部署的改動分開列出。未合入的改動列在未上線。",
    }


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _meta(item: dict[str, Any], *, live: bool) -> str:
    bits = [_esc(item.get("date") or "")]
    bits.append(_esc(item.get("version") or ""))
    if item.get("pr"):
        bits.append("PR " + _esc(item["pr"]))
    if live:
        bits.append("已上線")
    elif item.get("status"):
        bits.append(_esc(item["status"]))
    return " · ".join(bit for bit in bits if bit)


def _features(item: dict[str, Any]) -> str:
    rows = item.get("features") or []
    if not rows:
        return ""
    lis = "".join(f"<li>{_esc(row)}</li>" for row in rows)
    return f"<ul>{lis}</ul>"


def render_changelog_html() -> str:
    """Server-rendered version list so the page is readable without extra script."""
    current = next(item for item in RELEASES if item["version"] == LIVE_VERSION)
    parts = [
        '<div class="ver-card current" id="changelogCurrent">',
        "<h2>目前線上版本</h2>",
        f'<p class="ver-meta">{_meta(current, live=True)}</p>',
        f"<p>{_esc(current['title'])}</p>",
        f"<p>{_esc(current['summary'])}</p>",
        f"<p class=\"hint\">{_esc(SCORING_VERSION_NOTE)} 只有伺服器上的版本標為已上線。目前線上版本是 {LIVE_VERSION}。</p>",
        "</div>",
    ]
    if MERGED_NOT_DEPLOYED:
        parts.append('<section class="panel" id="changelogMerged">')
        parts.append("<h2>已合入 main，尚未部署</h2>")
        parts.append('<p class="hint">以下已進入 main，但還沒有部署到伺服器，不標為已上線。</p>')
        for item in MERGED_NOT_DEPLOYED:
            parts.append('<article class="ver-card pending">')
            parts.append(f'<p class="ver-meta">{_meta(item, live=False)}</p>')
            parts.append(f"<h3>{_esc(item['title'])}</h3>")
            parts.append(f"<p>{_esc(item['summary'])}</p>")
            parts.append(_features(item))
            parts.append("</article>")
        parts.append("</section>")
    parts.append('<section class="panel" id="changelogReleases">')
    parts.append("<h2>已上線版本</h2>")
    parts.append('<p class="hint">由新到舊。只列伺服器上已有的版本。版本號是當時進入 main 的提交。</p>')
    for item in RELEASES:
        current_cls = " current" if item["version"] == LIVE_VERSION else ""
        parts.append(f'<article class="ver-card{current_cls}">')
        parts.append(f'<p class="ver-meta">{_meta(item, live=True)}</p>')
        parts.append(f"<h3>{_esc(item['title'])}</h3>")
        parts.append(f"<p>{_esc(item['summary'])}</p>")
        parts.append(_features(item))
        parts.append("</article>")
    parts.append("</section>")
    parts.append('<section class="panel" id="changelogUnreleased">')
    parts.append("<h2>未上線</h2>")
    parts.append('<p class="hint">以下仍開啟或尚未合入 main，不代表已經上線。</p>')
    for item in UNRELEASED:
        parts.append('<article class="ver-card pending">')
        parts.append(f'<p class="ver-meta">{_meta(item, live=False)}</p>')
        parts.append(f"<h3>{_esc(item['title'])}</h3>")
        parts.append(f"<p>{_esc(item['summary'])}</p>")
        parts.append("</article>")
    parts.append("</section>")
    parts.append('<section class="panel" id="changelogClosed">')
    parts.append("<h2>已關閉未合入</h2>")
    for item in CLOSED_UNMERGED:
        parts.append('<article class="ver-card pending">')
        parts.append(f'<p class="ver-meta">{_meta(item, live=False)}</p>')
        parts.append(f"<h3>{_esc(item['title'])}</h3>")
        parts.append(f"<p>{_esc(item['summary'])}</p>")
        parts.append("</article>")
    parts.append("</section>")
    return "\n".join(parts)
