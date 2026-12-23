"""BTC 主终端行情服务：采集、计算、存储、发布与实时价推送（P1 规格）。

分层（依赖只能自上而下）::

    runtime/     调度、组装、发布、实时价推送、__main__
    calc/        纯函数计算器：domain 类型的序列 → contract 模型
    collectors/  各场所采集器（REST + WS），实现 ports 里的 Protocol
    storage/     SQLAlchemy + SQLite，实现 ports.Store
    rules/       自定基线规则表（JSON，带 rule_version）
    ports.py     采集器与存储的 Protocol
    domain.py    领域类型（frozen dataclass）
    config.py    环境变量

本服务不许 import `squeeze` 或 `relay`；通用网络组件在 `netkit`，发布器在 `publish`。
"""
