# 采集器（squeeze.collectors）

币安与 OKX 的 `ExchangeCollector` 实现（协议定义在 `squeeze.domain`），外加共用的 HTTP 客户端。
全部是**公开只读行情**，不带任何密钥。

```python
from squeeze.collectors import CollectorSettings, build_binance_collector, build_okx_collector

collector = build_binance_collector(CollectorSettings(), clock=clock)
try:
    universe = await collector.fetch_universe()
    deep = await collector.fetch_deep([row.inst_id for row in shortlisted])
    errors = collector.pop_errors()  # 协议之外：本轮错误摘要，可直接并入 run.errors
finally:
    await collector.aclose()  # 协议之外：关闭连接池
```

冒烟（真实联网，不进 CI）：`uv run python -m squeeze.collectors.smoke`。

## 文件

| 文件 | 职责 |
|---|---|
| `config.py` | `CollectorSettings`：环境变量（前缀 `SQUEEZE_`），限流 / 重试 / 窗口参数都在这里 |
| `http.py` | `HttpClient`：令牌桶限流、每主机并发上限、指数退避、Retry-After、健康统计 |
| `ratelimit.py` / `health.py` | 令牌桶；`HealthTracker` → `SourceHealth` |
| `deep.py` | 深扫编排：受控并发、单标的 / 单子项失败隔离、`ErrorLog` |
| `binance.py` + `binance_parse.py` | 币安采集器与纯解析函数 |
| `okx.py` + `okx_parse.py` | OKX 采集器与纯解析函数 |
| `smoke.py` | 冒烟脚本 |

## 行为约定

- **重试**：网络错误、超时、5xx、非法 JSON、OKX 业务码 `50011` 会重试（指数退避 + 抖动）。
  429 / 418 优先按 `Retry-After` 等待；超过 `SQUEEZE_HTTP_RETRY_AFTER_MAX_S` 直接抛 `RateLimitedError`，不原地死等。
  其余 4xx 不重试，抛 `HttpStatusError`。
- **限流熔断**：收到 429 / 418 后该主机进入封禁期（按 `Retry-After`，没有就按退避时间）。封禁期内对同一主机的
  其它请求短则等待、超过 `SQUEEZE_HTTP_RETRY_AFTER_MAX_S` 则直接失败不出网，避免被封后继续打接口把封禁越打越长。
- **限流**：币安 `/fapi` 按官方权重计（默认预算 20 权重 / 秒，上限 2400 / 分钟的一半），
  `/futures/data` 按请求数计（默认 2.5 次 / 秒，官方 1000 次 / 5 分钟）；
  OKX `public` / `market` 默认 8 次 / 秒，`rubik` 默认 4 次 / 秒。
- **扫描耗时估算**：一轮最少要多久由限流决定，与网络快慢无关。`scan_loads(symbols)` 按各请求的权重给出每个
  限流分组的开销（默认设置、深扫 150 个合约：币安 236 秒、OKX 148 秒，都卡在统计类端点上）；启动时
  `squeeze.budget` 据此核对 `SQUEEZE_INTERVAL_S × SQUEEZE_SCAN_BUDGET_RATIO`，注定超时就拒绝启动。
  增减请求时要同步改它，`tests/collectors/test_scan_loads.py` 会拿真实开销核对。
- **健康**：从未成功过 → 不可用；成功过之后连续失败（重试耗尽才算一次）达到
  `SQUEEZE_HTTP_HEALTH_FAIL_THRESHOLD`（默认 3）才判不可用。失败按限流分组分别计数，某一组（如 `futures_data`）
  连续失败不会被另一组的成功冲掉；`error` 里带分组名。400 / 404（`SQUEEZE_HTTP_SYMBOL_ERROR_STATUSES`，
  单标的参数错误）不计入；401 / 403 / 451 等「被拒」计入且不重试。
  上次成功距今超过 `SQUEEZE_HTTP_HEALTH_STALE_CYCLES`（默认 1.5）个扫描周期也判不可用（`error` 说明多久没成功）。
  另外，扫描层发现某所全市场拉取失败、超时或返回空表时，无论上面的计数如何都把该所本轮健康置为不可用。
- **失败隔离**：`fetch_universe` 的核心端点（合约列表、ticker）失败才抛；费率 / 标记价 / 指数价失败只是字段为 None。
  `fetch_deep` 里每个标的的每个子项各自隔离：失败的字段为 None / 空元组，全部失败才省略整行。
  所有被吞掉的失败都会记 warning 日志并进入 `pop_errors()`（格式 `交易所:标的或范围:子项:原因`）。
