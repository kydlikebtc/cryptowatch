# web · 前端外壳、妖币雷达页与 BTC 终端页

Vite 8 + React 19 + TypeScript 6（strict）+ zod 4 + react-router 8（声明式模式），pnpm 管理依赖。
接口约定见 `../docs/03-P0-实现规格.md` 第 2、5、6 节、`../docs/04-P1-实现规格.md` 第 3、4、6 节
与 `../docs/05-P2-实现规格.md` 第 2、7 节。

## 常用命令

```bash
pnpm install
pnpm dev          # 开发服务器，/api 代理到 http://127.0.0.1:8080（可用 VITE_RELAY_TARGET 覆盖）
pnpm dev:mock     # 不需要中继：vite 中间件返回 ../tests/fixtures/contract/*.json
pnpm test         # vitest + 覆盖率（门槛：行 / 语句 / 函数 80%，分支 70%）
pnpm lint         # eslint（strictTypeChecked，零警告）
pnpm build        # tsc -b && vite build → dist/
pnpm e2e          # Playwright 端到端（需要先 pnpm build；仓库根的 make e2e 会自动构建）
```

### 端到端测试（`e2e/`）

`e2e/global-setup.ts` 会自行拉起本地栈并在结束时清理：在系统临时目录里起真实的中继进程（托管 `dist/`，
只监听回环地址，默认端口 18080 / 18081）、用管理 CLI 现场生成一个设备上限为 3 的订阅码、回放契约夹具。
密钥与订阅码每次随机生成，只经环境变量传给测试进程，不落盘。

- 需要仓库根已执行 `uv sync`（用 `../.venv/bin/python`，可用 `E2E_PYTHON` 覆盖）。
- 浏览器：`pnpm exec playwright install chromium`，或 `E2E_BROWSER_CHANNEL=chrome pnpm e2e` 使用本机 Chrome。
- 端口冲突时设 `E2E_PUBLIC_PORT` / `E2E_INGEST_PORT`。
- 中继在测试里下发的是 `../ops/Caddyfile` 里的内容安全策略，用例断言控制台没有 CSP 拦截。
- 「数据延迟 / 过期」用 `python -m squeeze replay --age-s <秒>` 推送生成时刻倒退的信封来构造。
- 终端页的九个块（含 P2 的 `range / pivots / sentinels`）由 `python -m market replay` 从契约样例回放。
- 链上服务的六个块（P3）由 `python -m chain replay` 回放，只在 `e2e/chain.spec.ts` 与 `e2e/chain-panorama.spec.ts` 里用：它们自带一套中继
  （`e2e/chainStack.ts`，端口 = 上面两个端口各加 10），不改变其它用例看到的数据。

`pnpm dev:mock` 的演示订阅码是 `DEMO-0000-0000`（纯占位，可用 `MOCK_CODE` 覆盖），
也可以直接打开 `http://127.0.0.1:5173/#code=DEMO-0000-0000` 走带码链接流程。
`MOCK_SCENARIO=delayed|stale|no_data|error` 可切换到数据延迟 / 过期 / 无数据 / 出错的场景；
`MOCK_CHAIN` 取值相同、只作用于链上服务的六个块（`mock/mockChain.ts`），用来看「只有行情侧」「只有一侧过期」。
假中继同样提供终端页的九个块（`market / derivatives / structure / options / ladder / macro / range / pivots /
sentinels`）与实时价：
SSE 每秒推一条围绕夹具价随机游走的 `price` 事件，`GET /api/price` 返回最新一条；
`MOCK_PRICE=frozen` 只给一次（用来看「价格延迟」），`MOCK_PRICE=off` 完全不给（用来看「快照价」）。
哨兵流会定时冒出新事件（标题带「（模拟）」，`mock/mockSentinels.ts`）：默认每 20 秒一条，
`MOCK_SENTINEL_S=<秒>` 可调，设 0 关闭；只在默认场景下生效。新事件经 SSE 的 `block` 事件通知页面去拉。

## 目录

