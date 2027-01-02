# 临场总览推荐马号 API

这份说明给主战或其他展示端使用。接口返回的是 **临场页「总览」某一行当前列出的马号**，顺序与页面从左到右一致。

服务地址：`http://47.83.164.64:8888`

## 1. 请求

```text
GET /api/v1/live-picks?board=策略名&scene=场次
```

必须同时写 `board` 和 `scene`。

- `board`：要哪一种策略
- `scene`：要哪一场。第 2 场写 `scene=2`，第 3 场写 `scene=3`

示例：

```text
http://47.83.164.64:8888/api/v1/live-picks?board=consensus&scene=2
http://47.83.164.64:8888/api/v1/live-picks?board=consensus&scene=3
```

上面两条不是同一场，返回的马号按各自场次计算。

如果请求里不写 `scene`，接口会落到服务器默认场次。主战请始终带上场次，避免读到别的场。

当前服务器如果没有设置 `CASHFLOW_API_KEY`，可以直接请求。如果以后开启了密钥，需要带上：

- Header：`X-API-Key: <密钥>`
- 或 Header：`Authorization: Bearer <密钥>`
- 或 Query：`api_key=<密钥>`

## 2. 策略对照

| 临场总览这一行 | `board` | 返回哪些马 |
| --- | --- | --- |
| 綜合指數 | `consensus` | 该行当前靠前马号，最多 6 匹 |
| 區間資金指數 | `interval` | 该行当前靠前马号，最多 6 匹 |
| 累計名次指數 | `rank` | 该行当前靠前马号，最多 6 匹 |
| 落飛指數 | `shorten` | 只返回正分马，最多 6 匹 |
| 位置追趕指數 | `gap` | 只返回正分马，最多 6 匹 |
| 累計資金參考 | `cum` | 该行当前靠前马号，最多 6 匹 |
| 突發流入指數 | `burst` | 该行当前靠前马号，最多 6 匹 |
| 即時流入異常 | `anomaly` | 该行当前列出的马号，最多 6 匹。顺序按该格合计金额由大至小，金额相同再按马号 |

临场页「資金表」底部展开「複製本場推薦馬號 API 地址」，点策略名称即可复制这一场、这一种策略的完整地址。临场页原有的「总览」已由资金表取代，接口内容和顺序不变。

## 3. 返回

成功时 HTTP 状态码是 `200`，内容是 JSON。

```json
{
  "api_version": "v1",
  "board": "consensus",
  "scene": 2,
  "date_id": 576,
  "sealed": false,
  "horses": [3, 8, 1, 6, 9, 10]
}
```

| 字段 | 含义 |
| --- | --- |
| `api_version` | 固定为 `v1` |
| `board` | 本次请求的策略名 |
| `scene` | 本次返回的场次 |
| `date_id` | 赛马日编号 |
| `sealed` | `true` 表示该场已封盘或已完赛 |
| `horses` | 马号数组。从左到右，就是临场总览该行当前的顺序 |

主战显示马号时，读取 `horses` 即可。

该行暂时没有靠前马号时，`horses` 是空数组 `[]`，不是错误。

马号会随临场刷新变化。主战需要持续显示最新推荐时，按场次重复请求同一个地址。

## 4. 错误

| 情况 | HTTP | 返回 |
| --- | --- | --- |
| `board` 不是上表中的名字 | 400 | `{"error":"invalid board","api_version":"v1"}` |
| `scene` 不是整数 | 400 | `{"error":"invalid scene","api_version":"v1"}` |
| 已开启密钥但未带或带错 | 401 | 需要 API key |

## 5. 和统计页接口的区别

统计页复制按钮用的是另一条地址：

```text
GET /api/v1/picks?board=consensus&scene=2
```

`/api/v1/picks` 对应统计页总览。`/api/v1/live-picks` 对应临场页总览。两边的策略名单可以不同。主战要跟临场总览一致时，使用 `/api/v1/live-picks`。

统计页的 `board` 名字也不同，例如区间资金指数在统计接口里叫 `latest_interval`，在临场接口里叫 `interval`。

## 6. 调用示例

```bash
curl -sS "http://47.83.164.64:8888/api/v1/live-picks?board=consensus&scene=2"
```

已开启密钥时：

```bash
curl -sS -H "X-API-Key: $KEY" \
  "http://47.83.164.64:8888/api/v1/live-picks?board=interval&scene=3"
```
