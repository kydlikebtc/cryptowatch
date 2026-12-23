"""哨兵引擎（P2 规格第 4 节）。

types.py     Snapshot / Candidate / RuleCfg / EngineCfg
registry.py  规则协议与注册表
rules/       各类规则（纯函数）：类别模块只做注册，每条规则的实现各占一个模块
engine.py    引擎核心（纯函数）：求值、去重、冷却、限量、事件流区块
context.py   上下文行（事件发生时的 4H 结构状态）
texts.py     文案约定、枚举的中文名与数字格式化
"""
