# 宏观来源：纳指代理、链上盈亏与 CDD、经济日历

规格 `docs/07-P4-实现规格.md` 第 8 节。这里只有采集、解析与条目拼装；什么时候拉、怎么落库、
怎么替换 `macro` 块在 `build.py`、`pulls.py` 与 `keeper.py`，用法见 `__init__.py` 的说明。

公布值探测：`probe.py`、`probe_sources.py`（手动运行，见下）。

真实核对：`RELAY_INGEST_SECRET=<任意非占位值> uv run python -m market.p4.macro.smoke`（缺省 8 个请求）。

## 端点依据（2026-12-23 用真实响应核对）

| 来源（健康项） | 请求 | 用到的字段与口径 | 用法 |
|---|---|---|---|
| 币安（`qqq.rest`，与 Bybit 合为一项） | 现有采集器 `fetch_klines_htf("perp", "QQQ", "1h" \| "1d", …)` | 合约 `QQQUSDT`；只取已收盘的 K 线 | 每 3600 秒 2 次 |
| Bybit（币安不可用时） | `GET /v5/market/kline?category=linear&symbol=QQQUSDT&interval=60\|D` | 按开盘时刻**降序**返回；`retCode≠0` 为业务错误，10006 退避重试 | 只在切换时请求 |
| Bitview（`bitview.rest`） | `GET /api/series/bulk?series=net_realized_pnl,realized_profit,realized_loss,coindays_destroyed&index=day1&start&end` | `start` 含、`end` 不含；按请求顺序返回；前三条是美元，第四条是币·天；缺值为 null。净值、亏损、CDD 三条按日落进 P4 点序列（`onchain.nrpl_usd` / `onchain.loss_usd` / `onchain.cdd`），亏损给 `onchain_loss` 哨兵算近 90 天分位 | 每 3600 秒 1 次，9 天；库里不足时先补一次历史 |
| 经济分析局（`bea.rest`） | `GET /API/signup/release_dates.json` | GDP、个人收入与支出（PCE）两项的发布时刻，自带时区偏移 | 每 86400 秒 1 次 |
| 美联储（`fed.web`） | `GET /monetarypolicy/fomccalendars.htm`、`GET /json/calendar.json` | 会议日期；后者（无文档）补声明的具体时刻，拿不到就按当地 14:00 | 每 86400 秒各 1 次 |
| 劳工统计局（`bls.web`） | `GET /schedule/news_release/{cpi,empsit,ppi}.htm` | CPI、非农、PPI 的公布日期与时刻 | **只有**启用 `bls` 且配了 `MARKET_HTTP_CONTACT` 才请求 |

- Bitview 的响应只有整数日期索引。同一索引的 `date` 序列实测 6556 = 2026-12-14，即从 2009-01-01 起算；
  每次都拿返回的起点和请求的起点对账，并校验「净值 = 盈利 − 亏损」，对不上就报错而不是把数字安到错的日子上。
- 404 在这些来源上算数据源失败（路径或序列改名），不按「标的不存在」放过。

## 降级

| 情形 | 结果 |
|---|---|
| 链上数据时刻（当日结束）超过 36 小时 | 保留上次的值，`stale=true` |
| 链上数据时刻超过 72 小时 | `available=false`，原因写明停在哪一天 |
| QQQ 最近一根 1h 条收盘早于 2 小时 | 换备用场所；两路都不行则条目不可用 |
| 某个日程源失败 | 36 小时内沿用上次的在线结果；再久就改用兜底表：这几行对照过官方原文的写「按内置年度日程（某日起对照过官方原文）」，从没对照过的写「日程未校验」 |
| 在线结果与兜底表不一致 | 以在线为准，打告警 `calendar_fallback_mismatch` |
| 请求可能已送到对方的失败（5xx、限流、读超时） | 按 `macro_wiring_v1.json` 的 `retry_base_s` 起翻倍退避，封顶 `retry_max_s` |
| 根本没连上，且健康已经是「不可用」 | 请求没送出去、不占额度：先每 60 秒试一次（`unreached_retry_s`），试满 `retry_base_s` 还不行再按上一行退避 |

门槛、标题、署名与口径小字都在 `rules/macro_v2.json`；日期只在 `rules/calendar_fallback.json`，代码里没有。

## 兜底日程：每年更新一次

