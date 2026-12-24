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
- P4 的用例（`terminal-p4.spec.ts`、`replay.spec.ts`）自带一套中继（`e2e/p4Stack.ts`，端口 = 上面两个端口各加 20），
  评分、体检与疑似拐点的可用态由 `e2e/publish_p4.py` 推送，不改变其它用例看到的数据。
- 提醒的用例在 `alerts.spec.ts` 与 `price-alerts.spec.ts`（后者用 `pushPrice` 逐条推指定价格）；提示音用录音脚本记下，系统通知用替身。
- 中继在测试里下发的是 `../ops/Caddyfile` 里的内容安全策略，用例断言控制台没有 CSP 拦截。
- 「数据延迟 / 过期」用 `python -m squeeze replay --age-s <秒>` 推送生成时刻倒退的信封来构造。
- 终端页的九个块（含 P2 的 `range / pivots / sentinels`）由 `python -m market replay` 从契约样例回放。
- 链上服务的七个块（P3，含 P5 的 `chain_sentinel_stats`）由 `python -m chain replay` 回放，只在 `e2e/chain.spec.ts` 与 `e2e/chain-panorama.spec.ts` 里用：它们自带一套中继
  （`e2e/chainStack.ts`，端口 = 上面两个端口各加 10），不改变其它用例看到的数据。

`pnpm dev:mock` 的演示订阅码是 `DEMO-0000-0000`（纯占位，可用 `MOCK_CODE` 覆盖），
也可以直接打开 `http://127.0.0.1:5173/#code=DEMO-0000-0000` 走带码链接流程。
`MOCK_SCENARIO=delayed|stale|no_data|error` 可切换到数据延迟 / 过期 / 无数据 / 出错的场景；
`MOCK_CHAIN` 取值相同、只作用于链上服务的七个块（`mock/mockChain.ts`），用来看「只有行情侧」「只有一侧过期」。
假中继同样提供终端页的九个块（`market / derivatives / structure / options / ladder / macro / range / pivots /
sentinels`）与实时价：
SSE 每秒推一条围绕夹具价随机游走的 `price` 事件，`GET /api/price` 返回最新一条；
`MOCK_PRICE=frozen` 只给一次（用来看「价格延迟」），`MOCK_PRICE=off` 完全不给（用来看「快照价」）。
哨兵流会定时冒出新事件（标题带「（模拟）」，`mock/mockSentinels.ts`）：默认每 20 秒一条，
`MOCK_SENTINEL_S=<秒>` 可调，设 0 关闭；只在默认场景下生效。新事件经 SSE 的 `block` 事件通知页面去拉。

P4 的 `score / sentinel_stats` 两个块与历史回放接口也有假数据（`mock/mockP4.ts`、`mock/mockHistory.ts`）：可回看 7 天，
价格随时刻起伏；这两个块与 `chain_sentinel_stats` 从 2 天前才有快照，往更早走能看到「该时刻没有快照」。回放时 `MOCK_SCENARIO=no_data`
对应归档是空的，`error` 对应归档不可用。

## 目录

