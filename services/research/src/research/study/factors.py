"""因子研究（P4 规格 4.4 / 4.7）：IC、分层收益、稳定性、相关簇与统一的多重检验。

不带开封参数时只用开发区；取数一律经过 `research.study._sealed`，没登记开封就读不到留出集。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final, Literal

from common.logging import get_logger
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet
from quant.labels import Label
from quant.stats.effn import overlap_n_eff
from quant.stats.fdr import bh_reject
from quant.stats.rank import spearman
from research.commands import CommandContext, StudyFactorsArgs
from research.errors import StudyError
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.study import _factor_stats as stats
from research.study._category import CategoryMaps, category_family, category_maps
from research.study._factor_report import SegmentResult, factor_body
from research.study._head import study_head
from research.study._inference import ic_test
from research.study._labels import GridSample, load_grid
from research.study._rules import StudyRules, study_rules
from research.study._sealed import SealedData, Segment, require_panel
from research.study.report import finish_run, start_run
from research.study.splits import EMBARGO_H, split_holdout

__all__ = [
    "FactorCorrelation",
    "FactorStudy",
    "QuantileReturn",
    "StabilityCut",
    "correlation_clusters",
    "run_study_factors",
    "study_factor",
]

_log = get_logger(__name__)
_STEP_H: Final = 4


@dataclass(frozen=True, slots=True)
class QuantileReturn:
    """一个五分位组的未来收益。`bucket` 从 1（norm 最小）到 5。"""

    bucket: int
    n: int
    avg_ret_pct: float
    med_ret_pct: float


@dataclass(frozen=True, slots=True)
class StabilityCut:
    """一个稳定性切片上的 IC。

    Attributes:
        cut: "year:2023" / "regime:above_ma55" / "regime:below_ma55"。
        ic: 切片内 Spearman 秩相关；样本不足为 None。
    """

    cut: str
    n: int
    n_eff: float
    ic: float | None


@dataclass(frozen=True, slots=True)
class FactorStudy:
    """一个因子在一个窗口上的研究结果。

    Attributes:
        factor_id / window_h: 因子与标签窗口。
        segment: "dev" 开发区；"holdout" 留出集（只在开封时出现）。
        n: 因子与标签都有值的正式格数。
        n_eff: 有效样本数 ≈ n ÷ (window_h ÷ 4)。
        ic: `norm` 与未来收益的 Spearman 秩相关；算不出来为 None。
        ic_monthly_mean / ic_monthly_std / icir: 逐自然月 IC 的均值、样本标准差与两者之比。
        t_adj / p: Newey–West 调整后的 t 值与双侧 p 值（滞后 = window_h ÷ 4 − 1）。
        fdr_pass: 「因子 × 窗口」全体做 BH（q = 0.10）后是否通过。
        autocorr_1: 因子值的一阶自相关。
        quantiles: 五分位分层收益；样本不足为空。
        stability: 分年度、分行情的切片。
    """

    factor_id: str
    window_h: int
    segment: Literal["dev", "holdout"]
    n: int
    n_eff: float
    ic: float | None
    ic_monthly_mean: float | None
    ic_monthly_std: float | None
    icir: float | None
    t_adj: float | None
    p: float | None
    fdr_pass: bool
    autocorr_1: float | None
    quantiles: tuple[QuantileReturn, ...]
    stability: tuple[StabilityCut, ...]


@dataclass(frozen=True, slots=True)
class FactorCorrelation:
    """两个因子 `norm` 的 Spearman 相关；`n` 为两者同时有值的格数。"""

    left: str
    right: str
    rho: float
    n: int


def _cuts(
    pairs: stats.Pairs, above_ma55: Mapping[int, bool], window_h: int, min_n: int
) -> tuple[StabilityCut, ...]:
    found: list[StabilityCut] = []
    for name, part in stats.stability_cuts(pairs, above_ma55):
        n = len(part.x)
        ic = spearman(part.x, part.y) if n >= min_n else None
        found.append(StabilityCut(name, n, overlap_n_eff(n, window_h), ic))
    return tuple(found)


def _measure(
    factor_id: str,
    norms: Mapping[int, float],
    labels: Mapping[int, Label],
    window_h: int,
    segment: Segment,
    above_ma55: Mapping[int, bool],
) -> tuple[FactorStudy, int]:
    """一个因子一个窗口的全部数字，外加算得出 IC 的月数（报告要写）。"""
    rules = study_rules()
    pairs = stats.pair_up(norms, labels)
    tested = ic_test(pairs.x, pairs.y, window_h, min_n_eff=rules.min_n_eff_test)
    months = stats.monthly_ic(pairs, rules.min_month_n)
    buckets = stats.bucket_returns(pairs, rules.min_bucket_n)
    study = FactorStudy(
        factor_id=factor_id,
        window_h=window_h,
        segment=segment,
        n=len(pairs.x),
        n_eff=tested.n_eff,
        ic=tested.ic,
        ic_monthly_mean=months.mean,
        ic_monthly_std=months.std,
        icir=months.icir,
        t_adj=tested.t_adj,
        p=tested.p,
        fdr_pass=False,
        autocorr_1=stats.autocorr_1(norms),
        quantiles=tuple(QuantileReturn(*bucket) for bucket in buckets),
        stability=_cuts(pairs, above_ma55, window_h, rules.min_cut_n),
    )
    return study, months.n_months


def study_factor(
    factor_id: str,
    rows: Sequence[PanelRow],
    labels: Mapping[int, Label],
    window_h: int,
    segment: Literal["dev", "holdout"],
    above_ma55: Mapping[int, bool],
) -> FactorStudy:
    """研究一个因子在一个窗口上的表现；`fdr_pass` 先填 False，由调用方统一做多重检验后替换。

    门槛（多少样本才给哪个数字）见 `rules/study_v2.json`；不够的一律为 None，不写 0。
    `p` 比 `t_adj` 对应的正态 p 更保守，原因见 `research.study._inference`。

    Args:
        rows: 正式格面板行，升序。
        labels: 正式格时刻 → 该窗口的标签；没有标签的格不在里面。
        above_ma55: 正式格时刻 → 当时已知的日线收盘是否在 MA55 之上；未知的格不在里面。

    Raises:
        ValueError: `window_h` 不是 4 小时的正整数倍。
    """
    norms = stats.norms_of(factor_id, rows)
    return _measure(factor_id, norms, labels, window_h, segment, above_ma55)[0]


def _with_fdr(studies: Sequence[FactorStudy], q: float) -> tuple[FactorStudy, ...]:
    """「因子 × 窗口」全体一起做 BH；没给出 p 的不算检验过，恒不通过。"""
    tested = [i for i, study in enumerate(studies) if study.p is not None]
    passed = bh_reject([study.p for study in studies if study.p is not None], q)
    verdicts = dict(zip(tested, passed, strict=True))
    return tuple(replace(s, fdr_pass=verdicts.get(i, False)) for i, s in enumerate(studies))


def correlation_clusters(
    pairs: Sequence[FactorCorrelation], factors: FactorSet, *, threshold: float = 0.7
) -> tuple[tuple[str, ...], ...]:
    """|ρ| > `threshold` 的因子归为一簇（传递闭包）；簇内与簇间都按因子集顺序。

    只返回至少两个因子的簇：没和别人相关的因子不出现在结果里，它自己就是一簇。
    """
    cluster: dict[str, frozenset[str]] = {}
    for pair in pairs:
        if abs(pair.rho) > threshold:
            left = cluster.get(pair.left, frozenset({pair.left}))
            merged = left | cluster.get(pair.right, frozenset({pair.right}))
            cluster |= dict.fromkeys(merged, merged)
    ordered = [
        tuple(other for other in factors.ids if other in cluster[factor_id])
        for factor_id in factors.ids
        if factor_id in cluster
    ]
    return tuple(dict.fromkeys(ordered))


def _study_segment(
    segment: Segment,
    rows: Sequence[PanelRow],
    grid: GridSample,
    factors: FactorSet,
    maps: CategoryMaps,
    rules: StudyRules,
) -> SegmentResult:
    """一个区段上的「因子 × 窗口」全体，多重检验在区段内统一做；类别因子没有 norm，另立一族。"""
    norms = {f.id: stats.norms_of(f.id, rows) for f in factors.factors if not f.categories}
    measured = [
        _measure(factor_id, column, labels, window_h, segment, grid.above)
        for factor_id, column in norms.items()
        for window_h, labels in grid.labels.items()
    ]
    studies = _with_fdr([study for study, _ in measured], rules.fdr_q)
    pairs = [
        FactorCorrelation(*found) for found in stats.rank_correlations(norms, rules.min_corr_n)
    ]
    result = SegmentResult(
        segment=segment,
        rows=rows,
        studies=studies,
        n_months=tuple(months for _, months in measured),
        correlations=tuple(pairs),
        clusters=correlation_clusters(pairs, factors, threshold=rules.cluster_rho),
        categories=category_family(rows, grid.labels, factors, maps, rules),
    )
    _log.info("factor_segment_studied", segment=segment, cells=len(rows), studies=len(studies),
              tested=result.n_tested, passed=sum(study.fdr_pass for study in studies),
              clusters=len(result.clusters))  # fmt: skip
    return result


def _run(ctx: CommandContext, store: ResearchStore, args: StudyFactorsArgs) -> None:
    rules, windows = study_rules(), args.windows_h
    meta, factors = require_panel(store, args.panel_id)
    maps = category_maps(factors)
    split = split_holdout(meta.from_ms, meta.to_ms, embargo_h=max(EMBARGO_H, *windows))
    params = {"panel_id": meta.panel_id, "windows_h": list(windows),
              "study_rules": rules.rule_version}  # fmt: skip
    run = start_run(
        ctx, store, "factors", meta.data_hash, params, unseal_holdout=args.unseal_holdout
    )
    data = SealedData(store, ResearchReader(store.series, meta.symbol), split, run)
    results: list[SegmentResult] = []
    above: dict[int, bool] = {}
    for segment, start, end in data.spans():
        rows = data.rows(meta.panel_id, start, end)
        if not rows:
            raise StudyError(f"面板 {meta.panel_id} 在 [{start}, {end}] 里没有数据；先续算面板")
        grid = load_grid(data, rules, windows, start, end)
        above |= grid.above
        results.append(_study_segment(segment, rows, grid, factors, maps, rules))
    head = study_head(
        store,
        run,
        span_ms=(results[0].rows[0].ts_ms, results[-1].rows[-1].ts_ms),
        n_bars=sum(len(result.rows) for result in results),
        windows_h=windows,
        above=above,
        n_hypotheses=sum(result.n_tested + result.n_category_tested for result in results),
    )
    opens = (head.holdout_opens, head.holdout_opens_all)
    finish_run(ctx, store, run, head, factor_body(meta, split, results, factors, rules, opens))


def run_study_factors(ctx: CommandContext, args: StudyFactorsArgs) -> int:
    """`study factors` 命令。不带开封参数时只用开发区。

    Raises:
        StudyError: 面板不存在、因子集版本不符、窗口不合网格，或样本不足以切分。
    """
    odd = [window_h for window_h in args.windows_h if window_h % _STEP_H]
    if odd or not args.windows_h:
        raise StudyError(f"因子研究的窗口必须是 {_STEP_H} 小时的整数倍: {odd or '（空）'}")
    store = open_store(ctx.settings.db_url)
    try:
        _run(ctx, store, args)
    finally:
        store.close()
    return 0
