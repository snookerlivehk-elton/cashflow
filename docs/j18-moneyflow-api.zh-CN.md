# J18 资金流拉取 API（`/api/v1`）

cashflow 对外稳定 JSON 接口，供 J18（或其它轮询方）读取临场资金流排名与场次生命周期。与现有 UI 同机提供：阿里云 `47.83.164.64:8888`。

**得分：** 临场合计金额 = **ΔWIN + ΔPLA**，两帧都有已存组合赔率时再加 **Δ连赢 + Δ位置Q**（`pla_weight=1.0`，各彩池按全额计算）。孖宝独立，不计入正式计分。缺少组合赔率时仍按 ΔWIN＋ΔPLA，不补造组合赔率。每匹马另返回 `delta_win` / `delta_pla`；这里的 `delta_win` 是独赢增量，不含孖宝。有组合流入时另返回 `delta_combo`。落飞指数和位置追赶指数仍按赔率变化排名。  
**封盘：** `lifecycle=SEALED`，`race_state=sealed`，`sealed=true`，`sealed_zh="封盤"`（字段值保持繁体产品文案）。开跑后独赢池和位置池连续 90 秒不变即判定封盘，封盘锚点是最后一次彩池变化（忽略末尾不足最终 WIN+PLA 彩池 0.5% 的小调整）。  
**基准帧与时间格：** 累计名次指数、落飞指数、位置追赶指数、突发流入指数都从基准帧开始。基准帧是独赢池和位置池都达到 200000、且没有 999 赔率的第一帧；未达到前暂不计分，到 T-30 仍未达到则改用 T-30 那一帧。固定时间格按时钟对齐：T-120 前每 5 分钟，T-120 至 T-30 每 2 分钟，T-30 至封盘每 30 秒；只计已结束的格子，封盘时补上最后一格。

浏览器用的 UI 路由仍在 `/api/*`（无 `/v1`），行为不变、默认开放。

## 鉴权

| 环境变量 | 效果 |
| --- | --- |
| 未设置或空 `CASHFLOW_API_KEY` | `/api/v1/*` 全部开放 |
| `CASHFLOW_API_KEY=<secret>` | v1 需带 key（`/api/v1/health` 始终免 key） |

传 key 方式：

- Header：`X-API-Key: <secret>`
- Header：`Authorization: Bearer <secret>`
- Query：`?api_key=<secret>`

```bash
export HOST=http://47.83.164.64:8888
export KEY=…   # 与服务器上 CASHFLOW_API_KEY 相同

curl -sS -H "X-API-Key: $KEY" "$HOST/api/v1/meeting"
curl -sS -H "X-API-Key: $KEY" "$HOST/api/v1/leaderboard?scene=5"
```

