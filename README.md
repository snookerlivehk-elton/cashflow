# cashflow — 臨場節點資金排名 (MVP)

Estimates late-money inflow per horse from j18 `pool.WIN` / `pool.PLA` + odds (implied-share attribution). The live board ranks the full field by the latest interval whose pools or odds changed (**ΔWIN + ΔPLA**, plus 連贏 and 位置Q when both frames have stored combination odds). Missing combo odds keep ΔWIN＋ΔPLA. If a newer snapshot repeats the same pools and odds, the previous ranking stays. After 封盤 it keeps the last changed interval at or before 封盤 and does not sum later frames. Checkpoint nodes **T-30, T-15, T-10, T-5, T-4, T-3, T-2, T-1, 封盤** remain for replay. Cumulative amount is reference only. 落飛指數 and 位置追趕指數 stay ranked by odds change. Lifecycle-aware polling; CLI + web UI with confidence flags (`odds_lag`, `field_changed`, `at_post`, `sealed` / 封盤).

> Estimates only — not official per-horse investment.

**J18 资金流拉取 API（简体）：** [docs/j18-moneyflow-api.zh-CN.md](docs/j18-moneyflow-api.zh-CN.md) — `/api/v1` 鉴权、接口一览与响应示例。

**临场总览推荐马号 API（简体）：** [docs/live-picks-api.zh-CN.md](docs/live-picks-api.zh-CN.md) — 按场次读取临场总览各策略当前靠前马号。

## Requirements

- Python 3.10+
- No runtime dependencies (stdlib only). Tests need `pytest`.

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Run tests (no live race-day / no live API)

Fixtures under `tests/fixtures/` are copied from recorded j18 samples and synthetics.

```bash
pytest -q
```

## Web UI (local)

Three surfaces under one SPA: **臨場** (primary live board) · **歷史** (~15 race days) · **運維** (missed polls / errors). Scene strip navigates all races (no dropdown). Prefers JSONL store; background poller fills it when enabled.

```bash
# optional: seed snapshots via poller first, or leave empty and use Live 刷新
cashflow serve --port 8080 --store data/snapshots.jsonl --scene 5
# with background lifecycle poller:
cashflow serve --port 8080 --poller --scenes 5,6,7
# equivalent:
PORT=8080 python -m cashflow.web
```

Open `http://127.0.0.1:8080/`.

**臨場 is display-only:** no 視窗／自動刷新／重新載入 controls on the main board.  
Window + refresh show as read-only status; cadence follows server lifecycle (`REFRESH_MODE` / `?refresh=` / `?window=` still work).  
Advanced overrides (window / refresh / reload) live under **運維 → 進階覆寫**.  
**Off-day**: 休市 banner and auto Live **off** when `meeting_active` is false. `running_status=0` alone is not enough to sleep — if j18 already publishes WIN/PLA odds + pool for the current `date_id` (and the last race has not finished), the meeting is treated as active.  
**Checkpoint files:** checkpoint and curve JSON are written to a temporary file and then replaced, so a concurrent stats refresh does not read a half-written file. A failed stats refresh keeps the previous overview on screen.  
**Sealed:** UI shows 「已開賽／已封盤」. Watching a race that seals still auto-jumps to the next open/臨場 race, then stays there if that next race is still open. The previous race’s seal is not reused for the newly opened race. Manually opening a sealed race stays there until 5 minutes after that race’s seal time, then auto-jumps if the page is still on it. Opening a sealed race after those 5 minutes have already passed stays and does not jump on load.  
Consumer meta stays lean (狀態 / Δ合計 / ΔWIN / ΔPLA + 視窗／刷新 status); poller / snapshot / gap noise lives under **運維**.  
Live boards stay on the page. Each has a short Traditional Chinese note for what it shows, the time window, and the ranking rule: **資金表（展示）** shows each horse's estimated holdings as scores, with 熱錢 as the combined score; **區間資金指數** sorts full-pool inflow (ΔWIN plus 位置, with 孖寶 excluded, plus 連贏 and 位置Q when stored) on the latest adjacent interval whose pools or odds changed; **累計名次指數** sums time-bucket rank points from the baseline frame through 封盤; **落飛指數** and **位置追趕指數** score cumulative moves from the baseline frame and freeze at 封盤; **檢查點區間資金／排名** sorts that checkpoint interval; **區間排名曲線** plots interval rank by node and draws the top 6 horses by default; **累計資金參考** and **臨場累積流入曲線** keep cumulative amounts as reference; **突發流入指數** ranks burst count over fixed time buckets from the baseline frame through 封盤 using a bucket-scaled money threshold; **即時流入異常** lists horses whose latest bucket reached that threshold; **綜合指數** weights the six boards and lists the top 6.

