"""长历史采集器（P4 规格 2.4）：每个来源一个模块，实现 `collectors.base.HistorySource`。

纪律（每个模块都要做到）：
- 限额写成模块常量并注明官方文档出处；文档查不到的登记进「未核实项」，按每秒 2 次跑。
- 实际速率 = 限额 × `Settings.backfill_rate_share`；Hyperliquid 另有每分钟 100 权重的硬上限。
- 收到 429 或封禁类状态码立即停掉该来源并抛 `BackfillError`，不自动重试到解封。
- 只用公开只读接口，不带任何凭据；持仓量一律换算成单边、base 币计。
"""
