# J18 资金流拉取 API（`/api/v1`）

cashflow 对外稳定 JSON 接口，供 J18（或其它轮询方）读取临场资金流排名与场次生命周期。与现有 UI 同机提供：阿里云 `47.83.164.64:8888`。

**得分：** 临场合计金额 = **独赢侧 + ΔPLA**，两帧都有已存组合赔率时再加 **Δ连赢 + Δ位置Q**（`pla_weight=1.0`，各彩池按全额计算）。独赢侧 = 独赢池 + 孖宝池，按独赢赔率拆分。孖宝不作为独立彩池计分。缺少组合赔率时仍按独赢侧＋ΔPLA，不补造组合赔率。每匹马另返回 `delta_win` / `delta_pla`；这里的 `delta_win` 是独赢侧增量。有组合流入时另返回 `delta_combo`。落飞指数和位置追赶指数仍按赔率变化排名。  
**封盘：** `lifecycle=SEALED`，`race_state=sealed`，`sealed=true`，`sealed_zh="封盤"`（字段值保持繁体产品文案）。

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
| GET | `/api/v1/history` | 保留约 15 个赛马日 + 每场曲线/检查点有无 |
| GET | `/api/v1/ops` | 运维事件环 + 临场间隔缺口（代理/协调覆盘用） |
| GET | `/api/v1/leaderboard?scene=&window=` | 临场榜：该场最近一段滚动时间窗内的全彩池流入（全场有可用赔率的马）。独赢侧含孖宝；有组合赔率时包含连赢和位置Q。`window` 已忽略，窗长按距开跑时间决定。封盘后停在封盘前最后一段窗口。 |
| GET | `/api/v1/curves?scene=&date_id=` | 降采样累计 WIN/PLA 曲线（历史可带 `date_id`） |
| GET | `/api/v1/checkpoints?scene=&label=&date_id=` | T-30…封盤全场区间全彩池流入与该区间排名；累计金额仅参考；`label` 可筛单帧 |
| GET | `/api/v1/replay?scene=&index=&date_id=` | 曲线回放切片 |
| GET | `/api/v1/replay?scene=&label=&date_id=` | 按检查点节点回放该区间排名（`label=T-5` 或 `SEALED`，界面显示「封盤」） |
| GET | `/api/v1/anomalies?scene=&date_id=` | 突发流入次数榜 + 大额流入 + 最新一段异常（原始快照；按相邻帧全彩池流入金额门槛，独赢侧含孖宝，门槛随更新间距缩放；超过该门槛 4 倍另记大额。不是累计金额，也不是该马自身基数的比例） |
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
- `delta_investment_est` / `score`：这一段窗口首尾相减的合计增量（有组合赔率时为独赢侧＋ΔPLA＋Δ连赢＋Δ位置Q，否则为独赢侧＋ΔPLA），不是累计金额
- `delta_win` / `delta_pla`：同一间隔的分池增量。`delta_win` 是独赢加孖宝后的独赢侧增量
- `delta_combo`：同一间隔的连赢和位置Q 流入；缺少组合赔率时不返回
- `window.kind`：`rolling_<秒数>s`。T-120 前 1200 秒，T-120 至 T-30 600 秒，T-30 至 T-5 120 秒，T-5 起 60 秒。封盘后 `t2` 停在封盘前最后一次变化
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

## 建议的 J18 轮询流程

1. `GET /api/v1/meeting`（或 `/scenes`）→ 选开放／临场场次；跳过 `sealed` / `finished`。
2. 按接近 `suggested_refresh_sec` 的节奏请求 `GET /api/v1/leaderboard?scene=N`。每次新快照后，榜面是截至这一帧的滚动时间窗内的全彩池流入，每次更新都重算。独赢侧含孖宝；有组合赔率时包含连赢和位置Q。榜面含该场有可用赔率的全部马匹。封盘后该接口停在封盘前最后一段窗口，不改成累计。
3. 需要图表或 T-N 区间榜时再拉 `curves` / `checkpoints`。`checkpoints` 仍保留 T-30 到封盘的节点区间，主排序是该节点区间的全彩池流入，不是累计金额；每帧返回全场马匹。按节点回放用 `replay?label=`。
4. 当 `sealed=true` 时冻结该场，再从 `/meeting` 切到下一开放场次。

## 部署说明

合入 `main` 后，用 `/cashflow/hot-update.sh` 热更新阿里云（GitHub Actions secrets 或协调端 SSH key `~/.ssh/j18_cashflow_aliyun`）。若要开启鉴权，在主机 systemd／环境中设置 `CASHFLOW_API_KEY`。