| Route | Purpose |
| --- | --- |
| `GET /` | SPA: 臨場 / 歷史 / 運維 |
| `GET /api/stake-calc?scene=&date_id=&pool=QIN\|QPL\|BOTH&banker=&legs=1,2&budget=&at=&include=&follow=1` | J18 - 智識算. Latest 連贏 and 位置Q odds of a race; with `pool`, stakes that even out the payout. During a meeting only that meeting is served; otherwise the same race of the latest day (with `follow=1`, the day the page shows). Read only |
| `GET /api/health` | Health check |
| `GET /api/leaderboard?scene=&window=` | Live rank over a rolling time window (`window` is ignored) |
| `GET /api/curves?scene=&date_id=` | Late-window cum WIN/PLA series (`date_id` for history) |
| `GET /api/checkpoints?scene=&date_id=` | T-30…T-1 + 封盤 interval rank/flow frames + rank curve. 已封盤場次只讀已存檔 |
| `GET /api/candles?scene=&date_id=` | 已存每匹馬資金陰陽燭。歷史頁只讀此檔，打開頁面不重算 |
| `GET /api/results?scene=&date_id=` | Stored official finishing order for history boards (read only) |
| `GET /api/anomalies?scene=&date_id=` | Sudden-inflow count board + live jump board (raw snapshots; reference only) |
| `GET /api/money-list?scene=&date_id=` | 綜合資金列表: per-horse WIN and PLACE money, inflow marks, and 連贏/位置Q half-share money (reference only; freezes at 封盤) |
| `GET /api/fund-board?scene=&date_id=&at=` | Display-only funds table: one horse per row, category scores at 1萬＝0.1分. Includes stored horse name, draw, jockey and trainer when present. Combined score sums available category estimated amounts, then converts at 1萬＝0.1分. 孖寶 is not added yet. `at` reads the stored snapshot cumulative amounts at that time. `timeline` lists steppable frames (snapshots whose odds or pools changed) and the T30, T15, T10, T5, T3, T2, T1 and 封盤 nodes. Does not change official indices |
| `GET /api/flow-trend?scene=&date_id=&at=` | Display-only 資金趨向指數 of one frame. Read only, cached in memory. Sealed races also carry every frame in `/api/fund-frames`. Counts from the scheduled post in both live and replay, with the trend scale set per node. `picks` is the top six at the scheduled T-10, locked once by the background poller under `data/trend_picks/` |
| `GET /api/alerts?scene=&date_id=&at=` | Display-only 異動提醒 of one race from the scheduled T-30, oldest first, cut at `at`. Read only, cached in memory. `pop` is false for alerts over the limit of 4 a minute |
| `GET /api/fund-frames?scene=&date_id=` | Every timeline frame of a sealed race, precomputed in a low-priority background process and stored under `data/fund_frames/` (gzip). The page loads it once and steps locally. Returns `ready: false` until built, and the page keeps using `/api/fund-board`. Files are rebuilt when the code or the race's snapshots change. `FUND_FRAMES=0` turns it off |
| `GET /api/fund-horse?scene=&horse=&date_id=&at=` | One horse's category scores, raw amounts, odds, name, draw, jockey and trainer. `at` lists minute snapshots plus that frame. Read only |
| `GET /api/rank-points?scene=&date_id=` | Adjacent-interval rank-point totals (reference only; freezes at 封盤) |
| `GET /api/pool-index?scene=&date_id=` | Display-only 區間資金 and 累計名次 for 獨贏, 位置, 連贏 and 位置Q separately, computed in one pass. Not part of 綜合指數. Read only. This and the existing index builders share a bounded in-memory cache (`index_cache.py`) |
| `GET /api/index-frames?scene=&date_id=` | 區間資金 for every timeline frame of a sealed race and 累計名次 at its eight nodes (combined and per pool). Also per-horse holdings, 獨贏 odds and inflow since the previous node for the bar charts of every frame. Built with `/api/fund-frames` and kept in the same file under `data/fund_frames/` |
| `GET /api/index-step?scene=&date_id=&at=` | Timeline and latest bar chart data of the 區間資金指數 page. With `at`, one frame of the same content as `/api/index-frames`, used for open races and until the precomputed frames are ready. Read only, cached in memory |
| History reads (`?date_id=`) | For sealed races, `money-list`, `fund-board`, `curves`, `checkpoints`, `rank-points`, `index-boards`, `anomalies`, `consensus` and `pool-index` are served from precomputed `data/fund_frames/views_*` files. They are rebuilt when the snapshots, stored checkpoints, results or horse cards change. Larger JSON responses are gzipped |
| `GET /api/index-boards?scene=&date_id=` | 落飛 and 位置錢追上來 reference boards (first-frame cumulative; freezes at 封盤) |
| `GET /api/replay?scene=&index=&date_id=` | Curve scrub slice |
| `GET /api/replay?scene=&label=&date_id=` | Replay one checkpoint node’s interval rank/flow |
| `GET /api/history` | Retained ~15 race days from the day index; does not scan every snapshot |
| `GET /api/hypothetical-returns?pool=&from=&to=` | Read stored 模擬投注 and total them. Does not load snapshots, re-judge 封盤, or fetch results |
| `GET /api/ops` | Lean ops: event ring + snapshot gaps + retention |
| `GET /api/fetch-monitor?date_id=` | Per-race fetch success, gaps, update intervals and final odds/payout check. Reads `data/fetch_log/{date_id}.jsonl` (one line per fetch; 15 race days, 30 MB a day, 150 MB total) |
| `GET /api/data-delay?scene=` | Whether live data of a race is overdue (3× its interval, at least 30 s) |
| `POST /api/refresh?scene=&window=` | Live poll once → store → rank |

