"""规则注册表（P2 规格 4.2 / 4.3；地基阶段定稿）。

一条规则 = 一个 `RuleSpec`：标识、类别、依赖的数据种类、必需的阈值键、以及纯函数
`evaluate(snapshot, prev_snapshot, rule_cfg) -> list[Candidate]`。协议、注册信息与规则集合的实现在
`sentinelkit.registry`（对快照类型与数据种类参数化），本模块把它们定在 market 的 `Snapshot` 与
`DataKind` 上，并负责汇总本服务的规则模块。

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
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final, Protocol, cast

from market.sentinel.types import RULE_IDS, Candidate, DataKind, RuleCfg, Snapshot
from sentinelkit import registry as kit
from sentinelkit.reexport import rehome
from sentinelkit.registry import RegistryError

__all__ = [
    "RULE_MODULES",
    "Evaluate",
    "Registry",
    "RegistryError",
    "RuleSpec",
    "default_registry",
]

rehome(__name__, RegistryError)

RULE_MODULES: Final[tuple[str, ...]] = (
    "structure", "market", "derivatives", "positioning", "options", "system",
)  # fmt: skip
"""`market.sentinel.rules` 下的规则模块，与事件类别一一对应。"""


class Evaluate(kit.Evaluate[Snapshot], Protocol):
    """规则函数的协议。"""


@dataclass(frozen=True, slots=True)
class RuleSpec(kit.RuleSpec[Snapshot, DataKind]):
    """一条规则的注册信息：快照为 market 的 `Snapshot`，数据种类为 `DataKind`。

    各字段的含义见 `sentinelkit.registry.RuleSpec`；`rule_id` 是 `types.RULE_IDS` 之一。
    `snapshot.available` 不包含 `needs` 的全部种类时引擎跳过这条规则（历史回放里没有经济日历、
    数据源健康等历史，也可能有几段缺基差、强平或期权：那时靠它们的规则自动跳过，并列进汇总）。
    """

    needs: frozenset[DataKind]
    evaluate: Callable[[Snapshot, Snapshot | None, RuleCfg], list[Candidate]]


class Registry(kit.Registry[Snapshot, DataKind]):
    """不可变的规则集合，按注册顺序迭代；成员都是 market 的 `RuleSpec`。

    行为全部在基类里。这里只把签名收窄到 market 的类型——构造时收的就是 market 的 `RuleSpec`，
    所以取出来的也是。
    """

    def __init__(self, specs: Iterable[RuleSpec]) -> None:
        """
        Raises:
            RegistryError: 规则标识重复。
        """
        super().__init__(specs)

    @property
    def specs(self) -> tuple[RuleSpec, ...]:
        """全部规则，按注册顺序。"""
        return cast("tuple[RuleSpec, ...]", super().specs)

    @property
    def rule_ids(self) -> tuple[str, ...]:
        """全部规则标识，按注册顺序。"""
        return super().rule_ids

    def get(self, rule_id: str) -> RuleSpec:
        """按标识取规则。

        Raises:
            RegistryError: 没有这条规则。
        """
        return cast("RuleSpec", super().get(rule_id))

    def runnable(self, available: frozenset[DataKind]) -> tuple[RuleSpec, ...]:
        """数据种类齐全、本轮可以求值的规则。"""
        return cast("tuple[RuleSpec, ...]", super().runnable(available))

    def skipped(self, available: frozenset[DataKind]) -> tuple[str, ...]:
        """因缺数据种类而跳过的规则标识（回放汇总用）。"""
        return super().skipped(available)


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