`rules/calendar_fallback.json` 里非农、CPI、PPI 各 12 行，来源是官方统计政策部门发布的年度文件
“Schedule of Release Dates for Principal Federal Economic Indicators”（地址见各行的 `source_url`，通常在前一年秋天发布）。
`tests/p4/macro/test_fallback_schedule.py` 把这 36 行锁住，改表必须同时改测试。

1. 每年 10 月起到 statspolicy.gov 找新一年的 PDF，核对标题里的年份，留下下载时刻（UTC）。
2. `pdftotext -layout` 取劳工统计局那一页的三行：Employment Situation、Consumer Price Index、Producer Price Index。
   表里每格只有「日」，月份看列头；再把这一页放大对着看一遍，防止列错位。
3. 往 `calendar_fallback.json` 追加新一年的行。`source_url` 填新 PDF 的地址，`verified_at` 填第 1 步的时刻；
   没有逐行对过的一律留 null，页面与提醒会照实写「日程未校验」。
4. PDF 不写时刻。公布时刻从劳工部最近一期新闻稿里找（文末写有下次公布的日期与时刻），写进 `local_time`（日期加时刻）。
   时区与夏令时由代码换算，表里只填美东当地时间与 `tz`。
5. 先改测试里的日期表、看它失败，再改 JSON，跑 `pytest services/market/tests/p4/macro/test_fallback_schedule.py`。
6. 年中若官方临时改期（例如政府停摆），按公告改对应的行，`source_url` 换成公告地址。

## 公布值探测

`probe.py` 量的是「公布时刻之后多久，免费接口才出现新值」，是手动运行的只读脚本，不接进服务、不需要密钥：

```bash
uv run python -m market.p4.macro.probe --kind nfp --out nfp.json    # 等到下一次公布，每 30 秒问一次
uv run python -m market.p4.macro.probe --kind nfp --once            # 只问一次，确认接口通
```

- `--kind` 可取 `nfp` / `cpi` / `ppi`；`--at 2027-01-08T08:30` 指定公布时刻（美东当地时间），不给就取兜底表的下一次。
- 默认从公布前 60 秒问到公布后 45 分钟，每轮把 JSON 原子地写进 `--out`，中途断掉也留得住已有结果。
- 两个来源：劳工统计局公开接口 v1（主要依据）与圣路易斯联储的 CSV（旁证，更新较晚且有缓存）。
  v1 不带密钥的额度约每天 25 次，脚本每次运行最多用 24 次；**公布当天至多先跑一次 `--once`**，否则额度不够盯完整个窗口。
- 延迟只给上下界。启动时新值已经在了，只记「已经有了」，不给延迟。
- 运行期间别让电脑休眠；错过的轮次会记在 `missed_ticks` 里。

## 夹具（`tests/fixtures/p4/`）

录制于 2026-12-23 09:03–09:05 UTC。

- 原样：`bitview/*.json`、`bea/release_dates.json`、`qqq/*.json`。
- 原样截取：`fed/fomccalendars.htm`（2026、2027 两年全部，2023–2025 各留几行）、`fed/calendar.json`（留 24 条，含 BOM）。
- **构造的**：`bls/*.htm`。没有拿到过真实页面，结构按公开说明编写，PPI 的日期是虚构的；文件开头有声明。

## 未核实项（上线前处理）

- 劳工统计局带上联系方式后是否放行、三个页面的真实结构：都没有核实。解析不依赖列的位置，但第一次启用时必须人工看一次结果。
- 2027 年非农、CPI、PPI 共 36 行的**日期**已逐行对照官方原文；那份原文不写时刻。08:30（美东）按劳工部新闻稿核对：
  写明了的有 1 月非农、1 月 CPI、1 月与 2 月 PPI 四行，其余 32 行按同一固定时刻填写，没有逐行的出处。
- 劳工统计局网站对自动请求返回 403，这 36 行没有与它的在线日程核对过；临时改期不会自动反映到兜底表。
- 2027 年末次议息会议的日期，不同来源说法不一；表里取的是美联储页面录制时的值，需人工再对一次官网。
- Bitview 的「不限流」与可用性只有对方的说法；署名用的许可文本需在上线前重读一遍。
- 美联储的 `json/calendar.json` 没有文档，随时可能变；它失效只影响声明的具体时刻与暂定标记。