### J18 pull API (`/api/v1`)

Stable JSON for J18 (or any poller). Reuses the same ranking / curve / checkpoint builders as the UI. Ranking amount = **ΔWIN + ΔPLA**, plus 連贏 and 位置Q when combination odds are stored; each horse also exposes `delta_win` / `delta_pla`, and `delta_combo` when combo inflow is used. Leaderboard and checkpoint frames list every horse with usable odds (including zero / negative inflow). 封盤 = `lifecycle=SEALED` / `race_state=sealed` / `sealed=true`.

| Route | Purpose |
| --- | --- |
| `GET /api/v1/health` | Liveness (`auth_required` flag); no key needed |
| `GET /api/v1/meeting` | Meeting + all scenes (lifecycle / 封盤 / minutes_to_post) |
| `GET /api/v1/scenes` | Per-scene lifecycle list |
| `GET /api/v1/history` | Retained ~15 race days + scene inventory |
| `GET /api/v1/ops` | Ops events + dense-window snapshot gaps |
| `GET /api/v1/leaderboard?scene=&window=` | Live rolling-window board (combined + WIN/PLA breakdown; `window` ignored) |
| `GET /api/v1/curves?scene=&date_id=` | Lean late-window cum WIN/PLA series |
| `GET /api/v1/checkpoints?scene=&label=&date_id=` | T-30…T-1 + SEALED interval rank/flow (`label` optional filter) |
| `GET /api/v1/replay?scene=&index=&date_id=` | Curve scrub slice |
| `GET /api/v1/replay?scene=&label=&date_id=` | Replay one checkpoint node (`label=T-5` or `SEALED`) |
| `GET /api/v1/anomalies?scene=&date_id=` | Sudden-inflow count + live jump boards |

