"""规则注册表（P2 规格 4.2 / 4.3；地基阶段定稿）。

一条规则 = 一个 `RuleSpec`：标识、类别、依赖的数据种类、必需的阈值键、以及纯函数
`evaluate(snapshot, prev_snapshot, rule_cfg) -> list[Candidate]`。

规则实现放在 `market.sentinel.rules.<模块>` 里，每个模块导出 `RULES: tuple[RuleSpec, ...]`；
`default_registry()` 按 `RULE_MODULES` 的顺序汇总。规则函数的约定：

- 纯函数：只读两个快照与自己的配置；不碰时钟（时刻取 `snapshot.ts_ms`）、网络、库，不改入参。
- `prev_snapshot` 为 None（进程刚启动 / 回放第一步）时，凡是靠「由无到有」「状态变化」触发的
  规则一律不出候选——避免重启时把存量状态当成新事件；靠 dedup_key 自带时刻的规则不受影响。
- 条件持续成立的每一轮都可以重复出候选；`dedup_key` 必须稳定，去重交给引擎。
- 缺输入（快照里对应字段为 None / 空、基线不足）时返回空列表，不抛异常、不猜。
- 文案中文、自写，按 `market.sentinel.texts` 的约定。
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Protocol

from contract import SentinelCat
from market.sentinel.types import RULE_IDS, Candidate, DataKind, RuleCfg, Snapshot

__all__ = [
    "RULE_MODULES",
    "Evaluate",
    "Registry",
    "RegistryError",
    "RuleSpec",
    "default_registry",
]

RULE_MODULES: Final[tuple[str, ...]] = (
    "structure", "market", "derivatives", "positioning", "options", "system",
)  # fmt: skip
"""`market.sentinel.rules` 下的规则模块，与事件类别一一对应。"""


class RegistryError(Exception):
    """规则注册有误：标识重复、规则缺失、模块没有导出 `RULES`。"""


class Evaluate(Protocol):
    """规则函数的协议。"""

    def __call__(
        self, snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
    ) -> list[Candidate]:
        """对比本轮与上一轮快照，返回候选事件（没有则为空列表）。"""
        ...


@dataclass(frozen=True, slots=True)
class RuleSpec:
    """一条规则的注册信息。

    Attributes:
        rule_id: 规则标识（`types.RULE_IDS` 之一）；候选的 `rule_id` 与 `dedup_key` 前缀都用它。
        cat: 事件类别。
        needs: 依赖的数据种类；`snapshot.available` 不包含其全部时引擎跳过这条规则
            （历史回放里没有强平 / 期权等历史的规则因此自动跳过，并列进汇总）。
        params: `rule_cfg.params` 里必需的键；规则文件加载时校验。
        evaluate: 规则函数。
    """

    rule_id: str
    cat: SentinelCat
    needs: frozenset[DataKind]
    params: frozenset[str]
    evaluate: Callable[[Snapshot, Snapshot | None, RuleCfg], list[Candidate]]


class Registry:
    """不可变的规则集合，按注册顺序迭代。"""

    def __init__(self, specs: Iterable[RuleSpec]) -> None:
        """
        Raises:
            RegistryError: 规则标识重复。
        """
        ordered: dict[str, RuleSpec] = {}
        for spec in specs:
            if spec.rule_id in ordered:
                raise RegistryError(f"规则标识重复: {spec.rule_id}")
            ordered[spec.rule_id] = spec
        self._specs: Mapping[str, RuleSpec] = MappingProxyType(ordered)

    @property
    def specs(self) -> tuple[RuleSpec, ...]:
        """全部规则，按注册顺序。"""
        return tuple(self._specs.values())

    @property
    def rule_ids(self) -> tuple[str, ...]:
        """全部规则标识，按注册顺序。"""
        return tuple(self._specs)

    def get(self, rule_id: str) -> RuleSpec:
        """按标识取规则。

        Raises:
            RegistryError: 没有这条规则。
        """
        spec = self._specs.get(rule_id)
        if spec is None:
            raise RegistryError(f"未注册的规则: {rule_id}")
        return spec

    def runnable(self, available: frozenset[DataKind]) -> tuple[RuleSpec, ...]:
        """数据种类齐全、本轮可以求值的规则。"""
        return tuple(spec for spec in self._specs.values() if spec.needs <= available)

    def skipped(self, available: frozenset[DataKind]) -> tuple[str, ...]:
        """因缺数据种类而跳过的规则标识（回放汇总用）。"""
        return tuple(s.rule_id for s in self._specs.values() if not s.needs <= available)


def _module_rules(name: str) -> tuple[RuleSpec, ...]:
    module = importlib.import_module(f"market.sentinel.rules.{name}")
    rules = getattr(module, "RULES", None)
    if not isinstance(rules, tuple) or not all(isinstance(r, RuleSpec) for r in rules):
        raise RegistryError(f"market.sentinel.rules.{name} 必须导出 RULES: tuple[RuleSpec, ...]")
    return rules


def default_registry() -> Registry:
    """汇总 `RULE_MODULES` 里的全部规则，并核对恰好覆盖 `RULE_IDS`。

    Raises:
        RegistryError: 模块没有导出 `RULES`、标识重复、或与 `RULE_IDS` 不一致。
    """
    registry = Registry(spec for name in RULE_MODULES for spec in _module_rules(name))
    if set(registry.rule_ids) != set(RULE_IDS):
        missing = sorted(set(RULE_IDS) - set(registry.rule_ids))
        extra = sorted(set(registry.rule_ids) - set(RULE_IDS))
        raise RegistryError(f"注册的规则与 RULE_IDS 不一致: 缺 {missing}，多 {extra}")
    return registry
