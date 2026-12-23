"""规则注册表：规则协议、注册信息与不可变的规则集合（对快照类型与数据种类参数化）。

一条规则 = 一个 `RuleSpec`：标识、类别、依赖的数据种类、必需的阈值键、以及纯函数
`evaluate(snapshot, prev_snapshot, rule_cfg) -> list[Candidate]`。快照用什么类型由各服务自己定，
引擎只负责把它原样递给规则，不读它的任何字段。

规则函数的约定：

- 纯函数：只读两个快照与自己的配置；不碰时钟（时刻取自快照）、网络、库，不改入参。
- `prev_snapshot` 为 None（进程刚启动 / 回放第一步）时，凡是靠「由无到有」「状态变化」触发的
  规则一律不出候选——避免重启时把存量状态当成新事件；靠 dedup_key 自带时刻的规则不受影响。
- 条件持续成立的每一轮都可以重复出候选；`dedup_key` 必须稳定，去重交给引擎。
- 缺输入（快照里对应字段为 None / 空、基线不足）时返回空列表，不抛异常、不猜。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from contract import SentinelCat
from sentinelkit.candidate import Candidate
from sentinelkit.config import RuleCfg

__all__ = ["Evaluate", "Registry", "RegistryError", "RuleSpec"]


class RegistryError(Exception):
    """规则注册有误：标识重复、规则缺失、模块没有按约定导出规则。"""


class Evaluate[SnapT](Protocol):
    """规则函数的协议。"""

    def __call__(
        self, snapshot: SnapT, prev_snapshot: SnapT | None, rule_cfg: RuleCfg
    ) -> list[Candidate]:
        """对比本轮与上一轮快照，返回候选事件（没有则为空列表）。"""
        ...


@dataclass(frozen=True, slots=True)
class RuleSpec[SnapT, KindT: str]:
    """一条规则的注册信息。`SnapT` 是快照类型，`KindT` 是数据种类的字面量类型。

    Attributes:
        rule_id: 规则标识；候选的 `rule_id` 与 `dedup_key` 前缀都用它。
        cat: 事件类别。
        needs: 依赖的数据种类；本轮具备的种类不包含其全部时引擎跳过这条规则。
        params: `rule_cfg.params` 里必需的键；规则文件加载时校验。
        evaluate: 规则函数。
    """

    rule_id: str
    cat: SentinelCat
    needs: frozenset[KindT]
    params: frozenset[str]
    evaluate: Callable[[SnapT, SnapT | None, RuleCfg], list[Candidate]]


class Registry[SnapT, KindT: str]:
    """不可变的规则集合，按注册顺序迭代。"""

    def __init__(self, specs: Iterable[RuleSpec[SnapT, KindT]]) -> None:
        """
        Raises:
            RegistryError: 规则标识重复。
        """
        ordered: dict[str, RuleSpec[SnapT, KindT]] = {}
        for spec in specs:
            if spec.rule_id in ordered:
                raise RegistryError(f"规则标识重复: {spec.rule_id}")
            ordered[spec.rule_id] = spec
        self._specs: Mapping[str, RuleSpec[SnapT, KindT]] = MappingProxyType(ordered)

    @property
    def specs(self) -> tuple[RuleSpec[SnapT, KindT], ...]:
        """全部规则，按注册顺序。"""
        return tuple(self._specs.values())

    @property
    def rule_ids(self) -> tuple[str, ...]:
        """全部规则标识，按注册顺序。"""
        return tuple(self._specs)

    @property
    def required_params(self) -> Mapping[str, frozenset[str]]:
        """规则标识 → 必需的阈值键（交给 `rulefile.parse_engine_cfg` 核对规则文件）。"""
        return MappingProxyType({spec.rule_id: spec.params for spec in self._specs.values()})

    def get(self, rule_id: str) -> RuleSpec[SnapT, KindT]:
        """按标识取规则。

        Raises:
            RegistryError: 没有这条规则。
        """
        spec = self._specs.get(rule_id)
        if spec is None:
            raise RegistryError(f"未注册的规则: {rule_id}")
        return spec

    def runnable(self, available: frozenset[KindT]) -> tuple[RuleSpec[SnapT, KindT], ...]:
        """数据种类齐全、本轮可以求值的规则。"""
        return tuple(spec for spec in self._specs.values() if spec.needs <= available)

    def skipped(self, available: frozenset[KindT]) -> tuple[str, ...]:
        """因缺数据种类而跳过的规则标识（日志与回放汇总用）。"""
        return tuple(s.rule_id for s in self._specs.values() if not s.needs <= available)
