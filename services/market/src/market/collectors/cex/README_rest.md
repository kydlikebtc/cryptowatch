# 四所 REST 采集器（`market.collectors.cex.*_rest`）

币安（现货 + U 本位、币本位）、Bybit、OKX、Coinbase 的公开只读行情，实现 `market.ports` 里的能力协议。
不带任何密钥。

```python
from market.collectors.cex.factory_rest import build_cex_rest_collectors

collectors = build_cex_rest_collectors(settings)  # 币安、币安币本位、Bybit、OKX、Coinbase
bars = await collectors[0].fetch_klines_1m("perp", "BTC", start_ms, end_ms)
```

冒烟（真实联网，不进 CI）：`uv run python -m market.collectors.cex.smoke_rest`（需要代理时设 `MARKET_HTTP_PROXY`）。

| 文件 | 职责 |
|---|---|
| `options_rest.py` | `CexRestOptions`：主机、报价币、分页大小、币安权重折算（都有默认值） |
| `common_rest.py` | 数值解析、按窗口翻页的 1m K 线、订单簿截取、`RestBase` |
| `oi_history_rest.py` | OI 历史：窗口对齐网格、按页切窗、去重（各所共用） |
| `<venue>_rest.py` + `<venue>_parse_rest.py` | 采集器与纯解析函数 |
| `factory_rest.py` | 组装：代理、超时、限流（`Settings.limit_for(venue)`）、重试、健康 |
| `smoke_rest.py` | 冒烟脚本 |

## 能力与口径

| 场所（`venue`） | 1m K 线 | 高周期 K 线 | OI | 费率 | 价格 | 订单簿 |
|---|---|---|---|---|---|---|
| `binance` | 现货 + 永续（含主动买入量） | 现货 + 永续 | Y | Y | 标记 / 指数 / 最新 / 现货 | 现货 |
| `binance_coinm` | 永续（含主动买入量） | - | Y | - | - | - |
| `bybit` | 永续 | - | Y | Y | 标记 / 指数 / 最新 / 现货 | - |
| `okx` | 永续 | - | Y | Y | 标记 / 指数 / 最新 / 现货 | - |
| `coinbase` | 现货（BTC-USD） | - | - | - | 现货 | 现货 |

- **合约名**：币安 / Bybit `BTCUSDT`，币安币本位 `BTCUSD_PERP`，OKX `BTC-USDT-SWAP`（指数与现货 `BTC-USDT`），Coinbase `BTC-USD`。
- **只返回已收盘 K 线**：窗口右端先收紧到 `floor(now / 1 分钟)`，未收盘的那一分钟根本不请求；交易所多给的也会被滤掉。
  OKX 另外要求 `confirm == "1"`。区间内交易所没有的分钟（停机、Coinbase 无成交）直接缺失。
- **分页**：把 `[start, end)` 切成每段恰好一页的小窗口顺序请求，与各所返回的排序无关。
  35 天 = 50,400 根：币安 51 页（1000 / 页）、Bybit 51 页、OKX 504 页（100 / 页）、Coinbase 168 页（300 / 页）。
- **主动买卖量**：K 线里只有币安有。现货与 U 本位取第 10 列 taker buy base，卖 = 成交量 − 买；币本位的成交量列是**张数**，
  取第 8、11 列的币数量，不自己折算。其余三所 K 线里为 None，另有两个来源：
  - OKX `fetch_taker_hours`（小时值，`TakerHour`）：接口的列序是 `[周期起点, 主动卖, 主动买]`。进行中的那一小时主动买恒为 0，
    刚结束时还会变，结束不到 3 分钟的不要。它只用来给逐分钟不全的小时定买卖方向，两者不相加；用了几个小时记在
    `oi_flow_uses_official_hours` 日志里。
  - Coinbase `fetch_trades_before`（逐笔成交，`TradePrint`）：接口的 `side` 是**挂单方**，所以 `sell` 是主动买。编号连续，
    可以一直翻到第 1 笔；回补见 `market.runtime.trade_fill`。