```
src/contract/    手写 zod schema（与 packages/contract 的 JSON Schema 有防漂移测试）
src/data/        http（401 统一处理）、fetchBlock（ETag）、blockStore、SSE、同步调度、登录、
                 price（实时价：store + /api/price 兜底轮询）
src/app/         服务注入、会话、偏好、路由；pageScope.ts 定义每个页面用到哪些块
src/features/    health（延迟 / 过期 / 数据源告警；按页面汇总）、squeeze（KPI、总榜、双所、排行、归因、规则）、
                 terminal（KPI 条、衍生品四卡、结构、期权、宏观；ladder/ 是价格梯度图，
                 layout.ts 为选桶、截断与排布的纯函数，chart.ts 为自绘 SVG 的几何计算；
                 range/ 箱体卡、wave/ 波段状态灯与历程抽屉、pivots/ 三级拐点、
                 sentinels/ 哨兵流与提示音 / 浏览器通知）
src/components/  通用组件（徽标、面板、标签页、状态占位、顶栏、页脚、抽屉）
src/styles/      设计令牌与样式（tokens.css 开头有设计语言说明）
mock/            开发用假中继（只在 vite serve 时加载）
```

## 约定

- 所有可调参数在 `src/config.ts`；评分与阶段阈值不在前端，由 squeeze 块的 `rules` 下发并原样渲染。
- 日志只走 `src/lib/logger.ts`（结构化 JSON），生产默认 `warn` 级，可用 `VITE_LOG_LEVEL` 调整；
  最近 200 条留在内存，控制台执行 `__cdLogs()` 可导出。
- 不使用内联 `style` 与内联脚本：动态宽度的条形图用 SVG 属性绘制，适配严格的 CSP。
- 外链只接受 `https:`，统一 `rel="noopener noreferrer"`。
- 改了 `packages/contract` 的模型后，这里的 zod schema 要跟着改，否则 `contract.test.ts` 会失败。

## 口径说明（前端自定，规格未写死的部分）

- 「S 级」= STEALTH 阶段数量，「A 级」= IGNITE 阶段数量（`config.squeeze.gradeS / gradeA`）。
- 「负费率数」= `funding_pct < 0` 的入榜候选数。
- 「头号标的」= 总分最高者，同分取 24h 成交额大的。
- 「48h OI 暴增」只收 `doi_48h_pct > 0`，按增幅降序取前 18。
- 「逼空火药桶」= `funding_pct < 0` 且总分 ≥ `rules.list_min_score`，按总分降序、同分费率更负者优先，取前 20。
- 兜底轮询：SSE 正常时按各块 `cadence_s` 轮询（有 ETag，未变化只是一个 304）；SSE 断开或浏览器不支持时
  缩短到 `config.sync.streamDownPollMs`（60 秒）。
- SSE 的 `block` 事件在哈希或生成时刻有变化时触发对账；此刻若已有在途请求，等它结束后再拉一次（不合并进去）。
- 304 带的 `X-Generated-Ms` 比本地新时，只更新信封的 `generated_ms`（内容没变但重新算过）。
- 数据年龄按服务端时钟算：用接口响应的 `Date` 头与 SSE 心跳的 `ts_ms` 估计本地时钟偏差，
  超过 `config.clock.toleranceMs`（5 秒）才校正。
- 契约校验忽略不认识的新增字段；`schema_version` 的主版本不在 `SUPPORTED_SCHEMA_MAJORS` 里时提示「数据版本不兼容」。
- 妖币数据已展示而 `core` 块还没有数据时，告警条提示「系统状态暂不可用，无法确认数据源健康」。
- 已登录时打开带码链接不会自动换号：先在顶部询问，确认后才退出当前会话并用链接里的码登录。

### BTC 终端页（P1）

- 每张卡通过 `BlockPanel` 只订阅自己的块，各自处理加载 / 无数据 / 出错；延迟（> 1.5 × cadence）与过期（> 3 × cadence）
  标在卡片标题栏，过期的卡片内容压暗。KPI 条没有标题栏，行情块的状态写在条的下方。