**Auth:** set env `CASHFLOW_API_KEY`. When set, v1 routes (except `/api/v1/health`) require `X-API-Key: <key>`, `Authorization: Bearer <key>`, or `?api_key=<key>`. Empty/unset → open. Legacy `/api/*` UI routes stay open so the browser UI keeps working.

```bash
curl -sS -H "X-API-Key: $CASHFLOW_API_KEY" \
  "http://47.83.164.64:8888/api/v1/leaderboard?scene=5"
```

## Railway deploy

**Start command:** `python main.py` (also `python -m cashflow.web`)

**Important:** deploy the branch that contains this app (e.g. `cursor/late-money-inflow-mvp-51d8` or `main` after merge). Bare `main` with only a README will make Railpack fail at “prepare”.

Builders:
- **Dockerfile (preferred):** `railway.toml` / `railway.json` set `builder = "DOCKERFILE"`. In the service → Settings → Build, choose **Dockerfile** if the UI still shows Railpack.
- **Railpack fallback:** root `main.py`, `Procfile`, `requirements.txt` (installs `.`), and deploy `startCommand` so prepare can detect a start command.

Bind address is `0.0.0.0`; port from `$PORT`.

Suggested env vars:

| Variable | Default | Meaning |
| --- | --- | --- |
| `PORT` | `8080` | HTTP listen port (Railway sets this) |
| `STORE_PATH` | `/data/snapshots.jsonl` (in image) / `data/snapshots.jsonl` locally | Snapshot JSONL |
| `SCENE` | first of `SCENES` | Default scene in UI |
| `SCENES` | `1,2,…,11` | Scene list + poller targets |
| `WINDOW_SECONDS` | `0` | Ignored; live ranking picks the rolling window by time to post |
| `ENABLE_POLLER` | `0` | `1` = background lifecycle poller thread |
| `REFRESH_MODE` | `auto` | UI default: `auto` \| `5` \| `8` \| `10` \| `20` \| `30` \| `off` |
| `MIN_INTERVAL` | `3.05` | Per-scene snapshot floor in seconds; timely/rank/odds for the same frame may run together |
| `BASE_URL` | `https://api.j18.hk` | j18 API base |
| `MIN_DELTA_I` | `100` | Min \|ΔI\| to list (trial-friendly) |
| `MIN_DELTA_P` | `100` | Flag small Δ pool |
| `CASHFLOW_API_KEY` | _(empty)_ | When set, gate `/api/v1/*` (not UI `/api/*`) |

Attach a **volume** at `/data` if you set `STORE_PATH=/data/snapshots.jsonl`, otherwise snapshots vanish on restart.

```bash
# local Docker smoke
docker build -t cashflow .
docker run --rm -p 8080:8080 -e PORT=8080 -e ENABLE_POLLER=0 cashflow
```

## 阿里云热更新

On every push to `main`, [`.github/workflows/deploy-aliyun.yml`](.github/workflows/deploy-aliyun.yml) SSHs to the server and runs `/cashflow/hot-update.sh` (`git fetch` + hard reset to `origin/main`, `pip install`, `systemctl restart cashflow`).

Required GitHub repository secrets:

| Secret | Required | Meaning |
| --- | --- | --- |
| `ALIYUN_HOST` | yes | Server hostname or IP |
| `ALIYUN_USER` | yes | SSH user |
| `ALIYUN_SSH_KEY` | yes | Private key (PEM); never commit this |
| `ALIYUN_PORT` | no | SSH port (default `22`) |

Agents or local machines can run the same path over SSH (use your own key; do not put private keys in the repo):

```bash
ssh -i ~/.ssh/<your-aliyun-key> -p "${ALIYUN_PORT:-22}" "${ALIYUN_USER}@${ALIYUN_HOST}" /cashflow/hot-update.sh
```

## CLI

### Live poller → JSONL snapshots