```
src/contract/    手写 zod schema（与 packages/contract 的 JSON Schema 有防漂移测试）
src/data/        http（401 统一处理）、fetchBlock（ETag）、blockStore、SSE、同步调度、登录、
                 price（实时价：store + /api/price 兜底轮询）、
                 history / replayStore / replaySource / snapshotCache（历史快照接口、回放数据源与它的缓存）
src/app/         服务注入、会话、偏好、路由、标签页标题、整页错误边界；pageScope.ts 定义每个页面用到哪些块，
                 以及提醒开着、页面在后台时怎么增减；AppAlerts.tsx 是全站提醒层，在页面与卡片的错误边界之外
src/features/    health（延迟 / 过期 / 数据源告警；按页面汇总，数据源断开时标到用它的卡片）、squeeze（KPI、总榜、双所、排行、归因、规则）、
                 terminal（KPI 条、衍生品四卡、结构、期权、宏观；ladder/ 是价格梯度图，
                 layout.ts 为选桶、截断与排布的纯函数，chart.ts 为自绘 SVG 的几何计算；
                 legacyDerivatives.ts 判断旧版衍生品快照；
                 range/ 箱体卡、wave/ 波段状态灯与历程抽屉、pivots/ 三级拐点、
                 sentinels/ 哨兵流）、alerts（提示音与浏览器通知的唯一出口、两个开关、多标签页只响一声）、
                 price-alerts（到价提醒）、
                 score（评分卡与「口径与局限」抽屉）、suspect（疑似拐点四模型）、
                 sentinel-stats（哨兵徽标与体检抽屉）、replay（回放入口、横幅与时刻控制）
src/components/  通用组件（徽标、面板、标签页、状态占位、顶栏、页脚、抽屉、错误边界、到期提醒）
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
- 一张卡出错只影响自己，来了新数据自动重试，也可以点「重试」；整页出错时可重新加载。
- 数据源断开超过 5 分钟（隔一阵才取一次的来源再加两轮取数间隔）时，用到它的卡片标题栏标出是哪家。
  对应表与取数间隔在 `features/health/sourceCards.ts`，服务端改了间隔或新增来源要同步改这里。
- 标签页标题显示现价，价格停更时加「延迟」，页面在后台时也会按时标出；回放时不带价格。
- 数据同步按页面裁剪（P2 起，见下一节）：只拉当前页面用到的块。
- 实时价只走中继：SSE 的 `price` 事件写入 `priceStore`；`/api/price` 兜底只在有页面需要价格或有到价提醒在等、且（SSE 未连通或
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
  - 悬停 / 聚焦显示明细，点击固定（触屏用），再点或按 Esc 关闭；固定后可以就地设到价提醒。
- GEX 柱图横轴按行权价顺序等宽排列（行权价间距不均匀），Flip 与现价两条参考线在相邻行权价之间线性插值。
- 24 小时内有高重要度宏观事件时，KPI 条多一格「宏观倒计时」。
- 回放旧快照（derivatives-1.0）时，OI 合计与基差的小字按当时的口径写，「同一时段」一节不显示。
- 宏观条目 `available=false` 时：原因里带「未接入」的标「未接入」，其余（已接入但本轮失败）标「暂不可用」。
- 卡片底部的小字口径只引用块里带的 `rule_version` / `dealer_assumption`，不在前端写死阈值数值。

### BTC 终端页（P2）

- 订阅范围（`src/app/pageScope.ts`）：妖币页只同步 `squeeze / core`，终端页只同步终端自己的块；登录页什么都不拉。
  切换页面时只换轮询的块，SSE 连接不重连；回到一个页面时立刻补拉一次（有 ETag）。别的页面的 `block` 事件直接忽略。
  哨兵提醒开着时，任何页面都另外同步 `sentinels / chain_sentinels`；页面隐藏满 60 秒（`sync.backgroundAfterMs`）后只同步这两块
  （没开提醒就都不同步），实时价照常走推送，回到前台立刻恢复并对账。电脑休眠后醒来，所有块先重新对账，对账完成前不标「数据过期」。
  顶部告警条也只汇总当前页面的块：妖币页看 `core` 里的数据源与公告，终端页看 `market` 与 `hl_positions` 里的数据源健康，以及终端各块的延迟 / 过期。
- 箱体卡（`range/`）：位置百分比与「价值区上方 / 内 / 下方、探出上下沿」由前端用实时价对照箱体价位现算，
  实时价不可用时退回块里生成时刻的读数；探出箱体超过 `terminal.range.overflowPct` 的部分贴边显示。
  没有箱体时显示已等待时长、前箱体与它的破位跟踪。「持续时间对比历史」的样本数不足时只写样本数，不下结论。
- 波段状态灯（`wave/`）：六个阶段只点亮当前一个，没有阶段（`phase = null`）时全部不亮，文字用数据里给的阶段说明与提示。
  助推因子 `available = false` 的画虚线框、标「不可用」并写出原因。「波段历程」抽屉按时间倒序列出已结束的阶段。
- 三级拐点（`pivots/`）：已确认拐点按确认时间倒序；未确认极值的进度条 = 已回撤 ÷ 需要的 ATR 倍数。
  疑似拐点（提前预警）见文末 P4 一节；块里没有它时只显示数据里给的说明。
- 哨兵流（`sentinels/`）分两份清单：「最近」是每侧最近 40 条，「重要（24 小时）」是近 24 小时「注意」及以上的事件，每侧最多 60 条，
  没列全时写明一共多少条；旧快照没有后一份时写「当时没有这份清单」，不写 0。类别 / 方向筛选存在本机，
  藏了类别时写明「已隐藏 N 类」并可一键恢复；筛选只影响显示，不影响提醒。
  事件的标题、明细与上下文行全部按纯文本渲染。第一次拿到数据时的事件不算「新」，之后出现的新 id 高亮
  `terminal.sentinels.highlightMs`（60 秒）。
- 提示音与浏览器通知：两个开关默认关，偏好存在本机（`localStorage`，和主题、密度同一条记录）。
  只对「注意」及以上（`terminal.sentinels.alertMinSeverity`）的新事件生效；一轮新事件最多弹
  `notifyMaxPerBatch`（3）条通知，多出来的合成一条汇总。通知权限只在点开关时由浏览器自己询问，
  打开时弹一条样例；被拒绝、浏览器不支持或实际弹不出时开关回落并说明原因。提示音用 Web Audio 现场合成（没有音频文件），
  浏览器要求页面上有过一次点击才能出声：还出不了声时，开关旁和顶栏写明「点一下页面后才能出声」。
  登录后在任何页面都提醒；开着几个标签页时只有一个出声（Web Locks，不支持的浏览器各响各的），它关掉或被冻结时由另一个接上。
  静音、回放或休眠期间的事件不补响；对账失败时不拿旧数据当基线。顶栏显示「提醒开」，点一下全部静音，再点恢复。
  几个标签页的偏好互相同步。这两个开关同时管哨兵提醒和到价提醒。
- 到价提醒（`price-alerts/`）：从现价格子或梯度图固定的明细里设，只存在本机浏览器（`cd.price_alerts.v1`），最多 20 条
  （触发过的也算），各标签页一致；每条触发一次后停用，并写明触发时刻与价格。登录后在哪个页面都有效，但只在页面打开时工作。
  价格是币安 U 本位永续的最新成交价，约每秒一条，不到一秒的插针可能看不到。断线或关掉页面期间越过的价位，
  恢复后的第一个价格会补上并注明；越过又回来的发现不了。记录里 `ms` 是行情时刻，`foundMs` 是发现时刻，
  后者用来决定别的标签页还要不要出声。
- 梯度图：已发生一侧（`past`）按事件发生时间倒序排在价位列左边，条目带方向标记与「多久之前」；
  默认只画现价 ±`view_pct`（数据里给，默认 15）内的条目，「显示全部」切到全部价位；类别开关按两侧分组。
  关掉的类别与「显示全部」存在本机（`cd.ladder.v1`），刷新后保持，并写明已隐藏几类，可一键恢复。
  兼容还没有 `time_ms / dir / view_pct` 的 ladder-1.0 数据。
- 卡片底部的小字口径都带上块里的 `rule_version`，阈值数值不在前端写死。

### BTC 终端页（P3）

- 链上服务推送七个块（`hl_positions / cex_positions / liq_est / panorama / chain_ladder / chain_sentinels`，P5 起加 `chain_sentinel_stats`），
  全部在终端页的订阅范围里。页面自上而下：KPI 条、主战区全景图、波段与箱体、梯度图 / 拐点与哨兵 / 衍生品两栏、
  链上持仓两组卡（实测在前、估算在后）、成交量结构与期权、宏观。KPI 条里「HL 清算磁力」一格自己订阅 `hl_positions`。
- 双块合并（`terminal/MarketChainPanel.tsx`）：梯度图 = `ladder` + `chain_ladder`，哨兵流 = `sentinels` + `chain_sentinels`，
  合并是两个纯函数（`ladder/mergeLadder.ts`、`sentinels/mergeSentinels.ts`）。标题栏分别写行情侧、链上侧的更新时间；
  缺一侧时照常显示另一侧并说明缺什么；只有一侧过期时说明并只压暗那一侧的梯度条目，在场的都过期才压暗整张卡。
- 梯度图：现价、桶宽与视野以行情侧为准（行情侧没有现价时不拿链上侧的顶替）；推算类条目（清算估算带、CEX 估算批次）
  用虚线框和空心色标，清单与全景图共用 `panorama/config.ts` 的 `estimateCategories`。
  类别颜色按「未发生 / 已发生」各自从头取色，与全景图一致。
  卡片底部同时写出行情侧与链上侧两个规则版本。
- 哨兵流：按 id 去重、时间降序，类别计数相加，两侧的「重要」清单也合并；两个块各自建「见过哪些」的基线，链上侧晚到时它带来的历史事件不高亮也不提醒。
  链上服务的事件不带箱体状态，合并时换成一句说明，不显示成「暂不可用」。

## 未核实项

- 中继的实时价通道在写前端时尚未实现，以下是按规格第 4 节做的假设：SSE `event: price` 的 data 与
  `GET /api/price?symbol=BTC` 的 200 响应体都是 `{symbol, price, ts_ms}`；还没有价格时返回 `503 {"error":"no_data"}`。
  只用 `pnpm dev:mock` 的假中继验证过，未与真实中继联调。

- `/api/me` 的 `expires_at` 实际是 ISO-8601 UTC 字符串（已与中继联调）；前端仍兼容毫秒、秒，`label` 允许为 null。
- 只在 Chrome 里跑过端到端；Safari、Firefox 与真机未测。
- 提醒在端到端里用浏览器真实的 Web Locks 验证过两个标签页只响一声；系统通知用的是替身，真实的授权弹窗、听感、
  电脑真实休眠与标签页真实被冻结的情形没有实测，Safari / Firefox / 移动端也没有。通知弹不出时开关自动关掉并说明原因，不影响页面。
- 端到端只用本机 Chrome（`E2E_BROWSER_CHANNEL=chrome`）跑过；Playwright 自带的 Chromium 需要先安装对应版本。
- 登录限速的 429 响应体规格未给出，前端只按状态码判断。
- `content_hash` 前端不重算校验（只当作 ETag 与变更标识使用）。

## BTC 终端页（P4）：评分、疑似拐点、哨兵体检与历史回放

接口约定见 `../docs/07-P4-实现规格.md` 第 12、13 节。终端页的订阅范围多了 `score` 与 `sentinel_stats` 两个块（P5 又加了 `chain_sentinel_stats`）。

- 评分卡（`score/`，KPI 条里的一格）：分数、分档、覆盖率与版本状态全部取自块里的字段，前端不重算分数。
  「口径与局限」抽屉把披露句放在最前面，后面是版本与训练 / 留出集结果、近 30 日曲线（纵轴固定 −100…100，缺格处断开）、
  因子表与影子版本。取不到的因子写原因，不写 0。
- 疑似拐点（`suspect/`，在三级拐点卡里）：四个模型并行显示，只数触发了几个，不合成一个总概率。
  历史精度必须和 95% 区间、样本数、基准率、样本内外一起出现；不如基准时直说；样本不足时只有样本数。
  没评估、没有数据时得分不写 0（`scoreView`）；基准率写明方向与分母。
- 哨兵徽标（`sentinel-stats/`）：按规则、方向、严重度与规则版本对上统计才显示，对不上时什么都不画
  （没有统计与样本不足是两回事）。徽标只看线上近 30 日；抽屉里线上与回放分两栏，不合并。
  行情侧与链上侧的事件分别查 `sentinel_stats` 与 `chain_sentinel_stats`，各用自己那一块的同期基准。
  抽屉由列表外的 `SentinelStatsHost` 画，只有一份：触发它的事件被挤出列表时不会跟着消失。
- 历史回放（`replay/`）：地址带 `?at=<UTC 毫秒>` 就是回放，能收藏、能转发，浏览器后退即退出。
  `ReplayProvider` 在路由之内、会话之外把数据服务整个换掉，卡片不知道自己在回放。
  - 显示的是当时页面上的内容，不是按当前规则重算；时钟也换成那个时刻，数据年龄按当时算。
  - 卡片标题与价格上的时刻是内容真正生成的时刻，延迟 / 过期按中继最后一次收到它的时刻判断（块状态里的 `confirmedMs`，
    取用走 `confirmedMsOf`）。7 天以前的快照每 5 分钟只留一份，内容会比正在看的时刻早几分钟，横幅会说明是哪些块、早到什么时候。
  - 当时没有快照的块逐一写明，不拿别的时刻的内容顶替；「快照明细」列出每个块实际用的是哪一份。
  - 连点「前一格 / 后一格」与拖动滑块都是停手 250 毫秒后才读取；看过的时刻、以及推得出仍是同一份快照的时刻不再请求
    （`data/snapshotCache.ts`，每块留 24 份）。可回看的范围每 5 分钟重读一次，因为最早的时刻一直在往后推。
  - 回放期间不发实时接口的请求，也没有提示音与浏览器通知：两个开关停用并写明原因，用户存下的偏好不变。
    到价提醒也停用；回到实时后，期间越过的价位会补上并注明。
  - 横幅时间统一用北京时间；本机不在这个时区时，横幅另外写出对应的本机时刻（卡片内的时刻按本机时区）。

未核实：

- 只用契约样例与真实中继联调过，没有接过行情服务实际发布的 `score / sentinel_stats` 块。
- 端到端只在本机 Chrome 里跑过；Playwright 自带的 Chromium、Safari、Firefox 与真机未测。
