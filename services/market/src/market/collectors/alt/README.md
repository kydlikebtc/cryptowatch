# alt 采集器：Hyperliquid / Deribit / DefiLlama

只访问公开只读接口，不带任何鉴权。组装入口在 `market.collectors.alt`：
`build_hyperliquid_collector(settings)`、`build_deribit_collector(settings)`、`build_defillama_collector(settings)`。
冒烟：`RELAY_INGEST_SECRET=<任意非占位值> uv run python -m market.collectors.alt.smoke`（共 5 个请求）。

## 端点依据（2026-12-19 对照官方文档并用真实响应核对）

| 数据源 | 请求 | 用到的字段与单位 | 限流（官方） | 本项目的用法 |
|---|---|---|---|---|
| Hyperliquid | `POST https://api.hyperliquid.xyz/info`，体 `{"type":"metaAndAssetCtxs"}` | 响应 `[meta, ctxs]`，`meta.universe[i].name` 与 `ctxs[i]` 按下标对应（已下架的带 `isDelisted` 仍占位）。`funding`：**每小时**费率的小数（×100 得百分数）；`openInterest`：标的币数量，**多空两侧之和**；`markPx` / `oraclePx` / `midPx`（可为 null）：美元；`dayNtlVlm`：近 24h 名义成交额，美元 | 每 IP 1200 权重 / 分钟，本请求权重 20 | 每 60 秒 1 次；令牌桶速率封顶 1 次 / 秒 |
| Deribit | `GET /api/v2/public/get_book_summary_by_currency?currency=BTC&kind=option` | `open_interest`：**标的币数量**（不是张数；文档注明有 8 小时延迟）；`mark_iv`：年化**百分数**；`underlying_price`：该交割日算 IV 用的期货 / 合成远期价；`estimated_delivery_price`：指数价 | 未鉴权请求按 IP 限流，数值未公开；超限返回 10028 | 每 300 秒 1 次 |
| Deribit | `GET /api/v2/public/get_instruments?currency=BTC&kind=option&expired=false` | `expiration_timestamp`（毫秒，交割日 08:00 UTC）、`strike`、`option_type`、`contract_size`（BTC 期权为 1 BTC / 张）、`base_currency` | 持续 1 次 / 秒，文档不建议定时轮询 | 进程内缓存，只在汇总里出现缓存没有的合约时重拉；独立限流分组 |
| Deribit | `GET /api/v2/public/get_volatility_index_data?currency=BTC&start_timestamp&end_timestamp&resolution=60` | `data: [[ts_ms, open, high, low, close]]`，DVOL 为年化**百分数**；取窗口内最新一根的收盘值 | 同上 | 每 300 秒 1 次，窗口为最近 10 分钟 |
| DefiLlama | `GET https://stablecoins.llama.fi/stablecoincharts/all` | 日度点：`date`（UTC 00:00 的 Unix 秒，字符串）、`totalCirculatingUSD`（按锚定币种分列的美元市值）；总市值 = 各项之和。没有时间范围参数，每次返回全量（约 1.4 MB） | 免费接口有限流，数值未公开；响应缓存 300 秒 | 每 3600 秒 1 次 |

Deribit 口径补充：

- 合约名 `BTC-DMMMYY-STRIKE-C|P`（日不补零）。`currency=BTC` 下全是币本位（`instrument_type=reversed`）期权：
  权利金以 BTC 计价并以 BTC 结算，合约乘数 1 BTC。USDC 本位的正向期权（`BTC_USDC-…`）挂在 `currency=USDC` 下，P1 不采。
- 到期时间与合约乘数取自 `get_instruments`，不从合约名解析；`oi_contracts = open_interest ÷ contract_size`，
  因此 `OptionQuote.oi_base` 恒等于接口的 `open_interest`。
- 参数错误（如币种不存在）返回 HTTP 400 + JSON-RPC `error`，表现为 `HttpStatusError`；HTTP 200 带 `error` 的表现为
  `ExchangeApiError`，其中 10028 会按退避重试。
- 已到期（`expiry_ms ≤ 当前时刻`）的合约不进链；`mark_iv` / `underlying_price` 缺失或不为正时为 None，不丢整行。

Hyperliquid 口径补充：接口不带时间戳，`HlAssetCtx.ts_ms` 用取数时刻；标的不存在抛 `ExchangeApiError(code="unknown_symbol")`，
已下架抛 `code="delisted"`。`HlAssetCtx.oi_base` 保留接口原值（双边）；`to_oi()` 换出的 `OiSnap` ÷ 2 折成单边，与其他场所同口径，入库的是后者。`netkit.HttpClient` 只支持 GET，这里用 `transport.PostJsonClient` 把请求改成 POST + JSON 体来复用限流 / 重试 / 健康统计。

## 未核实项

- Hyperliquid `openInterest` 的单位与口径：官方文档只给了字段名与示例，都没有写。按真实响应推断为标的币数量
  （BTC 约 4.7 万）；按实时数据判断为多空两侧之和：177 个有持仓的合约折成最小下单单位后 100% 是偶数（2026-12-23），单边口径的场所只有一半左右。
- Deribit 未鉴权公开请求的具体限流数值、DefiLlama 免费接口的具体限流数值：官方文档均未给出。
- Deribit 超限时的 HTTP 状态码：文档只给了业务码 10028；HTTP 200 + 10028 与 HTTP 429 两种情况都做了处理，但没有实测触发过。
- Deribit `open_interest` 的「8 小时延迟」来自 ticker / 订单簿接口的字段说明，汇总接口的文档没有单独写；按同一口径对待。
- `estimated_delivery_price` 作为指数价：与同一时刻 `public/get_index_price?index_name=btc_usd` 的返回相差在正常跳动范围内（实测），
  文档对期权行只写「estimated delivery price for the market」。