Polls `delay/timely.txt`, helper titles for post times, then `rank_position/list_v1` + `calculate/v1/odds` with **minutes-to-post** cadences. From market open until 120 minutes before post, **every** open scene is polled on the 5-minute interval; from 120 to 30 minutes, every due scene is polled on its own 2-minute interval. From 30 minutes before post the late scene tightens toward a 3.05-second floor. The floor applies to one scene snapshot: timely, rank, and odds for the same frame may run together, and the next snapshot of that scene waits at least 3.05 seconds. Scenes are not all polled every 3.05 seconds. While any scene is on the late cadence, at most one far/mid scene is added per cycle so late polls stay tight. Schedule is cached by `date_id`; changing `date_id` resets `SceneRuntime` (`ever_at_post` / stagnant). Only the scenes that exist for the meeting are polled, using `timely.scene_count`, or the helper schedule and `rank.racing_status` when that is absent. If helper parse fails, the poller uses the `rank` post time or `timely` first/last post times, then `time_bar` / lifecycle; an open scene with no T-30 flag stays on the 2-minute interval.

| Condition | Cadence |
| --- | --- |
| `running_status=0` and no usable odds / last race done / `date_id` cleared | timely + one odds probe every **5–15 min**; UI auto Live off (休市) |
| `running_status=0` but WIN/PLA + pool already published for this `date_id` | treat meeting **active**; same minutes-to-post cadence as below; UI not 休市 |
| minutes_to_post **> 120** | **5 min** (every due scene) |
| **120 ≥ m > 30** | **2 min** (every due scene) |
| **30 ≥ m > 15** | **15 s** |
| **15 ≥ m > 5** | **10 s** |
| **5 ≥ m > 1** | **5 s** |
| **1 ≥ m** until 封盤, including a delayed start | **3.05 s** |
| SEALED / CLOSED | **20–45 s** confirm or skip; no attribution (封盤 = WIN and PLA pools unchanged for 90 s after at_post; the anchor is the last pool change, ignoring trailing adjustments under 0.5% of the final WIN+PLA pool) |

Post time source: helper title e.g. `2026年12月16日 18:40 跑馬地…` per scene.

```bash
cashflow poll --store data/snapshots.jsonl --scenes 5,6,7 --max-polls 20
# or dry-run without writing:
cashflow poll --dry-run --max-polls 3 -v
```

### Leaderboard from store

```bash
# rolling time window (default)
cashflow rank --store data/snapshots.jsonl --scene 5

cashflow rank --store data/snapshots.jsonl --scene 5 --json
```

### Replay a snapshots JSONL

```bash
cashflow replay data/snapshots.jsonl --scene 5
```

### Late-window cumulative curves (lean)

Per scene/horse **cumulative ΔWIN and ΔPLA** over the last ~45 minutes (denser near post), persisted as compact JSON under `data/curves/` — not a full raw warehouse. Charts draw WIN (solid) and PLA (dashed) separately; post-race scrub reads this series.

```bash
cashflow curves --store data/snapshots.jsonl --scene 5
# after seal: keep curve, discard that scene's raw JSONL rows
cashflow prune-raw --store data/snapshots.jsonl --scenes 5
```