- 数据同步按页面裁剪（P2 起，见下一节）：只拉当前页面用到的块。
- 实时价只走中继：SSE 的 `price` 事件写入 `priceStore`；`/api/price` 兜底只在有页面需要价格、且（SSE 未连通或
  距上次新价超过 `terminal.price.staleMs`）时每 `pollMs` 请求一次。乱序、重复、别的标的的价格被丢弃。
- 「价格延迟」= 距上次收到新价超过 10 秒，或行情时刻本身比服务端时钟旧超过 10 秒 + 校时容差（防兜底接口返回陈旧缓存）。
  还没收到过实时价时显示行情块 / 梯度块里的价格并标「快照价」。
- 空值：需要积累历史才有的字段（费率与基差的变化量、z 值、现货基线与集中区、未回补完的成交量分布周期）显示「积累中」，
  其余显示「—」，都不显示 0。
- 梯度图（`features/terminal/ladder/layout.ts`）：
  - 步长：在不细于块里 `bucket_usd` 的候选（100 / 250 / 500 / 1000）里取「价格跨度 ÷ 步长 ≤ `maxSpanRows`（48）」的最细一档。
  - 现价行把条目分成上下两区（≥ 现价在上），现价所在的桶可能上下各出现一行，标「现价档」。
  - 每桶每侧最多 5 条：先每个类别出一条优先级最高的，再按优先级补齐；折叠掉的条数显示为 `+N`。
  - 连续的空档压缩成一行；桶的「距现价」取桶中间价。
  - 悬停 / 聚焦显示明细，点击固定（触屏用），再点或按 Esc 关闭。
- GEX 柱图横轴按行权价顺序等宽排列（行权价间距不均匀），Flip 与现价两条参考线在相邻行权价之间线性插值。
- 宏观条目 `available=false` 时：原因里带「未接入」的标「未接入」，其余（已接入但本轮失败）标「暂不可用」。
- 卡片底部的小字口径只引用块里带的 `rule_version` / `dealer_assumption`，不在前端写死阈值数值。

### BTC 终端页（P2）

- 订阅范围（`src/app/pageScope.ts`）：妖币页只同步 `squeeze / core`，终端页只同步终端的九个块；登录页什么都不拉。
  切换页面时只换轮询的块，SSE 连接不重连；回到一个页面时立刻补拉一次（有 ETag）。别的页面的 `block` 事件直接忽略。
  顶部告警条也只汇总当前页面的块：妖币页看 `core` 里的数据源与公告，终端页看 `market` 块的数据源健康与九个块的延迟 / 过期。
- 箱体卡（`range/`）：位置百分比与「价值区上方 / 内 / 下方、探出上下沿」由前端用实时价对照箱体价位现算，
  实时价不可用时退回块里生成时刻的读数；探出箱体超过 `terminal.range.overflowPct` 的部分贴边显示。
  没有箱体时显示已等待时长、前箱体与它的破位跟踪。「持续时间对比历史」的样本数不足时只写样本数，不下结论。
- 波段状态灯（`wave/`）：六个阶段只点亮当前一个，没有阶段（`phase = null`）时全部不亮，文字用数据里给的阶段说明与提示。
  助推因子 `available = false` 的画虚线框、标「不可用」并写出原因。「波段历程」抽屉按时间倒序列出已结束的阶段。
- 三级拐点（`pivots/`）：已确认拐点按确认时间倒序；未确认极值的进度条 = 已回撤 ÷ 需要的 ATR 倍数。
  疑似拐点（提前预警）本期只显示数据里给的期数说明。
- 哨兵流（`sentinels/`）：只显示数据里的最近 40 条；类别 / 方向筛选只影响显示，不影响提醒。
  事件的标题、明细与上下文行全部按纯文本渲染。第一次拿到数据时的事件不算「新」，之后出现的新 id 高亮
  `terminal.sentinels.highlightMs`（60 秒）。