- **OI**（`OiSnap` 一律**单边**：一张合约只算一次，不是多空两侧之和）：
  - 币安 U 本位：`openInterest`（BTC）× `premiumIndex.markPrice`。
  - 币安币本位：`openInterest`（张）× `exchangeInfo.contractSize`（美元 / 张，BTCUSD 为 100）= 美元；÷ 标记价 = BTC。面值每个合约只查一次。
  - Bybit：ticker 的 `singleOpenInterest`（BTC）与 `singleOpenInterestValue`（美元）。同一条响应里的 `openInterest` /
    `openInterestValue` 是多空两侧之和，不直接用；单边字段缺失时才取它们 ÷ 2，并记 `oi_single_side_missing`（warning）日志。
  - OKX：`oiCcy`（BTC）与 `oiUsd`；缺 `oiCcy` 时用 `oi`（张）× `ctVal × ctMult`（面值，0.01 BTC / 张），缺 `oiUsd` 时 × 标记价。
- **OI 历史**（`fetch_oi_history`，5 分钟 / 1 小时两档；币安、币安币本位、Bybit、OKX 实现，口径与上面的实时 OI 相同；
  `ts_ms` 一律是**快照时刻**，落在整 5 分钟 / 整点上）：
  - 币安 U 本位：`sumOpenInterest`（BTC）与 `sumOpenInterestValue`（美元），`timestamp` 就是快照时刻。只留 30 天，起点更早整个请求
    HTTP 400（-1130），所以把起点收紧到 30 天减 15 分钟。
  - 币安币本位：`sumOpenInterest`（张）× 面值 = 美元，`sumOpenInterestValue` 是折好的 BTC。**它的张数比实时 `openInterest` 高 2.6%–4.7%
    且比例在漂**（见「未核实项」），运行时的 1% 比对会整批拒收。
  - Bybit：`singleOpenInterest`（BTC）；缺它时用 `openInterest ÷ 2` 并记 `oi_history_single_side_missing`。接口不给美元值，
    乘同一时刻的标记价（`mark-price-kline` 该时刻开盘那根的开盘价）；没有标记价的时刻丢掉。
  - OKX：行是 `[周期起点, 张, 币, 美元]`，**值是周期结束时的**，所以快照时刻 = 起点 + 周期。进行中的行会变，刚结束的约两分钟后才更新到位，
    结束不到 3 分钟的不要。只能取最近 1,440 条（5 分钟档 5 天、1 小时档 60 天）。
- **费率**（`rate_pct` 为单期百分数）：
  - 币安：`premiumIndex.lastFundingRate`；间隔取 `fundingInfo.fundingIntervalHours`，未列出或端点失败时用默认 8 小时并记 `funding_interval_defaulted` 日志。
  - Bybit：ticker 的 `fundingRate` 与 `fundingIntervalHour`。
  - OKX：`fundingRate`（将在 `fundingTime` 结算的本期预测值）；间隔 = `nextFundingTime − fundingTime`；`next_funding_ms = fundingTime`。
- **价格**：各子项相互独立，失败的留 None 并记 `optional_fetch_failed`；全部失败才抛错。
- **订单簿**：只留中间价 ±`depth_pct`% 的档位。币安 REST 每侧最多 5000 档，覆盖不到时 `covered_pct` 如实给出
  （冒烟实测约 2.7%–3.3%）；Coinbase `level=2` 是完整聚合订单簿，`covered_pct` 恒等于 `depth_pct`。
- **错误**：全部抛 `netkit.CollectorError` 子类。HTTP 4xx → `HttpStatusError`；Bybit `retCode != 0` / OKX `code != "0"` →
  `ExchangeApiError`；结构不符 → `ResponseFormatError`。Bybit `10006`、OKX `50011`（限流）会按退避重试。
