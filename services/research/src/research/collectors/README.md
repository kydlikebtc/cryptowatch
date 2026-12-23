# 长历史采集器

规格 `docs/07-P4-实现规格.md` 第 2.4 节。每个来源一个 `*_hist.py`，实现 `base.HistorySource`；一页一页往后翻，
写库与续传在 `research._backfill_loop`。只用公开只读接口，不带任何凭据。

```bash
python -m research backfill --source bybit --from 2024-01-01   # 可重复执行，断点续传
python -m research status                                      # 覆盖范围与缺口，不联网
```

## 端点依据（2026-12-23 对照官方文档，并用真实响应核对）

| 来源 | 接口 | 官方限额 | 每页 | 序列 | 最早（实测） |
|---|---|---|---|---|---|
| `binance` | `/fapi/v1/klines`、`/fapi/v1/markPriceKlines` | 2400 权重 / 分钟，满页权重 5 | 1000 | 永续与标记价 15m / 1h | 2019-09-08；标记价 2019-12-23 |
| | `/api/v3/klines` | 6000 权重 / 分钟，权重 2 | 1000 | 现货 15m / 1h | 2017-08 |
| | `/fapi/v1/fundingRate` | limit > 200 时 100 次 / 5 分钟 | 1000 | `funding_8h_pct:binance` | 2019-09-10 |
| | `/fapi/v1/klines`（QQQUSDT） | 同上 | 1000 | `qqq_px:binance` | 2026-04-06 |
| `bybit` | `/v5/market/kline` | 600 次 / 5 秒 / IP，超限 HTTP 403，停 10 分钟 | 1000 | 永续 1h、`qqq_px:bybit` | 2020-03-25；QQQ 2026-05-07 |
| | `/v5/market/open-interest` | 同上 | 200 | `oi_base:bybit` | 连续自 2020-08-04 08:00 |
| | `/v5/market/funding/history` | 同上 | 200 | `funding_8h_pct:bybit` | 2020-03-25 |
| | `/v5/market/account-ratio` | 同上 | 500 | `ls.acct:bybit` | 连续自 2020-08-04 08:00 |
| `okx` | `/api/v5/market/history-candles` | 20 次 / 2 秒 / IP | 300 | 永续 1h | 只取 2020-01-01 起 |
| | `/api/v5/public/funding-rate-history` | 10 次 / 2 秒 | 400 | `funding_8h_pct:okx` | 只有最近约 3 个月 |
| `coinbase` | `/products/BTC-USD/candles` | 10 次 / 秒 / IP | 300 | 现货 15m / 1h | 2017 年已有 |
| `deribit` | `public/get_volatility_index_data` | **未公布** | 1000 | `dvol` | 2021-03-24 |
| `stable` | `/stablecoincharts/all` | **未公布** | 全量一次 | `stable_cap_usd` | 2017 年 |
| `bitview` | `/api/series/bulk` | 声明不限流 | 全量一次 | `onchain.nrpl_usd`、`onchain.cdd` | 至少 2020-01-01 |
| `hyperliquid` | `POST /info` `fundingHistory` | 1200 权重 / 分钟 / IP；满页权重 45 | 500 | `funding_8h_pct:hyperliquid` | 2023-05-12 |

实际速率 = 官方限额 × `RESEARCH_BACKFILL_RATE_SHARE`（默认 0.2）；未公布的一律每秒 2 次。Hyperliquid 另封顶在
每分钟 100 权重：2023-05 至今约 65 页 × 45 权重，**全量要跑约一小时**。

网络错误与 5xx 按 1、2、4、8 秒退避，第 5 次仍失败就放弃这条序列；429 / 418 / 403 / 451 或各所自己的限流业务码
一出现，本次运行不再访问该来源，其余来源照常。再跑一次命令即从断点继续。

## 口径

- **持仓量是单边**：Bybit 的 `openInterest` 是多空两侧之和，用 `singleOpenInterest`；个别历史段缺这个字段时用双边 ÷ 2
  并打 `oi_single_side_missing`。
- **费率折成 8 小时等效**：接口只给结算时刻，间隔由相邻结算推断（`research._settle`）。Hyperliquid 在 2023-06-08
  之前是 8 小时一次、之后每小时一次。末尾一次结算若分不清间隔，留到下次运行再写。结算时刻截到整分钟。
  币安的 `rateType=Special` 是分红类附加费率，不算。OKX 取 `realizedRate`。
- **没收盘的条不写**；价格不合理的条当作缺，记 `history_bars_invalid`。
- **主动买卖量**只有币安永续与现货提供，其余为 null（不是 0）。
- **可得时刻**：K 线类 = 收盘；持仓量、多空比 = 快照时刻；DVOL 接口给的是小时起点，写库时换成小时末；
  稳定币 = 日末 + 6 小时；链上 = 日末 + 3 小时。
- Bybit 的持仓量与多空比在 2020-07-20 08:00 有孤立的一条，到 2020-08-04 08:00 之间接口没有数据（直接查询核对过），
  `status` 会把这段列为缺口。
- Coinbase 停机或没有成交的时段没有 K 线，它的 15m 合成 1h 与原生 1h 偶有不到 1% 的成交量差（对方的数据，价格一致）。
- OKX 2019-12 的小时线成交量换算系数与 2020 年起相差 100 倍，不可信，跳过。

## 未核实项

- Deribit 未鉴权接口与稳定币接口的限流数值：官方只说有限流，没有公布数字。
- Bybit 持仓量与多空比的时间戳是周期起点还是终点，文档没写。实测 1h 与 5min 在同一时刻的值相同，整点过后一两分钟就能取到且
  不再变化，按「该时刻的快照」处理。
- OKX `history-candles` 同时传 `after` 与 `before`、Coinbase `start` / `end` 两端都含、Bitview `end` 不含：
  文档没写，均为实测行为。
- 各所行情与稳定币数据用于收费产品的再分发条款（规格 8.3 与第 17 节）。
- 链上数据许可为 CC BY 4.0，展示时须署名「Bitview (bitview.space)，CC BY 4.0」；`stable_cap_usd` 对应的因子
  在取得许可前按规则文件的 `license_cleared=false` 处理。

## 夹具（`tests/fixtures/p4/*_hist/`）

2026-12-23 用采集器自己的请求参数录制，窗口多为 2024-03-01 起几小时到几天；QQQ 与 OKX 费率取 2026-12-21 前后，
Hyperliquid 取跨越结算间隔变更的 2023-06-05 至 06-08。除 `stable_hist/charts_all.json` 只截取 2024-02-28 至
2024-03-08 之外都是原样响应。