- 提示音与浏览器通知：两个开关默认关，偏好存在本机（`localStorage`，和主题、密度同一条记录）。
  只对「注意」及以上（`terminal.sentinels.alertMinSeverity`）的新事件生效；一轮新事件最多弹
  `notifyMaxPerBatch`（3）条通知，多出来的合成一条汇总。通知权限只在点开关时由浏览器自己询问，
  被拒绝或浏览器不支持时开关回落并在卡片里说明。提示音用 Web Audio 现场合成（没有音频文件），
  浏览器要求页面上有过一次点击才能出声：上次开着的话，本次会话里第一次点击页面后才真正启用。
  提醒只在终端页打开时有效（别的页面不轮询哨兵块）。
- 梯度图：已发生一侧（`past`）按事件发生时间倒序排在价位列左边，条目带方向标记与「多久之前」；
  默认只画现价 ±`view_pct`（数据里给，默认 15）内的条目，「显示全部」切到全部价位；类别开关按两侧分组。
  兼容还没有 `time_ms / dir / view_pct` 的 ladder-1.0 数据。
- 卡片底部的小字口径都带上块里的 `rule_version`，阈值数值不在前端写死。

### BTC 终端页（P3）

- 新增六个块（`hl_positions / cex_positions / liq_est / panorama / chain_ladder / chain_sentinels`）由链上服务推送，
  全部在终端页的订阅范围里。页面自上而下：KPI 条、主战区全景图、波段与箱体、梯度图 / 拐点与哨兵 / 衍生品两栏、
  链上持仓两组卡（实测在前、估算在后）、成交量结构与期权、宏观。KPI 条里「HL 清算磁力」一格自己订阅 `hl_positions`。
- 双块合并（`terminal/MarketChainPanel.tsx`）：梯度图 = `ladder` + `chain_ladder`，哨兵流 = `sentinels` + `chain_sentinels`，
  合并是两个纯函数（`ladder/mergeLadder.ts`、`sentinels/mergeSentinels.ts`）。标题栏分别写行情侧、链上侧的更新时间；
  缺一侧时照常显示另一侧并说明缺什么；只有一侧过期时说明并只压暗那一侧的梯度条目，在场的都过期才压暗整张卡。
- 梯度图：现价、桶宽与视野以行情侧为准（行情侧没有现价时不拿链上侧的顶替）；推算类条目（清算估算带、CEX 估算批次）
  用虚线框和空心色标，清单与全景图共用 `panorama/config.ts` 的 `estimateCategories`。
  类别颜色按「未发生 / 已发生」各自从头取色，与全景图一致。
- 哨兵流：按 id 去重、时间降序，类别计数相加；两个块各自建「见过哪些」的基线，链上侧晚到时它带来的历史事件不高亮也不提醒。
  链上服务的事件不带箱体状态，合并时换成一句说明，不显示成「暂不可用」。

## 未核实项

- 中继的实时价通道在写前端时尚未实现，以下是按规格第 4 节做的假设：SSE `event: price` 的 data 与
  `GET /api/price?symbol=BTC` 的 200 响应体都是 `{symbol, price, ts_ms}`；还没有价格时返回 `503 {"error":"no_data"}`。
  只用 `pnpm dev:mock` 的假中继验证过，未与真实中继联调。

- `/api/me` 的 `expires_at` 实际是 ISO-8601 UTC 字符串（已与中继联调）；前端仍兼容毫秒、秒，`label` 允许为 null。
- 只在 Chrome 里跑过端到端；Safari、Firefox 与真机未测。
- 浏览器通知与提示音只在单元测试里用假的 `Notification` / `AudioContext` 验证过分支逻辑；提示音另在 Chromium 里
  用 `pnpm dev:mock` 跑过（日志显示已播放、控制台无报错，没有人工确认听感）。真实的权限弹窗流程、
  Safari / Firefox / 移动端的行为（例如 Android Chrome 不允许页面直接 `new Notification`）未实测——
  构造通知失败时只记日志，不影响页面。
- 端到端只用本机 Chrome（`E2E_BROWSER_CHANNEL=chrome`）跑过；Playwright 自带的 Chromium 需要先安装对应版本。
- 登录限速的 429 响应体规格未给出，前端只按状态码判断。
- `content_hash` 前端不重算校验（只当作 ETag 与变更标识使用）。