- **限流**：`Settings.limit_for(venue)` 的 rps / burst / 并发。币安按权重计：一次请求消耗 `权重 ÷ weight_per_token` 个令牌
  （现货 5、U 本位 2、币本位 2），默认 rps 下每分钟最多用掉官方权重上限的一半。OKX 的 OI 历史限额比其它接口严一倍，一次算 2 个令牌；
  小时主动买卖量更严，一次算 4 个。Coinbase 的逐笔回补用单独的令牌桶（场所限速的一半），主流程的请求不排在它后面。

## 端点核实表（2026-12-19 对照官方文档，并各录制了一份真实响应）

依据：`binance/binance-spot-api-docs` 的 `rest-api.md`、`developers.binance.com` 衍生品文档、
`bybit-exchange.github.io/docs/v5`、`www.okx.com/docs-v5/en`、`docs.cdp.coinbase.com`（Exchange API）。

| 端点 | 参数 | 权重 / 限流 | 备注 |
|---|---|---|---|
| 币安 `GET api.binance.com/api/v3/klines` | `symbol` `interval` `startTime` `endTime` `limit`（≤1000） | 2 | 列：开盘时刻、开、高、低、收、量、收盘时刻、成交额、笔数、主动买入量… |
| 币安 `GET /api/v3/depth` | `symbol` `limit`（≤5000） | ≤100: 5；≤500: 25；≤1000: 50；≤5000: 250 | `bids` / `asks` 为 `[价, 量]`；无时间字段 |
| 币安 `GET /api/v3/ticker/price` | `symbol` | 2 | `price` |
| 币安 `GET fapi.binance.com/fapi/v1/klines` | 同现货，`limit` ≤1500 | <100: 1；<500: 2；≤1000: 5；>1000: 10 | 列序同现货 |
| 币安 `GET /fapi/v1/markPriceKlines` | `symbol` `interval` `startTime` `endTime` `limit`（≤1500） | 与 `/fapi/v1/klines` 相同分档 | 标记价 K 线；列序同 K 线，成交量与主动买入量列恒为 `"0"`（存为 `market="mark"`，不填买卖量）；基差历史用它 |
| 币安 `GET /fapi/v1/openInterest` | `symbol` | 1 | `openInterest` `time` |
| 币安 `GET /fapi/v1/premiumIndex` | `symbol` | 1 | `markPrice` `indexPrice` `lastFundingRate` `nextFundingTime` `time` |
| 币安 `GET /fapi/v1/fundingInfo` | 无 | 0；与 `fundingRate` 共享 500 次 / 5 分钟 / IP | 只列出调整过上下限或间隔的合约 |
| 币安 `GET /fapi/v2/ticker/price` | `symbol` | 见未核实项 | `price` `time` |
| 币安 `GET fapi.binance.com/futures/data/openInterestHist` | `symbol` `period` `startTime` `endTime` `limit`（≤500） | 0；1000 次 / 5 分钟 / IP | 两端含；升序；只留近 1 个月（2026-12-24 核对） |
| 币安 `GET dapi.binance.com/futures/data/openInterestHist` | `pair` `contractType=PERPETUAL` `period` `startTime` `endTime` `limit`（≤500） | 1 | 同上；`sumOpenInterest` 单位张，`sumOpenInterestValue` 单位 base 币（2026-12-24 核对） |
| 币安 `GET dapi.binance.com/dapi/v1/openInterest` | `symbol` | 1 | `openInterest` `contractType` `time` |
| 币安 `GET /dapi/v1/premiumIndex` | `symbol` 或 `pair` | 10 | 返回数组 |
| 币安 `GET /dapi/v1/exchangeInfo` | 无 | 1 | `symbols[].contractSize`；`rateLimits` 里权重上限 2400 / 分钟 |
| Bybit `GET api.bybit.com/v5/market/kline` | `category=linear` `symbol` `interval=1` `start` `end` `limit`（≤1000） | IP 600 次 / 5 秒 | 降序；线性合约 `volume` 为 base 币 |
| Bybit `GET /v5/market/tickers` | `category` `symbol` | 同上 | 线性：`markPrice` `indexPrice` `lastPrice` `singleOpenInterest` `singleOpenInterestValue`（单边）`openInterest` `openInterestValue`（两侧之和，只作后备）`fundingRate` `nextFundingTime` `fundingIntervalHour` |
| Bybit `GET /v5/market/open-interest` | `category=linear` `symbol` `intervalTime=5min/1h` `startTime` `endTime` `limit`（≤200） | 同上 | 两端含；降序；`openInterest`（两侧之和）`singleOpenInterest`（单边）`timestamp`（2026-12-24 核对） |
| Bybit `GET /v5/market/mark-price-kline` | `category=linear` `symbol` `interval=5/60` `start` `end` `limit`（≤1000） | 同上 | 降序；`[开盘时刻, 开, 高, 低, 收]`；只用来给 OI 历史折美元 |
| OKX `GET www.okx.com/api/v5/market/history-candles` | `instId` `bar=1m` `after` `before` `limit`（≤100） | 20 次 / 2 秒（IP） | 降序；`[ts,o,h,l,c,vol,volCcy,volCcyQuote,confirm]`，合约 `volCcy` 为 base 币 |
| OKX `GET /api/v5/public/open-interest` | `instType=SWAP` `instId` | 20 次 / 2 秒（IP + instId） | `oi`（张）`oiCcy`（币）`oiUsd` |
| OKX `GET /api/v5/rubik/stat/contracts/open-interest-history` | `instId` `period=5m/1H` `begin` `end` `limit`（≤100） | 10 次 / 2 秒（IP + instId） | 降序；`begin` / `end` 都是开区间，按周期起点 |
| OKX `GET /api/v5/public/funding-rate` | `instId` | 10 次 / 2 秒（IP + instId） | 间隔按 `nextFundingTime − fundingTime` |
| OKX `GET /api/v5/public/mark-price` | `instType=SWAP` `instId` | 10 次 / 2 秒（IP + instId） | `markPx` |
| OKX `GET /api/v5/market/index-tickers` | `instId=BTC-USDT` | 20 次 / 2 秒（IP） | `idxPx` |
| OKX `GET /api/v5/market/ticker` | `instId` | 20 次 / 2 秒（IP） | `last` |
| OKX `GET /api/v5/public/instruments` | `instType=SWAP` `instId` | 20 次 / 2 秒（IP + instType） | `ctVal` `ctMult` `ctType`（只在 OI 缺 `oiCcy` 时调用） |
| Coinbase `GET api.exchange.coinbase.com/products/{id}/candles` | `granularity=60` `start` `end` | 公开端点 10 次 / 秒 / IP（突发 15） | 一次最多 300 根，超出整个请求被拒；列 `[时刻(秒), 低, 高, 开, 收, 量]`；无成交的分钟没有记录 |
| 币安 `GET dapi.binance.com/dapi/v1/klines` | 同现货，`limit` ≤1500 | 按 U 本位的分档计（未核实） | 成交量列单位张；第 8 列成交量、第 11 列主动买入量单位 base 币（2026-12-24 实测，见未核实项） |
| OKX `GET /api/v5/rubik/stat/taker-volume-contract` | `instId` `period=1H` `unit=0` `begin` `end` `limit`（≤100） | 5 次 / 2 秒（IP + instId） | 降序；`[ts, 主动卖, 主动买]`；`begin` / `end` 都是开区间；1 小时档只留 1,440 条（2026-12-24 核对） |
| Coinbase `GET /products/{id}/trades` | `limit`（≤1000）`after` | 公开端点 10 次 / 秒 / IP | 按编号降序；`after` 开区间，返回更早的；`side` 为挂单方；响应里没有限速头（2026-12-24 核对） |
| Coinbase `GET /products/{id}/ticker` | 无 | 同上 | `price` `time`（ISO 8601） |
| Coinbase `GET /products/{id}/book` | `level=2` | 同上 | 完整聚合订单簿，`[价, 量, 订单数]`；BTC-USD 响应约 1 MB |

