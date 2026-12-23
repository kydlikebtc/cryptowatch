"""运行时：调度、组装、发布、实时价推送、命令行入口（run / once / replay / backfill）。

只做编排：采集器取数 → `Store` 落库 → 从 `Store` 读窗口 → 调 `market.calc` 的纯函数 →
`contract.build_envelope` → `publish.Publisher`。业务计算一律不写在这里。
"""
