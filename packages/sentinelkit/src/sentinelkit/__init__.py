"""哨兵引擎核心与推送（各服务共用；对快照类型参数化，不依赖任何一个服务）。

candidate.py   Candidate：规则产出的候选事件
config.py      规则文件的模型：EngineCfg / RuleCfg / EngineLimits / NotifyRules / ChannelCfg
rulefile.py    规则文件的解析与语义校验
registry.py    规则协议、RuleSpec 与 Registry（对快照类型、数据种类参数化）
engine.py      引擎核心（纯函数）：求值、去重、冷却、限量
block.py       事件流区块（纯函数）
texts.py       数字格式化与方向词
delivery.py    投递记录 Delivery 与存储窄协议 DeliveryStore
notify/        推送：渠道、排版、重试、调度器、自检（见 `sentinelkit.notify`）
rulemodel.py   规则模型基类与取值约束
reexport.py    以别的包的公开路径再导出本包的类

一轮的用法（快照类型与数据种类由服务自己定）::

    registry = Registry([RuleSpec("my_rule", "market", frozenset({"hl"}), frozenset(), my_rule)])
    cfg = parse_engine_cfg(raw_json, registry.required_params)
    candidates = evaluate_rules(snap, prev, cfg, registry, ts_ms=now_ms, available=kinds)
    events = run(candidates, recent_events, now_ms, cfg, registry, context=None)
    block = build_sentinels_block([*recent_events, *events], now_ms, cfg)
"""

from sentinelkit.block import build_sentinels_block, sort_events
from sentinelkit.candidate import Candidate
from sentinelkit.config import (
    CHANNEL_NAMES,
    ChannelCfg,
    ChannelName,
    EngineCfg,
    EngineLimits,
    NotifyRules,
    RuleCfg,
)
from sentinelkit.delivery import Delivery, DeliveryStatus, DeliveryStore
from sentinelkit.engine import evaluate_rules, run
from sentinelkit.registry import Evaluate, Registry, RegistryError, RuleSpec
from sentinelkit.rulefile import RuleFileError, engine_cfg_problems, parse_engine_cfg
from sentinelkit.rulemodel import RuleModel

__all__ = [
    "CHANNEL_NAMES",
    "Candidate",
    "ChannelCfg",
    "ChannelName",
    "Delivery",
    "DeliveryStatus",
    "DeliveryStore",
    "EngineCfg",
    "EngineLimits",
    "Evaluate",
    "NotifyRules",
    "Registry",
    "RegistryError",
    "RuleCfg",
    "RuleFileError",
    "RuleModel",
    "RuleSpec",
    "build_sentinels_block",
    "engine_cfg_problems",
    "evaluate_rules",
    "parse_engine_cfg",
    "run",
    "sort_events",
]
