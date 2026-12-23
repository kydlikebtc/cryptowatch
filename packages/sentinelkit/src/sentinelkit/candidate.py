"""候选事件：规则的产出、引擎的输入。"""

from __future__ import annotations

from dataclasses import dataclass

from contract import Dir3, Severity

__all__ = ["Candidate"]


@dataclass(frozen=True, slots=True)
class Candidate:
    """规则产出的候选事件（还没去重 / 限量）。

    Attributes:
        rule_id: 产出它的规则，必须等于所属 `RuleSpec.rule_id`。
        dir: 1 偏多 / 向上，-1 偏空 / 向下，0 无方向。
        severity: 严重度；一般取 `rule_cfg.severity`，规则可按情形升降（在规则文档里写明）。
        title: 标题，一行，不含换行。
        lines: 要点行，每行一句、不含换行；数字按 `sentinelkit.texts` 的写法。
        kv: 明细键值，都是已格式化的字符串。
        dedup_key: 去重键，格式见各规则文档（以 `"{rule_id}:"` 开头）。同一件事在任何一轮
            都必须产出相同的键——规则在条件持续成立的每一轮都可以重复出候选，由引擎按键去重。
        price: 事件关联的现价；没有为 None。
    """

    rule_id: str
    dir: Dir3
    severity: Severity
    title: str
    lines: tuple[str, ...]
    kv: tuple[tuple[str, str], ...]
    dedup_key: str
    price: float | None = None
