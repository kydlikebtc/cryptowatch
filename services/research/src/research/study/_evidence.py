"""证据文件的计算：各族分别检验、数各折方向、按登记过的判法下结论（P4 规格 5.3）。

只算不读写。判法与分族写在 `study_v2.json` 的 `evidence`，这里照做；A 级数值因子一族与定权是同一批
假设、同一个检验函数，所以「是否过多重检验」与定权报告一致。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from quant.evidence import EvidenceVerdict, EvidenceWindow, FactorEvidence
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet
from quant.labels import Label
from quant.scorer.model import LoadedScorer
from quant.stats.fdr import bh_adjusted
from quant.stats.rank import spearman
from research.study._category import CategoryMaps, category_family, mapped_norms
from research.study._factor_stats import norms_of, pair_up
from research.study._inference import IcTest, ic_test
from research.study._rules import StudyRules
from research.study.splits import Fold

__all__ = [
    "CATEGORY_FAMILY",
    "CORE_FAMILY",
    "OTHER_FAMILY",
    "Series",
    "Tested",
    "factor_series",
    "judge",
    "mapped_tests",
    "score_series",
    "signs_of",
    "test_family",
]

CORE_FAMILY: Final = "core"
OTHER_FAMILY: Final = "other"
CATEGORY_FAMILY: Final = "category"
Series = Mapping[int, float]
"""格 → 标准化值（或映射分值、总分）。"""


@dataclass(frozen=True, slots=True)
class Tested:
    """一条序列在一个窗口上的检验。

    Attributes:
        name: 因子 id 或评分版本。
        family: 在哪一族里做的多重检验。
        same_sign / folds: 与整体 IC 同号的折数、样本足够的折数。
        q: 族内 BH 之后的 q；没检验为 None。
    """

    name: str
    family: str
    window_h: int
    result: IcTest
    same_sign: int
    folds: int
    q: float | None = None

    def window(self, fdr_q: float) -> EvidenceWindow | None:
        """证据文件里的一行；没有 t、或一折都不够样本的不给。"""
        found = self.result
        if found.ic is None or found.t_adj is None or self.q is None or not self.folds:
            return None
        return EvidenceWindow(
            window_h=self.window_h, ic=found.ic, t_adj=found.t_adj, n_eff=int(found.n_eff),
            same_sign_folds=self.same_sign, folds=self.folds, passed_fdr=self.q <= fdr_q,
        )  # fmt: skip


def _votes(
    series: Series, labels: Mapping[int, Label], folds: Sequence[Fold], ic: float | None, min_n: int
) -> tuple[int, int]:
    """（同号折数，样本足够的折数）；只看滚动前推的测试窗。"""
    found = []
    for fold in folds:
        inside = {t: v for t, v in series.items() if fold.test_from_ms <= t <= fold.test_to_ms}
        pairs = pair_up(inside, labels)
        if len(pairs.x) >= min_n:
            found.append(spearman(pairs.x, pairs.y))
    votes = [value for value in found if value is not None]
    return sum(ic is not None and value * ic > 0 for value in votes), len(votes)


def test_family(
    family: str,
    columns: Mapping[str, Series],
    labels: Mapping[int, Mapping[int, Label]],
    folds: Sequence[Fold],
    rules: StudyRules,
) -> tuple[Tested, ...]:
    """一族序列 × 全部窗口，一起做 BH。"""
    tests: list[Tested] = []
    for name, series in columns.items():
        for window_h, cells in labels.items():
            pairs = pair_up(series, cells)
            got = ic_test(pairs.x, pairs.y, window_h, min_n_eff=rules.min_n_eff_test)
            same, total = _votes(series, cells, folds, got.ic, rules.min_cut_n)
            tests.append(Tested(name, family, window_h, got, same, total))
    p_values = {i: test.result.p for i, test in enumerate(tests) if test.result.p is not None}
    adjusted = dict(zip(p_values, bh_adjusted(tuple(p_values.values())), strict=True))
    return tuple(replace(test, q=adjusted.get(i)) for i, test in enumerate(tests))


def factor_series(
    rows: Sequence[PanelRow], factors: FactorSet, maps: CategoryMaps
) -> dict[str, dict[str, Series]]:
    """族 → 因子 → 序列。没有分值映射的类别因子算不出 IC，不在里面。"""
    families: dict[str, dict[str, Series]] = {CORE_FAMILY: {}, OTHER_FAMILY: {}}
    for spec in (spec for spec in factors.factors if not spec.categories):
        family = CORE_FAMILY if spec.history_class == "A" else OTHER_FAMILY
        families[family][spec.id] = norms_of(spec.id, rows)
    mapped: dict[str, Series] = {
        name: mapped_norms(name, rows, scores) for name, scores in maps.items()
    }
    return {**families, CATEGORY_FAMILY: mapped}


def mapped_tests(
    columns: Mapping[str, Series],
    rows: Sequence[PanelRow],
    labels: Mapping[int, Mapping[int, Label]],
    factors: FactorSet,
    maps: CategoryMaps,
    folds: Sequence[Fold],
    rules: StudyRules,
) -> tuple[tuple[Tested, ...], int]:
    """有映射的类别因子的检验与整族的假设个数；q 取整个类别族（含逐类的均值差）一起校正后的。"""
    family = category_family(rows, labels, factors, maps, rules)
    q_values = {(t.factor_id, t.window_h): t.q for t in family if t.method == "mapped_ic"}
    alone = test_family(CATEGORY_FAMILY, columns, labels, folds, rules)
    tests = tuple(replace(test, q=q_values[test.name, test.window_h]) for test in alone)
    return tests, sum(test.p is not None for test in family)


def score_series(scores: Sequence[tuple[int, int | None]]) -> Series:
    """（格，分数）→ 序列；覆盖率不足、没有分数的格不在里面。"""
    return {ts_ms: float(score) for ts_ms, score in scores if score is not None}


def signs_of(factors: FactorSet, scorer: LoadedScorer) -> dict[str, int]:
    """每个因子的计分方向：有权重的取评分规则里的 sign，没有的取先验方向（可能为 0）。"""
    scored = {item.factor: item.sign for item in scorer.rules.weights if item.weight > 0}
    return {spec.id: scored.get(spec.id, spec.prior_sign) for spec in factors.factors}


def _verdict(windows: Sequence[EvidenceWindow], sign: int) -> EvidenceVerdict:
    if not windows:
        return "insufficient"
    passed = [item for item in windows if item.passed_fdr]
    if any(item.ic * sign < 0 for item in passed):
        return "opposite"
    return "supports" if passed else "not_significant"


def judge(tests: Sequence[Tested], sign: int, fdr_q: float) -> FactorEvidence:
    """同一条序列的各窗口 → 结论。"""
    ordered = sorted(tests, key=lambda test: test.window_h)
    windows = tuple(row for test in ordered if (row := test.window(fdr_q)) is not None)
    return FactorEvidence(verdict=_verdict(windows, sign), windows=windows)
