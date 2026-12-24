"""类别因子一族（P4 规格 4.4）：四象限、价值区位置、波段阶段、破位状态等，单独做多重检验。

它们没有标准化值，也不进定权候选；和定权候选放进同一族只会抬高那边的门槛，所以另立一族。
两种检验的算法同源（见 `research.study._inference`），p 可以放在一起校正：

- 评分规则里有分值映射的：用映射后的分值做秩相关，量纲与数值因子的 IC 一致；
- 没有映射的：逐类检验「这一类之后的平均收益 − 全部格的平均收益」。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from common.logging import get_logger
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorSpec
from quant.labels import Label
from quant.rules import RulesError
from quant.scorer.model import load_scorer
from quant.stats.fdr import bh_adjusted
from research.errors import StudyError
from research.study._fit_rules import fit_rules
from research.study._inference import group_test, ic_test
from research.study._rules import StudyRules

__all__ = [
    "CategoryMaps",
    "CategoryTest",
    "category_family",
    "category_maps",
    "family_body",
    "mapped_norms",
]

_log = get_logger(__name__)
CategoryMaps = Mapping[str, Mapping[str, float]]
"""因子 → 类别 → 分值。"""


@dataclass(frozen=True, slots=True)
class CategoryTest:
    """类别因子的一个检验。

    Attributes:
        method: "mapped_ic" 用映射分值做秩相关；"mean_diff" 一类一个均值差。
        category: 被检验的类别（合并后的写法）；`mapped_ic` 是整个因子一起检验，为 None。
        n / n_eff: `mapped_ic` 是全部配对格；`mean_diff` 是这一类的格数与两边较小的有效样本数。
        ic: 映射分值与未来收益的秩相关；`mean_diff` 为 None。
        mean_ret_pct / edge_pct: 这一类之后的平均收益、与全部格平均收益之差，%；
            `mapped_ic` 为 None。
        t_adj / p / q: 不够样本为 None；q 是整个类别族一起校正后的。
    """

    factor_id: str
    window_h: int
    method: Literal["mapped_ic", "mean_diff"]
    category: str | None
    n: int
    n_eff: float
    ic: float | None
    mean_ret_pct: float | None
    edge_pct: float | None
    t_adj: float | None
    p: float | None
    q: float | None = None
    fdr_pass: bool = False


def category_maps(factors: FactorSet) -> CategoryMaps:
    """评分规则里登记的分值映射，取自绑定这版因子集的底稿。

    Raises:
        StudyError: 底稿读不到或与因子集对不上。
    """
    version = fit_rules().base_for(factors.factor_set_version)
    try:
        weights = load_scorer(version, factors).rules.weights
    except RulesError as exc:
        raise StudyError(f"读不到 {version} 的类别映射: {exc}") from exc
    return {item.factor: item.cat_map for item in weights if item.cat_map is not None}


def _categories(factor_id: str, rows: Iterable[PanelRow]) -> dict[int, str]:
    found: dict[int, str] = {}
    for row in rows:
        value = row.get(factor_id) if row.official else None
        if value is not None and value.cat is not None:
            found[row.ts_ms] = value.cat
    return found


def mapped_norms(
    factor_id: str, rows: Iterable[PanelRow], scores: Mapping[str, float]
) -> dict[int, float]:
    """映射后的分值，写法与数值因子的标准化值相同；取不到类别的格不在里面。"""
    return {ts_ms: scores[cat] for ts_ms, cat in _categories(factor_id, rows).items()}


def _mapped(
    factor_id: str, norms: Mapping[int, float], labels: Mapping[int, Label], window_h: int,
    rules: StudyRules,
) -> CategoryTest:  # fmt: skip
    times = [ts_ms for ts_ms in norms if ts_ms in labels]
    found = ic_test([norms[t] for t in times], [labels[t].ret_pct for t in times], window_h,
                    min_n_eff=rules.min_n_eff_test)  # fmt: skip
    return CategoryTest(factor_id, window_h, "mapped_ic", None, len(times), found.n_eff, found.ic,
                        None, None, found.t_adj, found.p)  # fmt: skip


def _by_category(
    spec: FactorSpec, cats: Mapping[int, str], labels: Mapping[int, Label], window_h: int,
    rules: StudyRules,
) -> list[CategoryTest]:  # fmt: skip
    times = [ts_ms for ts_ms in cats if ts_ms in labels]
    names = [rules.category.label(spec.id, cats[ts_ms]) for ts_ms in times]
    rets = [labels[ts_ms].ret_pct for ts_ms in times]
    order = dict.fromkeys(rules.category.label(spec.id, text) for text in spec.categories)
    present, tests = set(names), list[CategoryTest]()
    for name in (name for name in order if name in present):
        got = group_test([item == name for item in names], rets, window_h,
                         min_n_eff=rules.min_n_eff_test)  # fmt: skip
        tests.append(CategoryTest(spec.id, window_h, "mean_diff", name, got.n, got.n_eff, None,
                                  got.mean, got.edge, got.t_adj, got.p))  # fmt: skip
    return tests


def category_family(
    rows: Sequence[PanelRow],
    labels: Mapping[int, Mapping[int, Label]],
    factors: FactorSet,
    maps: CategoryMaps,
    rules: StudyRules,
) -> tuple[CategoryTest, ...]:
    """全部类别因子 × 窗口的检验，自成一族做 BH；样本里一次都没出现过的类别不列。"""
    found: list[CategoryTest] = []
    for spec in (spec for spec in factors.factors if spec.categories):
        cats = _categories(spec.id, rows)
        for window_h, cells in labels.items():
            if spec.id in maps:
                norms = mapped_norms(spec.id, rows, maps[spec.id])
                found.append(_mapped(spec.id, norms, cells, window_h, rules))
            else:
                found.extend(_by_category(spec, cats, cells, window_h, rules))
    p_values = {i: test.p for i, test in enumerate(found) if test.p is not None}
    adjusted = dict(zip(p_values, bh_adjusted(tuple(p_values.values())), strict=True))
    judged = tuple(
        replace(test, q=adjusted[i], fdr_pass=adjusted[i] <= rules.fdr_q) if i in adjusted else test
        for i, test in enumerate(found)
    )
    _log.info("category_family_tested", tests=len(judged), tested=len(adjusted),
              passed=sum(test.fdr_pass for test in judged))  # fmt: skip
    return judged


def family_body(tests: Sequence[CategoryTest], rules: StudyRules) -> dict[str, Any]:
    """报告里的一节；没检验的也列出来，p 为 null，不写 0。"""
    return {
        "rule": rules.category.rule,
        "n_hypotheses": sum(test.p is not None for test in tests),
        "n_passed": sum(test.fdr_pass for test in tests),
        "tests": [asdict(test) for test in tests],
    }