UI: enable **重播模式** after seal to scrub the time axis without auto-jumping to the next race.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CURVE_DIR` | `<store_dir>/curves` | Curve JSON directory |
| `CHECKPOINT_DIR` | `<store_dir>/checkpoints` | Checkpoint board JSON directory |
| `LATE_WINDOW_SEC` | `2700` (45m) | Late window length |
| `CURVE_MAX_POINTS` | `160` | Cap after density downsample |
| `CURVE_TOP_N` | `6` | Horses drawn on chart |
| `PRUNE_RAW_WHEN_SEALED` | `0` | `1` = drop raw JSONL for scene when curve seals (prefer off; retention keeps ~15 race days of raw) |
| `RETENTION_RACE_DAYS` | `15` | Keep newest N `date_id` race days of snapshots + curves; archive and prune older |

Within the retention window, **raw odds/pool snapshots** are kept for all scenes so T-30→封盤 curves can be rebuilt (not checkpoints-only). On `date_id` change the poller runs retention; web also runs it at startup. Older raw snapshots are compressed to `data/archive/snapshots/{date_id}.jsonl.gz` before removal; if archiving fails, the raw rows stay. Checkpoints, official results, 模擬投注 records and the compressed snapshots are kept long term. While the poller runs, a background pass every 15 minutes writes checkpoints, results and 模擬投注 for finished race days. Manual:

```bash
cashflow retain --store data/snapshots.jsonl --keep-days 15
```

### Candidate indices and evaluation

Each checkpoint also stores candidate indices under `stat_boards.candidates`: `interval_5m`, `consensus_5m`, `pla_catchup_v2`, `rank_points_late`, `odds_shorten_late` and `pla_catchup_late`. They do not enter the official indices, `/api/v1/picks` or 模擬投注. Compare them without writing data:

```bash
cashflow evaluate --store data/snapshots.jsonl [--date-id 572,573] [--checkpoint T-5,SEALED] [--json]
```

Non-money reference data (jockey, trainer, draw, weight, rating, form) is kept under `data/form/` and is never scored.

### 連贏 and 位置Q combination odds

Each poll also writes the rank endpoint's `qin_list` and `qpl_list` to `data/combos/{date_id}_scene{n}.jsonl`, with the snapshot's `fetched_at` and the QIN and QPL pool totals. Race days past the retention window are gzipped and kept. Money-flow indexes add each horse's 連贏 and 位置Q inflow to ΔWIN+ΔPLA when both frames have a stored combination row. Each combination's money is split evenly between its two horses, so the field total equals the pool. Missing combo odds are not invented; those intervals stay on ΔWIN＋ΔPLA. 落飛指數 and 位置追趕指數 stay ranked by odds change. The live page's 綜合資金列表 shows each horse's share of these combinations and its change over the latest burst bucket.

```bash
cashflow combos --store data/snapshots.jsonl --date-id 575 --scene 1 [--json]
```

### Checkpoint interval ranking boards (T-N + 封盤)

Per scene, compact JSON under `data/checkpoints/` holds ranking frames at **T-30, T-15, T-10, T-5, T-4, T-3, T-2, T-1** (minutes before post) and **封盤** (internal label `SEALED`; pool stopped). Same post-time axis as the continuous late-window curve — **not** limited to the curve’s downsampled points.

Primary sort at each node is **that interval’s** money inflow for every horse with usable odds. Each horse also stores interval ΔWIN, ΔPLA, combined amount, interval rank, and cumulative amount as reference only. The rank curve uses node on x and interval rank on y (rank 1 at the top), with the interval amount kept visible. The live and history rank curves default to the top 6 horses from the ranking shown with that chart; the user can pick which horses to draw. Ranking tables still list the full field.

Each frame: label, interval start, timestamp used, full-field interval ranks, share of interval ΔP, odds, confidence, plus a cumulative reference board.

**Never marked missed.** If the poller did not hit the exact second, the builder picks the nearest sample (or interpolates when neighbors straddle the target). Soft quality tolerances (still emit outside them):

| Label | Tolerance |
| --- | --- |
| T-30, T-15 | ±60 s |
| T-10 | ±45 s |
| T-5 | ±30 s |
| T-4 | ±25 s |
| T-3 | ±20 s |
| T-2, T-1 | ±15 s |
| 封盤 (`SEALED`) | ±30 s |

```bash
cashflow checkpoints --store data/snapshots.jsonl --scene 5
cashflow checkpoints --store data/snapshots.jsonl --scene 5 --label SEALED --json
```

UI: live top board covers a rolling window that ends at the latest changed frame and is recomputed on every update. The window is 20 minutes before T-120, 10 minutes from T-120 to T-30, 1 minute from T-30 to T-5 and 30 seconds from T-5. After 封盤 it freezes on the window ending at 封盤. Checkpoint nodes keep their node-to-node span.

Inflow over any span is the direct difference between its two ends. When the pool grew and a horse's difference is negative, that horse gets 0 and the positive differences are scaled to the pool change. A shrinking pool keeps the raw differences. **檢查點區間資金／排名** tabs stay for T-30…封盤 replay (SEALED shown as **封盤**). Cumulative boards remain as reference.

### 累計名次指數

Reference board only. It does not replace 區間資金指數, and it does not change sudden-inflow thresholds or `PLA_SCORE_WEIGHT`.

From the baseline frame (see below), each fixed, clock-aligned time bucket is ranked by money inflow (ΔWIN+ΔPLA, plus 連贏 and 位置Q when stored): 5 minutes before T-120, 2 minutes from T-120 to T-30, and 30 seconds from T-30 to 封盤. Each bucket uses its last frame, and only finished buckets count; 封盤 adds the final partial bucket. Rank 1 gets 8 points, rank 2 gets 7, … rank 8 gets 1, rank 9 and after get 0. Equal amounts rank the smaller horse number first. Unchanged buckets are skipped.

### 落飛指數 / 位置追趕指數

Reference boards only. Both accumulate from the baseline frame to now, then freeze at the 封盤 anchor. The baseline is the first frame where WIN and PLA pools are both ≥ $200,000 and no odds are 999. Before that the boards are empty (「彩池未達 $20 萬，暫不計分」). If the threshold is still unmet at T-30, the T-30 frame is used and `baseline_fallback` is set.

- **落飛指數:** `ratio = now WIN / baseline WIN`. Keep horses whose WIN odds on both frames are `> 1` and `< 999`. Board score = `1 - ratio`. Only a lower WIN than the baseline earns a positive score. Equal scores 0 and is not ranked; higher keeps a negative score.
- **位置追趕指數:** each frame normalizes `1/odds` into WIN share and PLA share. Gap = PLA share − WIN share. Score only when the gap from the baseline to now has widened. Unchanged or narrowed scores 0.

Stats count positive-score top 6 entries on the same fixed time buckets. Checkpoints also store T-30-based `odds_shorten_late` and `pla_catchup_late` under `stat_boards.candidates`.

### 突發流入指數 / 即時流入異常

Reference boards only. Computed on the same fixed time buckets from the baseline frame through 封盤. Ranking is **event count**.

- **突發流入指數:** thresholds use their own fixed gap table (2 s from T-3 on), independent of the polling schedule. An event is one bucket whose money inflow reaches the absolute threshold for that poll gap (5 min 100,000; 2 min 100,000; 15 s 20,000; 10 s 25,000; 5 s 30,000; 2 s 45,000), scaled by bucket seconds ÷ nominal seconds. Inflow includes 連贏 and 位置Q when combination odds are stored. The 30-second buckets use 40,000 from T-15 to T-5 and 60,000 from T-5 to T-3. Over 4× that threshold is 大額流入. Thresholds are unchanged pending real next-race-day combo data.
- **即時流入異常:** horses whose latest bucket reaches that money threshold, ordered by that bucket's combined amount from largest to smallest. Equal amounts keep horse-number order. The live overview, the live anomaly tab, and `/api/v1/live-picks?board=anomaly` use this order.

Raw snapshots stay through 封盤 (`PRUNE_RAW_WHEN_SEALED` remains off by default).

### 模擬投注回報

Independent history list. It is not drawn on the live ranking tables. Each row is one ranking board: 最新區間排名、累計分數參考、落飛、位置錢追上來、突發流入次數. Picks use the ranking frozen at 封盤. Boards that only rank positive scores take only positive-score horses. WIN / PLACE bet the top two at $10 each. QUINELLA / QUINELLA PLACE bet every pair of the top three at $10 each. Short fields use the actual ticket count. Dividends are official HKJC WIN, PLACE, QUINELLA, and QUINELLA PLACE amounts for a $10 unit. A miss pays 0 and still counts its stake. Every settled race with tickets is included, hit or miss. A race with no dividend for that pool is skipped. Net = payout − cost and may be negative. Return rate = net / cost over all settled race costs. Snapshots have no finish or dividends; retained race days are filled from the public HKJC Results All page and stored under `data/results/`. After each race is settled, every board and every pool is written under `data/returns/`. The history list reads those stored records and can filter a race-date range. The main figures are the period cumulative return and cumulative return rate: total net divided by total cost, with miss stakes still deducted. Refreshing the page does not drop a race that already settled. Races that cannot be fetched stay 未結算.

Each row also shows a hit rate, its sample count and the shortest-WIN-odds baseline over the same races. WIN counts races where one of the top two won; PLACE counts placed horses among the top two; QUINELLA and QUINELLA PLACE count races with a winning pair among the top three. Bets that include a withdrawn horse are refunded. Withdrawn horses and official final WIN odds come from the per-race HKJC results page, fetched by the background finalizer or `cashflow results`. Races whose 封盤 WIN odds differ from the official odds are marked 資料不完整 and can be excluded with `exclude_incomplete=1`.

The index cards above the funds table show the six 入圍率 metrics of the stats page at T-5, summed over every settled race of any scoring version. `/api/index-rates` only reads stored results and checkpoint returns and is cached until those files change. 累計資金參考 has no stored board and shows no rates.

```bash
cashflow results --store data/snapshots.jsonl
```

### Scoring version and rebuild

Checkpoints and 模擬投注 records carry `scoring_version` (currently 6; 孖寶 is independent and excluded from official scoring; unversioned records count as 1). Online reads keep older records and mark them 舊版計分. Checkpoints flag `stale_sample` when the scoring snapshot is more than 60 seconds before the node.

```bash
cashflow rebuild --date-id 572          # dry run: show differences
cashflow rebuild --date-id 572 --apply  # back up checkpoints/ and returns/, then rewrite
```

## Package layout

```
src/cashflow/
  client.py            # j18 HTTP (urllib)
  poller.py            # lifecycle-aware cadence + retention on date_id change
  store.py             # JSONL snapshot store
  retention.py         # ~15 race-day prune (snapshots + curves), gzip archive
  finalize.py          # background checkpoints, results and 模擬投注
  curves.py            # late-window cumulative ΔWIN/ΔPLA + downsample
  curve_store.py       # bounded curve JSON + optional raw prune
  checkpoints.py       # T-N + 封盤 ranking frames (nearest/interpolate)
  checkpoint_store.py  # compact checkpoint JSON
  parse.py             # odds / timely / rank parsers
  lifecycle.py         # OPEN→…→SEALED→CLOSED
  seal.py              # 90-second 封盤 rule
  sampling.py          # baseline frame + fixed time buckets
  rebuild.py           # recompute one race day
  attribution.py       # WIN/PLA implied share → ΔI
  ranking.py           # PLA_SCORE_WEIGHT=1.0 (backup 0.5 comment only)
  anomalies.py         # sudden-inflow count + live jump boards from raw snaps
  hkjc_results.py      # public HKJC Results All fetch + parse
  result_store.py      # stored meeting finish + official dividends
  return_store.py      # stored per-race hypothetical returns
  hypothetical_returns.py  # 封盤-frozen $10 hypothetical returns
  rank_points.py       # time-bucket rank points (reference board)
  index_boards.py      # baseline 落飛指數 / 位置追趕指數 (reference boards)
  combo_inflow.py      # per-horse 連贏/位置Q money for scoring
  fund_board.py        # display-only funds table scores
  leaderboard.py       # money-inflow ranking + text/JSON
  api.py               # /api/v1 envelope + API-key auth helpers
  web.py               # single-page UI + $PORT server + /api/v1
  cli.py
Dockerfile             # Railway-friendly image
railway.toml
```

## Notes

- Attributes **WIN and PLA** (`pool.WIN` / `pool.PLA` + odds); do not use `raceTotal*` as WIN delta.
- Late rank = ΔWIN + ΔPLA + Δ連贏 + Δ位置Q when combo odds are stored; every pool at full weight. `PLA_SCORE_WEIGHT` stays 1.0.
- Unit tests never call the live API.
- Informal j18 endpoints; throttle ≥3.05s per scene; single process.