## 未核实项

- 币安 `/fapi/v2/ticker/price`：官方文档页太长没取到这一节，路径与字段只经过实测（返回 `symbol` / `price` / `time`），权重按 1 计。
- 币安 `openInterest` 的单位：U 本位文档没写（实测 ≈ base 币数量）；币本位文档只写 "Open interest"，按相邻的持仓统计端点
  （`sumOpenInterest` 单位 cont）与实测判断为张数。`contractSize` 文档没写单位，按币安合约规格（BTCUSD 每张 100 美元）理解；
  实测换算结果 15.6k BTC / 7.3 亿美元，量级合理。
- OI 历史的时刻语义文档写得含糊或没写，按实测：2026-12-24 用本机连续几天的实时快照逐点比对，币安 U 本位最大差 0.16%（191 个点）、
  Bybit 0.18%（165 个点）、OKX 按「起点 + 周期」0.31%（208 个点，平均 0.013%），换成别的偏移都明显更差。
- 币安币本位 OI 历史为什么比实时值高 2.6%–4.7%：文档没解释。差额不是固定倍数也不是固定张数，也对不上各季度合约的持仓，所以不做「修正」。
- 币安 `fundingInfo` 未列出合约时的默认间隔（8 小时）文档没写，已做成参数；录制当天 BTCUSDT 在列表里。
- 币安 `lastFundingRate` 文档没说明是「上一期已结算」还是「本期预测」，按当前费率使用。
- 币安 `openInterest` 与 OKX `oi` / `oiCcy` 是单边还是双边：文档没写。按实时数据判断为单边：把各合约的持仓量折成最小下单单位，
  两侧之和必为偶数，而币安 120 个合约里偶数占 49%、OKX 316 个合约里占 49%（2026-12-23）。
