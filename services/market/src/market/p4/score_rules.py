"""一版评分规则与它绑定的因子集（P4 规格 5.4）。

线上与影子可以绑定不同版本的因子集：规则文件里写着 `factor_set_version`，各按各的加载。面板只算一套
（`panel_job.PANEL_FACTOR_SET`），所以启动时要核对：评分绑定的每个因子，面板都在用同一版本、同一套算法
算着。对不上时不能勉强打分——同名同版本却是两种算法，分数会悄悄变掉。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from market.p4.panel_job import row_of
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorSpec, FactorValue, load_factor_set_version
from quant.rules import ensure, read_rules
from quant.scorer.model import LoadedScorer, load_scorer, scorer_filename

__all__ = ["BoundScorer", "check_panel", "load_bound", "needed_factors"]

_VALUE_FIELDS: Final = ("fn", "params", "norm", "enabled", "raw_unit", "categories")
"""决定取值的字段。级别、能否回灌、说明文字换版时可以变，不影响已经落库的数。"""


def needed_factors(scorer: LoadedScorer) -> frozenset[str]:
    """打分真正用得到的因子：权重大于 0 的，加上拥挤提示要看的那一个。"""
    rules = scorer.rules
    return frozenset({w.factor for w in rules.weights if w.weight > 0} | {rules.conflict.factor})


@dataclass(frozen=True, slots=True)
class BoundScorer:
    """评分规则 + 它绑定的因子集。"""

    scorer: LoadedScorer
    factors: FactorSet

    @property
    def version(self) -> str:
        """评分版本名。"""
        return self.scorer.rules.scorer_version

    def full_row(self, symbol: str, ts_ms: int, found: tuple[FactorValue, ...]) -> PanelRow | None:
        """绑定的整套因子都落了库才有。"""
        return row_of(symbol, ts_ms, found, self.factors)

    def scoring_row(
        self, symbol: str, ts_ms: int, found: tuple[FactorValue, ...]
    ) -> PanelRow | None:
        """只要求打分用得到的因子：换因子集之前落库的格没有新因子，不妨碍不看它们的规则。"""
        return row_of(symbol, ts_ms, found, self.factors, needed=needed_factors(self.scorer))


def load_bound(
    version: str, *, scorer_dir: Path | None = None, factors_dir: Path | None = None
) -> BoundScorer:
    """按版本名读评分规则，再按它写明的 `factor_set_version` 读因子集；目录为 None 用包内文件。

    Raises:
        RulesError: 有一份读不到、内容有误，或版本名对不上。
    """
    filename = scorer_filename(version)
    path = None if scorer_dir is None else scorer_dir / filename
    bound_to = str(read_rules(filename, path).get("factor_set_version"))
    factors = load_factor_set_version(bound_to, rules_dir=factors_dir)
    return BoundScorer(load_scorer(version, factors, rules_dir=scorer_dir), factors)


def _same_values(ours: FactorSpec, panel: FactorSpec) -> bool:
    return all(getattr(ours, name) == getattr(panel, name) for name in _VALUE_FIELDS)


def check_panel(bound: BoundScorer, panel: FactorSet) -> None:
    """评分绑定的每个因子，面板都要有同一版本、同一套算法的。

    Raises:
        RulesError: 面板里没有、版本不同，或同一版本两份文件写的算法不同。
    """
    specs = panel.by_id()
    problems: list[str] = []
    for ours in bound.factors.factors:
        found = specs.get(ours.id)
        if found is None or found.version != ours.version:
            problems.append(
                f"面板（{panel.factor_set_version}）不算 {ours.id} 第 {ours.version} 版"
            )
        elif not _same_values(ours, found):
            problems.append(f"{ours.id} 第 {ours.version} 版在两套因子集里算法不同")
    ensure(problems, name=scorer_filename(bound.version))