- **已收盘**：币安按 `closeTime < now`，OKX 按 `confirm == "1"`；深扫多取一根再剔除未收盘的。
- **日志**：`universe_fetched` / `spot_bases_fetched` / `deep_fetched`（info），`http_retry` /
  `optional_fetch_failed` / `deep_part_failed` / `deep_symbol_failed`（warning），`http_failed`（error）。
  httpx 自身的 INFO 日志会打印完整请求行，生产环境建议把 `httpx` 日志器调到 WARNING。

## 口径（domain 字段 ← 交易所字段）

| 字段 | 币安 | OKX |
|---|---|---|
| universe 范围 | `status=TRADING` 且 `quoteAsset=USDT` 且 `contractType=PERPETUAL` 且 `underlyingType=COIN` | `state=live` 且 `settleCcy=USDT` 且 `ctType=linear` 且 `instCategory=1`（加密） |
| `sym` | `baseAsset` 去掉倍数前缀（`1000PEPE`→`PEPE`、`1000000MOG`→`MOG`、`1MBABYDOGE`→`BABYDOGE`），再按 `squeeze.renames` 的小表把改过名的换成现名（`RAYSOL`→`RAY`、`LUNA2`→`LUNA`、`DODOX`→`DODO`） | `instFamily` 的第一段，同样去前缀、换现名 |
| `price` | ticker `lastPrice` | ticker `last` |
| `chg_24h_pct` | ticker `priceChangePercent`（滚动 24h） | `(last ÷ open24h − 1) × 100` |
| `vol_24h_usd` | ticker `quoteVolume` | `volCcy24h`（base 币数量）× `last`；缺失时 `vol24h`（张）× `ctVal` × `ctMult` × `last` |
| `funding_pct` | premiumIndex `lastFundingRate` × 100 | funding-rate `fundingRate` × 100（下一次结算的预测费率） |
| `mark_price` / `index_price` | premiumIndex `markPrice` / `indexPrice` | mark-price `markPx` / index-tickers `idxPx`（按 `instFamily` 对应） |
| `oi_usd` | openInterest（base 币数量）× 标记价格 | open-interest `oiUsd`（交易所直接给美元值） |
| `oi_hist` | openInterestHist `sumOpenInterestValue`，`period=1h`；是美元价值，ΔOI 因此含价格涨跌 | open-interest-history 第 4 列 `oiUsd`，`period=1H`；同左 |
| `fr_int_h` | fundingInfo `fundingIntervalHours`；未列出按 `SQUEEZE_BINANCE_DEFAULT_FUNDING_INTERVAL_H`（8） | `nextFundingTime − fundingTime`（官方文档指定的算法），非整数小时为 None |
| `top_ls` | topLongShortPositionRatio `longShortRatio`（保证金余额前 20% 用户的**持仓量**多空比） | long-short-position-ratio-contract-top-trader（持仓价值前 5% 用户的**持仓量**多空比） |
| `glb_ls` | globalLongShortAccountRatio `longShortRatio` | long-short-account-ratio-contract |
| `taker_bs` | takerlongshortRatio `buySellRatio`（最新一个 1h 桶） | taker-volume-contract `buyVol ÷ sellVol`（最近一个**已走完**的 1h 桶，`unit=2` 美元） |
| `klines_1d` | klines `interval=1d`（UTC 0 点开盘） | candles `bar=1Dutc`（UTC 0 点开盘） |
| `klines_4h` | klines `interval=4h` | candles `bar=4H` |
| `Kline.vol_usd` | 第 8 列 quote asset volume | 第 8 列 `volCcyQuote` |
| 15m K 线 | klines `interval=15m` + `startTime` / `endTime`，向后翻页 | history-candles `bar=15m` + `after`，向前翻页 |
| 现货 base | 现货 exchangeInfo：`status=TRADING` 且 `quoteAsset=USDT` | instruments `instType=SPOT`：`state=live` 且 `quoteCcy=USDT` |

OKX 的合约面值：线性合约一张 = `ctVal × ctMult` 个 base 币。OI 与成交额接口都已直接给出币数 / 美元值，
所以面值只在 ticker 缺 `volCcy24h` 时兜底用。录制数据里核对过：`oiUsd ≈ oi × ctVal × ctMult × markPx`。

