"""纯函数计算器：输入是 `market.domain` 类型的序列与规则，输出是 `contract` 模型。

本包的函数签名在地基阶段定稿：计算器实现方**只填函数体**（可以在各自模块里加私有辅助函数），
运行时实现方**只调用**这里列出的公开函数。所有计算器：

- 不碰网络、数据库、时钟（当前时刻由 `now_ms` 传入），不改入参；
- 输入序列默认按时间升序、只含已收盘的条；窗口由调用方按下表从 `Store` 取好；
- 缺输入、窗口不完整时输出 null（或 None），**不许用残缺窗口冒充，也不许补 0**；
- 阈值一律取自 `MarketRules`，不许写死。

| 模块        | 公开函数                                   | 输出（contract）              | 规格 |
|-------------|--------------------------------------------|-------------------------------|------|
| `kpi`       | `wilder_atr`、`maxpain_pull`、`build_market_block` | `MarketBlock`        | 3.1 |
| `funding`   | `funding_rows`                             | 4 行 `FundingRow`             | 3.2 |
| `oi`        | `oi_rows`                                  | 6 行 `OiRow`（含 total）      | 3.2 |
| `spot`      | `spot_rows`                                | 2 行 `SpotRow`                | 3.2 |
| `flow`      | `flow_windows`                             | 3 行 `FlowWindow`             | P5   |
| `basis`     | `basis_info`                               | `BasisInfo`                   | 3.2 |
| `vp`        | `vp_levels`、`build_structure_block`       | `VpLevels`、`StructureBlock`  | 3.3 |
| `options`   | `black76_gamma`、`black76_delta`、`build_options_block` | `OptionsBlock` | 3.4 |
| `ladder`    | `build_ladder_block`                       | `LadderBlock`                 | 3.5 |
| `macro`     | `build_macro_block`                        | `MacroBlock`                  | 3.6 |

P2 结构引擎（规格 `docs/05` 第 3 节；规则取自 `StructureRules`，状态类型见 `market.calc.states`，
上下文类型见 `market.calc.types_p2`）。
形态都是 `step(state, bars, [ctx,] rules) -> (新状态, 输出)`：
`bars` 是该周期**全部可用**的已收盘聚合条（`_bars.aggregate_bars` 的输出，升序），计算器只处理
`open_ms > state.cursor_ms` 的条，更早的只用来算基线，所以重复调用是幂等的。

| 模块 | 公开函数 | 输出 | 规格 |
|------|----------|------|------|
| `_bars` | `aggregate_bars`、`closed_until`、`atr_step` 等 | `BarAgg`、`AtrState` | 2 |
| `_levels` | `breakout_levels`、`vol_tag` | 破位确认位 / 目标位 / 量能档 | 3.2 |
| `range` | `init_state`、`step`、`rebuild`、`attach_profile` | `RangeInfo` | 3.1 |
| `breakout` | `init_state`、`step`、`to_contract` | `Breakout` | 3.2 |
| `wave` | `init_state`、`step`、`build_boosters` | `WaveInfo`、`Booster` | 3.3 |
| `structure` | `init_states`、`advance`（逐根驱动上面三个） | `BoxOutput` | 3.1–3.3 |
| `pivots` | `init_state`、`step`、`rebuild`、`build_pivots_block` | `PivotsBlock` | 3.4 |
| `divergence` | `init_state`、`step`、`rebuild` | `Divergence` 序列 | 3.5 |
| `traps` | `init_state`、`step`、`rebuild` | `Trap` 序列 | 3.6 |
| `ladder_p2` | `p2_items` | `P2Items`（梯度图 1.1 增量） | 5 |
| `state_codec` | `dump_state`、`load_state`、`state_key` | 状态 JSON / 落库键 | — |

箱体 / 破位 / 波段三者有先后依赖，**一律通过 `structure.advance` 推进**（线上与回放同一条路径）。

`derivatives` 块没有单独的组装函数：运行时直接
`DerivativesBlock(funding=funding_rows(...), oi=oi_rows(...), spot=spot_rows(...),
basis=basis_info(...), rule_version=rules.rule_version, flow_windows=flow_windows(...))`。

输入的打包类型（每个计算器一个 frozen dataclass，字段的窗口与排序约定写在类型上）见
`market.calc.types`。运行时取数窗口（都以 `now_ms` 为右端点）：

- KPI：币安永续 1h / 4h K 线各 ≥ `atr_period + 1` 根、日线 ≥ `ma_period` 根；24h 前的 1m 收盘价。
- 费率：每所近 24h（加容差）的 `FundingSnap` / `OiSnap` / `PriceSnap`。
- OI：每所近 25h 的 `OiSnap`，以及该所永续近 25h 的 `Bar1m`（价与 CVD）。
- 现货：近 72h 的 `Bar1m`、近 `base_long_days + 1` 天的 `FlowHour`、最近两份 `BookSnap`。
- 同窗口净流：上面两项已读出的币安永续与币安现货 `Bar1m`，不另取。
- 基差：主场所永续与现货近 `stats_days` 天按 `series_step_min` 抽样的 `ClosePoint`，
  以及各所最新 `PriceSnap`。
- 结构：三所永续从「回看最远的周期起点」到现在的 `Bar1m`（实现方可自行缓存已完结周期）。
- 期权：最新 `OptionChain` 与 `DvolPoint`。
"""