- Bybit ticker 四个持仓量字段的单边 / 双边定义出自官方文档（REST 与 WS 的 ticker 页写法相同：both sides / single side，2026-12-23 核对），
  实时数据也吻合（943 个合约里双边字段 96% 为偶数、单边字段 48%，且 952 个合约都带单边字段）。数量与金额的单位、顶层 `time` 是否为毫秒：文档没写，按实测
  （`singleOpenInterestValue ÷ singleOpenInterest ≈ 标记价`，`time` 为 13 位）。WS 的 ticker 也有这四个字段，但本项目的 Bybit WS 只订成交与强平，不取持仓量。
- Bybit K 线 `start` / `end`、Coinbase K 线 `start` / `end`（接受 Unix 秒）都是「按开盘时刻、两端含」：文档没写，按实测。
- OKX `history-candles` 同时带 `after` 与 `before`（都是开区间）：文档只分别说明了两个参数，组合用法按实测。
- Bybit 超过 IP 限流返回 HTTP 403 并要求停 10 分钟：`netkit.HttpClient` 把 403 当作「被拒」（不重试、计入健康），
  但不会像 429 / 418 那样登记主机封禁期；默认 5 rps 离 600 次 / 5 秒很远，实际未触发过。
- 币安币本位 K 线的列单位：官方文档页当天没能打开，权重也没核对到；单位按真实返回核对：1000 根 K 线的「张数 × 100 ÷ 第 8 列」全部落在该分钟的
  高低价之间，主动买入量同样（988 根有主动买入的全部吻合）。
- Coinbase 逐笔接口偶尔返回 500（实测约二十次一次，重试即好），原因未知；单页延迟 0.4–5.6 秒。
- Coinbase 的 1 分钟 K 线在交易所故障期间会先给一份没写全的（2026-12-24 02:21、18:47 UTC 各一根，成交量差几倍到上百倍），
  事后再取才对。回补时成交量对不上会先重取这一段 K 线再判断。
- 默认限流（`market.config.DEFAULT_VENUE_LIMITS`：bybit / okx 5 rps、coinbase 3 rps）都低于上表的官方上限，未做压测。
- Coinbase 完整订单簿每轮约 1 MB，60 秒一次的带宽与解析开销未在长时间运行下评估；官方建议实时数据用 WebSocket。