## 端点核实表（2026-12-19 对照官方文档）

依据：币安 `developers.binance.com`（合约 general-info、catalog 的 market-data 页）、官方
`binance/binance-connector-python` 与 `binance/binance-spot-api-docs` 仓库；OKX `www.okx.com/docs-v5/en/`。

### 币安 USDⓈ-M 合约（`https://fapi.binance.com`）

IP 权重上限 2400 / 分钟（exchangeInfo 的 `rateLimits`）；429 = 超限，418 = 屡次超限后封 IP（2 分钟到 3 天）。

| 端点 | 参数 | 权重 / 限流 | 保留期 / 备注 |
|---|---|---|---|
| `GET /fapi/v1/exchangeInfo` | 无 | 1 | — |
| `GET /fapi/v1/ticker/24hr` | 不带 `symbol` 返回全部 | 带 symbol 1，不带 40 | 滚动 24 小时 |
| `GET /fapi/v1/premiumIndex` | 不带 `symbol` 返回全部 | 带 symbol 1，不带 10 | 标记价、指数价、`lastFundingRate` |
| `GET /fapi/v1/fundingInfo` | 无 | 0；与 `fundingRate` 共享 500 次 / 5 分钟 / IP | 只列出调整过费率上下限或结算间隔的合约 |
| `GET /fapi/v1/openInterest` | `symbol` | 1 | 当前持仓量 |
| `GET /futures/data/openInterestHist` | `symbol`、`period`、`limit`（默认 30，最大 500）、`startTime`、`endTime` | 0；1000 次 / 5 分钟 / IP | 只有最近 1 个月；无成交的周期没有记录 |
| `GET /futures/data/topLongShortPositionRatio` | 同上 | 0；1000 次 / 5 分钟 / IP | 最近 30 天 |
| `GET /futures/data/globalLongShortAccountRatio` | 同上 | 0；1000 次 / 5 分钟 / IP | 最近 30 天 |
| `GET /futures/data/takerlongshortRatio` | 同上 | 0；1000 次 / 5 分钟 / IP | 最近 30 天 |
| `GET /fapi/v1/klines` | `symbol`、`interval`、`startTime`、`endTime`、`limit`（默认 500，最大 1500） | 按 limit：<100 → 1；<500 → 2；≤1000 → 5；>1000 → 10 | 不带时间范围返回最新的；最后一根可能未收盘 |

### 币安现货（`https://api.binance.com`）

| 端点 | 参数 | 权重 | 备注 |
|---|---|---|---|
| `GET /api/v3/exchangeInfo` | `permissions=SPOT`、`symbolStatus=TRADING`、`showPermissionSets=false` | 20（上限 6000 / 分钟） | 响应约 2.6 MB |

### OKX V5（`https://www.okx.com`）

HTTP 200 但 `code != "0"` 是业务错误（如 `51001` 合约不存在）；`50011` 是限流。

| 端点 | 参数 | 限流 | 保留期 / 备注 |
|---|---|---|---|
| `GET /api/v5/public/instruments` | `instType=SWAP` / `SPOT` | 20 次 / 2 秒（IP + instType） | `ctVal`、`ctMult`、`ctType`、`settleCcy`、`state`、`instCategory` |
| `GET /api/v5/market/tickers` | `instType=SWAP` | 20 次 / 2 秒（IP） | `volCcy24h` 对合约是 base 币数量，`vol24h` 是张数 |
| `GET /api/v5/public/funding-rate` | `instId=ANY` 返回全部永续 | 10 次 / 2 秒（IP + instId） | 文档明确：结算间隔看 `fundingTime` 与 `nextFundingTime` 之差 |
| `GET /api/v5/public/open-interest` | `instType=SWAP` | 20 次 / 2 秒（IP + instId） | `oi`（张）、`oiCcy`（币）、`oiUsd`（美元） |
| `GET /api/v5/public/mark-price` | `instType=SWAP` | 10 次 / 2 秒（IP + instId） | — |
| `GET /api/v5/market/index-tickers` | `quoteCcy=USDT` | 20 次 / 2 秒（IP） | `instId` 形如 `BTC-USDT` |
| `GET /api/v5/rubik/stat/contracts/open-interest-history` | `instId`、`period`、`limit`（最大 100）、`begin`、`end` | 10 次 / 2 秒（IP + instId） | 最近 1440 条；`[ts, oi, oiCcy, oiUsd]`，降序 |
| `GET /api/v5/rubik/stat/contracts/long-short-position-ratio-contract-top-trader` | 同上 | 5 次 / 2 秒（IP + instId） | 最近 1440 条；`[ts, ratio]` |
| `GET /api/v5/rubik/stat/contracts/long-short-account-ratio-contract` | 同上 | 5 次 / 2 秒（IP + instId） | 最近 1440 条；`[ts, ratio]` |
| `GET /api/v5/rubik/stat/taker-volume-contract` | 同上，另有 `unit`（0 币 / 1 张 / 2 美元） | 5 次 / 2 秒（IP + instId） | 最近 1440 条；`[ts, sellVol, buyVol]` |
| `GET /api/v5/market/candles` | `instId`、`bar`、`after`、`before`、`limit`（最大 300） | 40 次 / 2 秒（IP） | 最近 1440 根；`[ts,o,h,l,c,vol,volCcy,volCcyQuote,confirm]`，降序 |
| `GET /api/v5/market/history-candles` | 同上 | 20 次 / 2 秒（IP） | 近几年；实测包含最近已收盘的 K 线 |