## 接口一览

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/api/v1/health` | `{ok, api_version, auth_required}` — 免 key |
| GET | `/api/v1/meeting` | 当日会议 + 全部场次 |
| GET | `/api/v1/scenes` | 仅场次列表 |
| GET | `/api/v1/history` | 保留约 15 个赛马日 + 每场曲线/检查点有无（检查点、赛果和模拟投注记录长期保存）；`days[].race_date` 为香港时间赛马日期（`YYYY-MM-DD`，未知时为 `null`） |
| GET | `/api/v1/ops` | 运维事件环 + 临场间隔缺口（代理/协调覆盘用） |
| GET | `/api/v1/leaderboard?scene=&window=` | 临场榜（区间资金指数）：该场最近一段滚动时间窗内的全彩池流入（全场有可用赔率的马）。孖宝独立，不计入。有组合赔率时包含连赢和位置Q。`window` 已忽略，窗长按距开跑时间决定。封盘后停在封盘前最后一段窗口。 |
| GET | `/api/v1/curves?scene=&date_id=` | 降采样累计 WIN/PLA 曲线（历史可带 `date_id`） |
| GET | `/api/v1/checkpoints?scene=&label=&date_id=` | T-30…封盤全场区间全彩池流入与该区间排名；累计金额仅参考；`label` 可筛单帧 |
| GET | `/api/v1/replay?scene=&index=&date_id=` | 曲线回放切片 |
| GET | `/api/v1/replay?scene=&label=&date_id=` | 按检查点节点回放该区间排名（`label=T-5` 或 `SEALED`，界面显示「封盤」） |
| GET | `/api/v1/anomalies?scene=&date_id=` | 突发流入指数 + 大额流入 + 即时流入异常（从基准帧起按固定时间格计算；按每格全彩池流入金额门槛（有组合赔率时包含连赢和位置Q），门槛随格子长度缩放；超过该门槛 4 倍另记大额。不是累计金额，也不是该马自身基数的比例） |
| GET | `/api/v1/candles?scene=&date_id=` | 已存每匹马资金阴阳烛。只读已存档，打开不重算。未生成时 `ready=false`。历史可带 `date_id` |
| GET | `/api/v1/index-step?scene=&date_id=&at=` | 区间资金指数页的时间轴和最新棒形图。带 `at` 时返回该帧。棒形图按当时独赢赔率由热到冷，柱子分成 T30 前累计、T30 后累计和本次流入，并带上一个节点到当前帧的流入、占比和倾向。只读 |
| GET | `/api/v1/pool-index?scene=&date_id=` | 各彩池单独的区间资金和累计名次：独赢、位置、连赢、位置Q。只作展示，不计入综合指数。独赢只计独赢池，不含孖宝。历史可带 `date_id` |
| GET | `/api/v1/fund-frames?scene=&date_id=` | 已封盘场次的资金表逐帧快照。尚未算好时 `ready=false`。历史可带 `date_id` |
| GET | `/api/v1/index-frames?scene=&date_id=` | 已封盘场次每一帧的区间资金和累计名次，含合并和各彩池。与 fund-frames 一起生成 |
| GET | `/api/v1/flow-trend?scene=&date_id=&at=` | 展示用资金趋向指数：每匹马基础分加趋向分，最高 100。只读，不计入综合指数。临场和回放都从预定开跑时间倒数；开跑前 30 分钟之前只有基础分。`picks` 是预定开跑前 10 分钟的前 6 名。`at` 读取该帧。柱子按当时独赢赔率由热到冷。历史可带 `date_id` |
| GET | `/api/v1/alerts?scene=&date_id=&at=` | 展示用异动提醒：从预定开跑前 30 分钟起，到封盘。只读，不计入综合指数。`at` 截到该时刻。历史可带 `date_id` |
| GET | `/api/v1/fund-board?scene=&date_id=&at=` | 展示用资金表：每匹马一行，含马名和档位。分数按 1万＝0.1分。热钱是独赢、位置、连赢、位置Q 估算投注额加总后再换算，孖宝先不加。默认按热钱从高到低。`at` 读取该时刻已存累计。`timeline` 列出可切换帧，以及 T30、T15、T10、T5、T3、T2、T1 和封盘节点。不改正式指数。历史可带 `date_id` |
| GET | `/api/v1/fund-horse?scene=&horse=&date_id=&at=` | 一匹马的分类分数、金额、赔率、马名、档位、骑师和练马师。`at` 列出分钟快照和该帧。只读 |
| GET | `/api/v1/money-list?scene=&date_id=` | 综合资金列表：每匹马的独赢、位置估算金额和最新突发时间格的流入，以及连赢、位置Q 的半份估算金额。封盘后停在封盘时的数字。历史可带 `date_id` |
| GET | `/api/v1/rank-points?scene=&date_id=` | 累计名次指数：从基准帧到封盘，每个固定时间格按全彩池流入排名给分后加总。只作参考，不取代区间资金指数。封盘后冻结在封盘时的累计。历史可带 `date_id` |
| GET | `/api/v1/index-boards?scene=&date_id=` | 落飞指数 + 位置追赶指数。都从基准帧累计到当下，封盘后冻结在封盘节点。不是区间资金指数。历史可带 `date_id` |
| GET | `/api/v1/consensus?scene=&date_id=` | 综合指数：六种排序按名次换分后加总，只返回综合分最高的 6 匹。历史可带 `date_id` |
| GET | `/api/v1/picks?board=&scene=` | 统计总览中某一指数的临场前 6 名马号，按名次排列。只取当前赛马日 |
| GET | `/api/v1/stake-calc?scene=&date_id=&pool=&banker=&legs=&budget=` | 智识算试算。只读，不落注，也不改正式指数。不带 `pool` 时只返回该场连赢、位置Q 赔率；带 `pool` 时按本金分配注码，每注 $10。封盘后用最后记录的赔率。历史可带 `date_id` |
| GET | `/api/v1/live-picks?board=&scene=` | 临场总览某一策略当前靠前马号。`board` 与场次对照见 [live-picks-api.zh-CN.md](live-picks-api.zh-CN.md) |

## 响应示例

### `GET /api/v1/health`

```json
{"ok": true, "api_version": "v1", "auth_required": true}
```

### `GET /api/v1/meeting`（节选）

```json
{
  "api_version": "v1",
  "meeting_active": true,
  "running_status": 1,
  "date_id": 571,
  "focus_scene": 5,
  "poller_running": true,
  "default_scene": 5,
  "default_window_sec": 0,
  "late_window_sec": 2700,
  "ranking": {
    "score_basis": "delta_win + delta_pla + delta_qin + delta_qpl",
    "pla_weight": 1.0,
    "sealed_label_zh": "封盤",
    "disclaimer": "estimated from pool + odds; not official per-horse investment"
  },
  "scenes": [
    {
      "scene_num": 5,
      "lifecycle": "LATE",
      "race_state": "open",
      "sealed": false,
      "sealed_zh": null,
      "snapshot_count": 42,
      "date_id": 571,
      "fetched_at": "2026-12-16T20:17:37+08:00",
      "minutes_to_post": 8.5
    },
    {
      "scene_num": 4,
      "lifecycle": "SEALED",
      "race_state": "sealed",
      "sealed": true,
      "sealed_zh": "封盤",
      "message": "已開賽／已封盤（彩池已靜止）"
    }
  ]
}
```

### `GET /api/v1/leaderboard?scene=5`（节选）

```json
{
  "api_version": "v1",
  "scene_num": 5,
  "window_sec": 0,
  "lifecycle": "NEAR",
  "race_state": "open",
  "sealed": false,
  "pool": "WIN+PLA",
  "delta_pool": 45000.0,
  "delta_pool_win": 32000.0,
  "delta_pool_pla": 13000.0,
  "ranking": {"score_basis": "delta_win + delta_pla + delta_qin + delta_qpl", "pla_weight": 1.0, "sealed_label_zh": "封盤"},
  "leaderboard": [
    {
      "rank": 1,
      "horse": "7",
      "delta_investment_est": 21000.0,
      "delta_win": 15000.0,
      "delta_pla": 6000.0,
      "share_of_delta_pool": 0.4667,
      "odds_t1": 3.1,
      "odds_t2": 2.9,
      "confidence": "high",
      "shortened": true,
      "score": 21000.0
    }
  ],
  "flags": [],
  "suggested_refresh_sec": 8,
  "snapshot_count": 42
}
```

字段要点：

- `leaderboard`：列出该场有可用赔率的全部马匹（含合计为 0 或负数）；按这一段滚动时间窗的全彩池流入由大到小。没有金额的马排在后面，对应金额字段为 `null`
- `delta_investment_est` / `score`：这一段窗口首尾相减的合计增量（有组合赔率时为 ΔWIN＋ΔPLA＋Δ连赢＋Δ位置Q，否则为 ΔWIN＋ΔPLA）。孖宝不计入。彩池增长且某马差额为负时，该马计 0，正差额按比例缩放到彩池变化。不是累计金额
- `delta_win` / `delta_pla`：同一窗口的分池增量。`delta_win` 是独赢增量，不含孖宝
- `delta_combo`：同一窗口的连赢和位置Q 流入；缺少组合赔率时不返回
- `shortened`：该窗口独赢赔率是否落飞（下跌）
- `window.kind`：`rolling_<秒数>s`。T-120 前 1200 秒，T-120 至 T-30 600 秒，T-30 至 T-5 60 秒，T-5 起 30 秒。封盘后 `t2` 停在封盘前最后一次变化
- `suggested_refresh_sec`：建议轮询间隔（秒）

### `GET /api/v1/curves?scene=5`（节选）

仅精简序列（非原始 JSONL）。每个点含 `cum` / `cum_win` / `cum_pla`。

```json
{
  "api_version": "v1",
  "scene_num": 5,
  "sealed": false,
  "series": {
    "scene_num": 5,
    "horses": ["7", "1", "2"],
    "points": [
      {
        "t": "2026-12-16T20:10:00+08:00",
        "cum": {"7": 1000.0},
        "cum_win": {"7": 800.0},
        "cum_pla": {"7": 200.0},
        "lifecycle": "LATE"
      }
    ]
  }
}
```

### `GET /api/v1/checkpoints?scene=5&label=SEALED`（节选）

```json
{
  "api_version": "v1",
  "scene_num": 5,
  "label": "SEALED",
  "board": {
    "frames": [
      {
        "label": "SEALED",
        "t": "2026-12-16T20:41:05+08:00",
        "leaderboard": [
          {"rank": 1, "horse": "7", "delta_investment_est": 88000.0, "delta_win": 60000.0, "delta_pla": 28000.0}
        ]
      }
    ]
  },
  "sealed_frame": { "label": "SEALED", "t": "…" }
}
```

`board.scoring_version` 为计分版本（当前 6，无版本记录视为 1）；版本 3 起资金流入包含连赢和位置Q，版本 5 起孖宝独立，不计入正式计分。版本 6 起区间流入改为滚动时间窗，首尾相减，负差额归零后再按占比分配。每帧 `lag_sec` 是计分快照早于节点的秒数，超过 60 秒会标记 `stale_sample`。`stat_boards.candidates` 存候选指数（`interval_5m`、`consensus_5m`、`pla_catchup_v2`、`rank_points_late`、`odds_shorten_late`、`pla_catchup_late`），不进入正式指数或 `picks`。

### `GET /api/v1/anomalies?scene=5`（节选）

同一接口同时返回两张榜，均由原始快照按固定时间格计算，不读曲线或检查点。历史场次可带 `date_id`。`count_hint_zh` / `live_hint_zh` 为繁体产品文案。

- `count_board`：**突发流入指数**。时间窗为基准帧到现在，直至封盘。按 `event_count` 从高到低；次数相同则 `large_count` 较多者在前，再比最近一次。`rank_basis=sudden_inflow_event_count`，`cumulative_amount_ranked=false`。最新计分帧已没有独赢赔率的马不列出。
- `events`：突发和大额流入记录，按时间从新到旧，只供展示，不改变排名。即时页的异动列读取这份记录。
- `live_board`：**即时流入异常**。只看最新一个时间格；该格全彩池流入达到金额门槛的马列入。按该格合计金额由大至小排列，金额相同再按马号。最新一格不再达标则该马下榜（可为空数组）。`win_odds_shortened` 表示该格独赢赔率是否落飞。
- `large_board`：大额流入次数榜。同一格金额超过门槛 4 倍记一次大额。`count_board` 另含 `last_large_amount` / `max_large_amount`。
- 突发判定：一个固定时间格内该马全彩池流入（有组合赔率时包含连赢和位置Q）达到绝对金额门槛；门槛不变，待下一赛马日的真实组合数据再调整。名义门槛为 5 分钟 100000、2 分钟 100000、15 秒 20000、10 秒 25000、5 秒 30000、2 秒 45000，按格子秒数／名义秒数缩放。各阶段实际门槛：T-120 前 100000、T-120 至 T-30 100000、T-30 至 T-15 40000、T-15 至 T-5 40000、T-5 至 T-3 60000、T-3 至封盘 675000。其中 T-15 至 T-3 使用固定值，见 `late_bucket_thresholds`。不是该马自身基数的比例。间隔过长不算突发。
- `latest_interval`：最新一个时间格的起止时间、是否为短间隔，以及该格门槛。

```json
{
  "api_version": "v1",
  "scene_num": 5,
  "date_id": 571,
  "lifecycle": "LATE",
  "race_state": "open",
  "sealed": false,
  "sealed_zh": null,
  "snapshot_count": 42,
  "interval_count": 41,
  "rank_basis": "sudden_inflow_event_count",
  "cumulative_amount_ranked": false,
  "count_hint_zh": "顯示每匹馬的突發流入指數、大額流入次數…直至封盤…",
  "live_hint_zh": "顯示最新一個固定時間格剛達到突發金額門檻的馬…",
  "count_board": [
    {
      "rank": 1,
      "horse": "9",
      "event_count": 3,
      "last_event_at": "2026-12-16T20:35:00+08:00",
      "odds_win": 16.0,
      "odds_pla": 5.6
    }
  ],
  "live_board": [
    {
      "horse": "9",
      "t": "2026-12-16T20:35:00+08:00",
      "delta_win": 42000.0,
      "delta_pla": 18000.0,
      "win_odds_shortened": true,
      "odds_win_t1": 20.0,
      "odds_win_t2": 16.0
    }
  ],
  "latest_interval": {
    "t1": "2026-12-16T20:30:00+08:00",
    "t2": "2026-12-16T20:35:00+08:00",
    "duration_sec": 300.0,
    "short": true
  }
}
```


### `GET /api/v1/candles?scene=5`（节选）

只读已存的每匹马资金阴阳烛，不是正式指数。保留窗口内的赛日读同一份档案，打开页面不重算。更早且已压缩的赛日由历史页从压缩快照重画；本接口仍只读已存烛图。单场确认封盘后或赛日完结批次写入。尚未生成时 `ready=false`，并给出 `message_zh`。已生成时 `ready=true`。每根烛是该马在 30 秒一格的资金流入，相对该彩池同一格流入的百分比；百分比只表示集中程度。彩池分开：独赢、位置、孖宝上、孖宝下。金额单位为萬的展示由页面处理，接口仍返回已存数值。综合烛把独赢、位置、本场孖宝，以及有组合赔率时的连赢、位置Q 半份加总后再除以这些彩池的合计流入，不是各彩池百分比的平均。孖宝下不并入综合。

```json
{
  "api_version": "v1",
  "ready": false,
  "scene_num": 5,
  "date_id": 571,
  "message_zh": "燭圖尚未生成。單場確認封盤後或賽日完結批次會寫入，打開頁面不會重算。"
}
```



### `GET /api/v1/index-step?scene=5`

返回区间资金指数页的时间轴和棒形图数据。`at` 可指定一帧。棒形图按当时独赢赔率由热到冷排列，柱子分成 T30 前累计、T30 后累计和本次流入；本次流入按 T5 前 3 分钟、T5 起 30 秒计算，与 T30 重叠的部分只算在本次流入。下方另列上一个节点到当前这一帧的流入、占比和倾向。只读。

### `GET /api/v1/pool-index?scene=5`

各彩池单独计算的区间资金和累计名次。算法与合并指数相同，只作展示，不计入综合指数。独赢只计独赢池，不含孖宝。连赢和位置Q 的组合金额由两匹马平分；缺少组合赔率的间隔略过。

### `GET /api/v1/fund-frames?scene=5` 与 `GET /api/v1/index-frames?scene=5`

只对已封盘场次预计算。尚未完成时返回 `ready=false`。`index-frames` 含合并和各彩池的区间资金与累计名次。

### `GET /api/v1/flow-trend?scene=5`

返回这一帧的资金趋向指数。`trend` 为打包数组：起点、终点、标记和每匹马一行。基础分来自独赢和位置份额，趋向分来自预定开跑前 30 分钟起的持续超额流入，尺度随节点调整。`picks` 是预定开跑前 10 分钟的前 6 名。只读，不计入综合指数。`at` 可指定一帧。

### `GET /api/v1/alerts?scene=5`

返回这场从预定开跑前 30 分钟起的异动提醒，由早到晚。只读，不计入综合指数。`at` 可截到某一时刻。

### `GET /api/v1/fund-board?scene=5`（节选）

展示用资金表，不进入正式综合指数，也不改突发正式计分。每匹马一行。分数 = 该分类估算投注额 / 100000，即 1万＝0.1分。热钱把独赢、位置、连赢、位置Q 的估算投注额直接加总后再换算。默认按热钱从高到低。孖宝先不加。连赢和位置Q 没有组合赔率时不显示每匹马拆分，这两类也不加入热钱。列表另给独赢赔率3' 和热钱3'：开跑前 5 分钟以前对照不晚于 3 分钟前的最后一帧，开跑前 5 分钟起对照不晚于 30 秒前的最后一帧。异常标记同时要求升幅和该时段现行绝对金额；对照间隔超过 12 分钟不标。正式突发指数仍只看绝对金额。`at` 为某一时刻时，只返回该刻已累计的投注额和分数。`timeline` 列出赔率或彩池有变化的快照，以及 T30 至封盘节点。历史可带 `date_id`。

### `GET /api/v1/fund-horse?scene=5&horse=1`

返回这一匹马的分类分数、原始金额、赔率、马名、档位、骑师和练马师。`horse` 必填，缺少时返回 400。

### `GET /api/v1/money-list?scene=5`（节选）

综合资金列表，仅供参考，不进入任何指数。`rows` 每匹马一行，按 `total.inflow` 从大到小，相同则独赢赔率较低者在前。`win.money` / `pla.money` 由彩池总额和赔率估算；`inflow` 是 `window` 所示最新一个突发时间格内的流入；`total.inflow` 是全彩池流入（有组合赔率时包含连赢和位置Q）。金额由页面以萬显示，接口仍返回港元。`mark` 为 `burst`（达到 `threshold`）、`large`（超过 `large_threshold`，即门槛 4 倍）或 `null`；间隔过长时 `threshold` 为 `null`，不标记。`market_rank` 是市场热门名次，按当时独赢赔率由热到冷。`qin` / `qpl` 仍返回 `share`，是含该马的连赢、位置Q 组合占比合计，全场合计为 2。页面显示半份估算金额，即 `share / 2 × 该彩池总额`，全场合计等于该彩池总额。`change` 是占比变化。没有真实组合赔率时不补造每匹马份额，`qin` / `qpl` 为 `null`，`has_combos=false`。有孖宝资料时每行另有 `dbl_up` / `dbl_down`，顶层 `double` 和 `pools` 给出孖宝与各彩池摘要；没有资料时为 `null`。未达基准帧时 `rows` 为空，`empty_reason` 给出原因。封盘后停在封盘时的数字。

```json
{
  "api_version": "v1",
  "scene_num": 5,
  "date_id": 571,
  "race_state": "open",
  "sealed": false,
  "sealed_zh": null,
  "window": {"t1": "2026-12-16T20:34:30+08:00", "t2": "2026-12-16T20:35:00+08:00", "bucket_sec": 30},
  "threshold": 40000.0,
  "large_threshold": 160000.0,
  "has_combos": true,
  "empty_reason": null,
  "rows": [
    {
      "horse": "3",
      "odds_win": 4.2,
      "odds_pla": 1.8,
      "win": {"money": 820000.0, "inflow": 45000.0, "mark": "burst"},
      "pla": {"money": 410000.0, "inflow": 12000.0, "mark": null},
      "total": {"inflow": 57000.0, "mark": "burst"},
      "qin": {"share": 0.31, "change": 0.012, "inflow": 30000.0, "mark": null},
      "qpl": {"share": 0.28, "change": 0.008, "inflow": 18000.0, "mark": null}
    }
  ],
  "hint_zh": "顯示每匹馬的獨贏和位置金額、流入，以及連贏和位置Q 的半份估算金額…"
}
```

### `GET /api/v1/rank-points?scene=5`（节选）

参考榜，不读检查点插值。`leaderboard` 按累计 `points` 从高到低；分数相同则马号小的在前。`points_by_rank` 给出第 1 名到第 8 名的分值。按固定时间格计分，只计独赢池、位置池、独赢赔率或位置赔率有变的格子。`usable_intervals` 是计分的格子数，`window.t1` 是基准帧时间。`late_points` 只计预定开跑前 30 分钟之后的分数，仅供参考，名次仍按 `points`。最新计分帧已没有独赢赔率的马不列出。`hint_zh` 为繁体产品文案。

```json
{
  "api_version": "v1",
  "scene_num": 5,
  "date_id": 571,
  "lifecycle": "LATE",
  "race_state": "open",
  "sealed": false,
  "sealed_zh": null,
  "rank_basis": "interval_rank_points",
  "is_reference": true,
  "replaces_latest_interval_rank": false,
  "frozen": false,
  "usable_intervals": 12,
  "points_by_rank": {"1": 8, "2": 7, "3": 6, "4": 5, "5": 4, "6": 3, "7": 2, "8": 1},
  "window": {"kind": "adjacent_rank_points", "t1": "…", "t2": "…"},
  "leaderboard": [
    {"rank": 1, "horse": "3", "points": 42, "late_points": 18, "odds_win": 4.2}
  ],
  "hint_zh": "參考用，不取代區間資金指數。由基準幀起…"
}
```

### `GET /api/v1/index-boards?scene=5`（节选）

参考榜。`baseline=pool_threshold`，`baseline_min_pool=200000`，`first_at` 是基准帧时间；改用 T-30 那一帧时 `baseline_fallback=true`。`candidates` 另含从 T-30 起算的 `odds_shorten_late` 和 `pla_catchup_late`。`shorten.leaderboard` 按落飞分数从高到低；`gap_widen.leaderboard` 按位置钱差距扩大分数从高到低。0 分不给名次。`top6` 只含正分马。`hint_zh` 为繁体产品文案。本接口不提供命中率，`hit_rate_available=false`。

```json
{
  "api_version": "v1",
  "scene_num": 5,
  "date_id": 571,
  "lifecycle": "LATE",
  "race_state": "open",
  "sealed": false,
  "sealed_zh": null,
  "is_reference": true,
  "replaces_latest_interval_rank": false,
  "frozen": false,
  "baseline": "pool_threshold",
  "baseline_min_pool": 200000.0,
  "baseline_fallback": false,
  "hit_rate_available": false,
  "shorten": {
    "kind": "shorten",
    "top6": ["3"],
    "leaderboard": [
      {"rank": 1, "horse": "3", "score": 0.18, "ratio": 0.82}
    ],
    "hint_zh": "參考用，不取代區間資金指數。基準是獨贏池和位置池都達到 $20 萬…"
  },
  "gap_widen": {
    "kind": "gap_widen",
    "top6": ["3"],
    "leaderboard": [
      {"rank": 1, "horse": "3", "score": 0.04}
    ],
    "hint_zh": "參考用，不取代區間資金指數。基準是獨贏池和位置池都達到 $20 萬…"
  }
}
```

### `GET /api/v1/consensus?scene=5`（节选）

综合指数。`weights` 为区间资金指数 30、累计名次指数 15、落飞指数 20、位置追赶指数 20、累计资金参考 10、突发流入指数 5。`horses` 只含综合分最高的 6 匹。`ranks` 是各指数上的名次，没有名次则为 null。`market_rank` 是市场热门名次，按当时独赢赔率由热到冷排列。`overlap` 列出各指数前 3 名与其他指数及市场热门前 3 名的重叠匹数。

```json
{
  "api_version": "v1",
  "scene_num": 5,
  "date_id": 571,
  "title": "綜合指數",
  "top_n": 6,
  "weights": {"interval": 30, "rank_points": 15, "shorten": 20, "gap": 20, "cumulative": 10, "sudden": 5},
  "horses": [
    {
      "rank": 1,
      "horse": "3",
      "score": 42.0,
      "market_rank": 2,
      "ranks": {"interval": 1, "rank_points": 2, "shorten": 1, "gap": 3, "cumulative": 2, "sudden": 4}
    }
  ]
}
```

### `GET /api/v1/stake-calc?scene=5`

返回智识算所需的连赢、位置Q 赔率。加上 `pool=QIN` 或 `QPL` 或 `BOTH`，以及 `legs` 和 `budget` 后，返回各组合注码。`banker` 可选。只读。

### `GET /api/v1/picks?board=consensus&scene=5`

返回统计页总览里该指数一行的前 6 名马号，顺序与页面从左到右一致。`odds_shorten` 只返回正分马。`board` 必填，可选：`consensus`（综合指数）、`latest_interval`（区间资金指数）、`odds_shorten`（落飞指数）、`pla_catchup`（位置追赶指数）、`rank_points`（累计名次指数）、`burst_count`（突发流入指数）。`board` 无效返回 400。只取当前赛马日，不支持 `date_id`。

```json
{
  "api_version": "v1",
  "board": "consensus",
  "scene": 5,
  "date_id": 571,
  "sealed": false,
  "horses": [3, 1, 2, 4, 5, 6]
}
```

## 建议的 J18 轮询流程

1. `GET /api/v1/meeting`（或 `/scenes`）→ 选开放／临场场次；跳过 `sealed` / `finished`。
2. 按接近 `suggested_refresh_sec` 的节奏请求 `GET /api/v1/leaderboard?scene=N`。榜面是截至最新一帧的滚动时间窗内的全彩池流入，每次更新都重算。孖宝独立，不计入。有组合赔率时包含连赢和位置Q。新快照若池子和赔率都没变，排序保持上一轮。榜面含该场有可用赔率的全部马匹。封盘后该接口停在封盘前最后一段窗口，不改成累计。
3. 需要图表或 T-N 区间榜时再拉 `curves` / `checkpoints`。`checkpoints` 仍保留 T-30 到封盘的节点区间，主排序是该节点区间的全彩池流入，不是累计金额；每帧返回全场马匹。按节点回放用 `replay?label=`。
4. 需要突发次数或最新跳升名单时拉 `GET /api/v1/anomalies?scene=N`（`count_board` / `live_board`）。
5. 需要累计名次指数时拉 `GET /api/v1/rank-points?scene=N`。这不是区间资金指数：每个固定时间格第 1 名 8 分直到第 8 名 1 分，再加总；封盘后 `frozen=true`，榜面停在封盘时的累计。
6. 需要落飞指数或位置追赶指数时拉 `GET /api/v1/index-boards?scene=N`。`shorten` 是相对基准帧的独赢落飞；`gap_widen` 是位置占比减独赢占比的差距是否比基准帧扩大。封盘后 `frozen=true`。
7. 需要综合指数时拉 `GET /api/v1/consensus?scene=N`。六种排序各自第 1 名 6 分到第 6 名 1 分，再按权重加总，只返回最高的 6 匹。
8. 只要某个指数的前 6 名马号时拉 `GET /api/v1/picks?board=consensus&scene=N`。
9. 需要每匹马的独赢、位置金额及连赢、位置Q 半份估算金额时拉 `GET /api/v1/money-list?scene=N`。
10. 当 `sealed=true` 时冻结该场，再从 `/meeting` 切到下一开放场次。

## 部署说明

合入 `main` 后，用 `/cashflow/hot-update.sh` 热更新阿里云（GitHub Actions secrets 或协调端 SSH key `~/.ssh/j18_cashflow_aliyun`）。若要开启鉴权，在主机 systemd／环境中设置 `CASHFLOW_API_KEY`。