## 未核实项

- 币安 `fundingInfo` 未列出的合约默认 8 小时结算：官方文档只说「该端点返回调整过的合约」，**没有写默认间隔**。
  8 小时来自币安产品层面的一般规则，已做成配置。录制当天全部 517 个在交易的 USDT 永续都在该端点里，默认值实际未被用到。
- 币安 `openInterest` 的单位：文档没写。按实测（`sumOpenInterestValue ÷ sumOpenInterest ≈ 价格`，且两者数值接近）判断为 base 币数量。
- 币安 `premiumIndex.lastFundingRate`：文档只写「最新资金费率」，没有说明是「上一期已结算」还是「本期实时预测」。
  我们把它当作 `funding_pct`（当前 / 预测费率）使用。
- 指数价由交易所给出，成分没有逐个核对。币安个别合约的指数只取自己的合约价（2026-12-25 用 `/fapi/v1/constituents` 查到
  `INITUSDT` 的成分只有币安合约自己，权重 1），这时基差恒接近 0，不能说明合约没有和现货脱节。没有为此置空或改分：
  要识别得对每个候选多查一次成分（各 2 权重）。
- 币安 `/futures/data/*` 的「1000 次 / 5 分钟」是各端点分别计还是合并计，文档没写；默认预算按**合并计**估（2.5 次 / 秒）。
- 币安 `takerlongshortRatio` 最新一行是否可能是进行中的周期：录制样本里返回的是上一个已走完的小时桶，文档没有说明。
- OKX `vol_24h_usd = volCcy24h × last` 是近似（真实成交额是逐笔累加）；OKX ticker 不提供 24h 报价币成交额。
- OKX 限流默认值是保守估计：官方限流按「IP + instId」逐端点计，我们用全局令牌桶，实际余量很大但未压测过上限。
- OKX `history-candles` 文档写 `limit` 最大 300（旧版本是 100）；实测 300 可用，默认每页仍取 100。
- 币安现货 `exchangeInfo` 同时带 `permissions=SPOT` 与 `symbolStatus=TRADING`：文档只说 `symbolStatus` 不能与
  `symbol` / `symbols` 合用，实测两者合用返回 200。
- `sym` 去倍数前缀（`1000` / `1000000` / `1M`）是我们自定的口径，前缀表可配；没有逐个核对两所的币种映射。
  合并两所时会按倍数换算后比价，价差超过规则阈值的不配对（`squeeze.merge`），所以同名不同币、面值认错都会被拦下；
  合约改了名、与现货或另一所代号不同的，靠 `squeeze.renames` 里的小表人工维护（2026-12-25 对照两所的合约与现货清单，
  列了 3 个）；表里没有的仍不会被识别，会被当成「本所无现货」多得分，也配不了对。
  还有几个不是改名、而是两所各叫各的（币安 / OKX：`PHAROS` / `PROS`、`AIGENSYN` / `AI`、`DATAIP` / `DATA`），现在配不了对，
  现货判断不受影响。不能直接加进这张表：`AI` 在币安是另一个币，换了名反而会认错。
  实测 262 个共同代号里 12 个带倍数前缀的都认对了，换算后只有 INIT
  超过 5%：两所是同一个币、面值也相同，是两家交易所充提暂停期间价格脱节。
