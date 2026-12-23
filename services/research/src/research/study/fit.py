"""定权（P4 规格 5.3）：由因子研究结果产出新的评分规则文件。

流程：核心层候选逐个过准入门槛 → 入选的按 ICIR 定权 → 收缩、去相关、套上限、取整到 80 分 →
卫星层 20 分原样接上。没过门槛的权重就是 0。凑不满 80 分时不出新版本，但报告照写。

只用开发区，没有开封参数。产物是 `status="experimental"`、`holdout.checked=false` 的规则文件，
写在本次运行的产物目录里，先当影子版本用；留出集由 `eval scorer --unseal-holdout` 另行核对。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Final

from common.logging import get_logger
from quant.factors.spec import FactorSet, FactorSpec, load_factor_set
from quant.rules import RulesError
from quant.scorer.model import (
    WEIGHT_TOTAL,
    Caps,
    LoadedScorer,
    ScorerRules,
    Weight,
    load_scorer,
    scorer_filename,
)
from quant.series import DAY_MS
from research.commands import CommandContext, FitScorerArgs
from research.errors import StudyError
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta
from research.study._allocation import (
    Limits,
    cap_and_scale,
    round_to_total,
    share_clusters,
    shrink_to_family,
)
from research.study._fit_draft import complete_rules, provenance_of
from research.study._fit_report import FitFindings, FitOutcome, fit_body
from research.study._fit_rules import FitRules, fit_rules
from research.study._fit_sample import core_candidates, load_sample, measure, winner_clusters
from research.study._head import study_head
from research.study._rules import study_rules
from research.study._rules_file import dump_rules, write_scorer
from research.study._sealed import SealedData, require_panel
from research.study.factors import FactorStudy
from research.study.report import ReportHead, finish_run, start_run
from research.study.splits import EMBARGO_H, Fold, Split, split_holdout, walk_forward

__all__ = [
    "Screening",
    "allocate_weights",
    "assemble_rules",
    "run_fit_scorer",
    "screen_factors",
]

_log = get_logger(__name__)
_SIGN_WORD: Final = {1: "正", -1: "负"}


@dataclass(frozen=True, slots=True)
class Screening:
    """一个核心层候选因子的筛选结果。

    Attributes:
        factor_id: 因子。
        passed: 是否入选。
        sign: 实测方向；没有结论为 0。
        icir: 定权用的 ICIR；算不出来为 None。
        reasons: 没入选的原因，中文；入选为空。
    """

    factor_id: str
    passed: bool
    sign: int
    icir: float | None
    reasons: tuple[str, ...]


# ---------------------------------------------------------------- 筛选
def _sign_of(value: float | None) -> int:
    return 0 if not value else 1 if value > 0 else -1


def _strength_problems(study: FactorStudy, rules: FitRules) -> list[str]:
    """样本数、t、ICIR 三项。"""
    screen, problems = rules.screen, list[str]()
    if study.n_eff < screen.min_n_eff:
        problems.append(f"有效样本数 {int(study.n_eff)} 低于 {screen.min_n_eff}")
    if study.t_adj is None:
        problems.append("算不出调整后的 t")
    elif abs(study.t_adj) < screen.min_abs_t:
        problems.append(f"调整后 |t| {abs(study.t_adj):.2f} 低于 {screen.min_abs_t:g}")
    if study.icir is None:
        problems.append("算不出 ICIR（够样本的月份不足或逐月 IC 没有变化）")
    elif study.ic is not None and study.icir * study.ic <= 0:
        problems.append("逐月 IC 均值与整体 IC 方向相反")
    return problems


def _fold_problems(folds: Sequence[FactorStudy], sign: int, rules: FitRules) -> list[str]:
    """各测试窗的符号是否一致；样本不够的测试窗不投票。"""
    screen, enough = rules.screen, study_rules().min_n_eff_test
    votes = [s.ic for s in folds if s.ic is not None and s.n_eff >= enough]
    if len(votes) < screen.min_folds:
        return [f"只有 {len(votes)} 个测试窗样本足够，少于 {screen.min_folds} 个"]
    same = sum(_sign_of(ic) == sign for ic in votes)
    if sign == 0 or same / len(votes) < screen.min_same_sign_share:
        share = f"{screen.min_same_sign_share:.0%}"
        return [f"{len(votes)} 个测试窗里 {same} 个与整体同号，低于 {share}"]
    return []


def _direction_problems(
    spec: FactorSpec, study: FactorStudy, sign: int, rules: FitRules
) -> list[str]:
    problems: list[str] = []
    if sign and spec.prior_sign and sign != spec.prior_sign:
        problems.append(f"实测方向为{_SIGN_WORD[sign]}，与先验方向相反")
    if (rules.screen.fdr_for_all or spec.prior_sign == 0) and not study.fdr_pass:
        why = "先验方向为 0，且" if spec.prior_sign == 0 else ""
        problems.append(f"{why}没有通过多重检验（BH，q = {study_rules().fdr_q:g}）")
    return problems


def _screen_one(
    spec: FactorSpec, study: FactorStudy | None, folds: Sequence[FactorStudy], rules: FitRules
) -> Screening:
    problems: list[str] = []
    if not spec.enabled:
        problems.append("因子已停用")
    if not spec.license_cleared:
        problems.append("数据许可未确认，线上不计分")
    if study is None:
        return Screening(spec.id, False, 0, None, (*problems, "没有研究结果"))
    sign = _sign_of(study.ic)
    problems += _strength_problems(study, rules)
    problems += _fold_problems(folds, sign, rules)
    problems += _direction_problems(spec, study, sign, rules)
    return Screening(spec.id, not problems, sign, study.icir, tuple(problems))


def screen_factors(
    folds: Mapping[str, Sequence[FactorStudy]],
    pooled: Mapping[str, FactorStudy],
    factors: FactorSet,
) -> tuple[Screening, ...]:
    """入选条件：各折 IC 同号比例 ≥ 70%、|t_adj| ≥ 2、N_eff ≥ 250、方向与先验一致；
    先验方向为 0 的因子还须通过 BH-FDR。

    另外两条是线上口径决定的：停用的、数据许可未确认的因子线上不计分，给了权重只会永远拉低覆盖率。
    「同号」指与整体 IC 同号。门槛数字见 `rules/fit_v1.json`。

    Args:
        folds: 因子 → 各折测试窗上的结果（24 小时窗口）。
        pooled: 因子 → 整个开发区上的结果（24 小时窗口）。
        factors: 因子集；只看 A 级因子。

    Returns:
        全部 A 级因子，顺序同因子集。
    """
    rules = fit_rules()
    return tuple(
        _screen_one(spec, pooled.get(spec.id), folds.get(spec.id, ()), rules)
        for spec in core_candidates(factors)
    )


# ---------------------------------------------------------------- 定权
def _limits(factors: FactorSet, caps: Caps, satellite: Sequence[Weight]) -> Limits:
    """族上限要扣掉卫星层已经占的：规则校验时两层是合在一起算的。"""
    family = {spec.id: spec.family for spec in factors.factors}
    taken: defaultdict[str, int] = defaultdict(int)
    for item in satellite:
        taken[family[item.factor]] += item.weight
    room: dict[str, int] = {code: caps.family - taken[code] for code in set(family.values())}
    return Limits(family, room, caps.single)


def allocate_weights(
    screened: Sequence[Screening],
    clusters: Sequence[Sequence[str]],
    factors: FactorSet,
    caps: Caps,
    satellite: Sequence[Weight],
) -> tuple[Weight, ...]:
    """ICIR 定权 → 向族内等权收缩 50% → 簇内平分 → 套上限 → 最大余数法取整到合计 80。

    卫星层原样接在后面（合计 20 不动）。没入选的核心层候选也列出来，权重为 0：规则文件自己就能说明
    哪些因子检验过而没有分。权重为 0 时方向不起作用，填先验方向（先验也为 0 时填实测方向）。

    Raises:
        StudyError: 入选因子太少，套上限后凑不满 80（此时不出新版本，如实报告）。
    """
    strength = {s.factor_id: abs(s.icir) for s in screened if s.passed and s.icir}
    if not strength:
        raise StudyError("没有因子入选")
    limits = _limits(factors, caps, satellite)
    total = WEIGHT_TOTAL - sum(item.weight for item in satellite)
    shrunk = shrink_to_family(strength, limits.family, fit_rules().family_shrink)
    shared = share_clusters(shrunk, clusters)
    points = round_to_total(cap_and_scale(shared, limits, total), limits, total)
    priors = {spec.id: spec.prior_sign for spec in factors.factors}
    core = tuple(
        Weight(
            factor=s.factor_id, weight=points.get(s.factor_id, 0),
            sign=1 if ((s.sign if s.passed else priors[s.factor_id]) or s.sign or 1) > 0 else -1,
            layer="core", cat_map=None,
        )
        for s in screened
    )  # fmt: skip
    return (*core, *satellite)


def assemble_rules(base: ScorerRules, version: str, weights: Sequence[Weight]) -> ScorerRules:
    """在 `base` 的门槛、上限、分档与文案上换掉版本名与权重，返回新对象。

    `base` 的出处与晋升状态属于那一版自己，不继承：新版本从 `experimental`、没有出处开始。
    """
    return base.model_copy(
        update={
            "scorer_version": version, "status": "experimental", "weights": tuple(weights),
            "provenance": None,
        }
    )  # fmt: skip


# ---------------------------------------------------------------- 命令
@dataclass(frozen=True, slots=True)
class _Plan:
    """登记之前就定下来的东西：用哪份面板、怎么切、底稿是哪一版。"""

    version: str
    factors: FactorSet
    rules: FitRules
    base: LoadedScorer
    meta: PanelMeta
    split: Split
    folds: tuple[Fold, ...]
    windows_h: tuple[int, ...]

    @property
    def target_h(self) -> int:
        """主目标窗口。"""
        return self.base.rules.target_h


def _load_base(rules: FitRules, factors: FactorSet) -> LoadedScorer:
    try:
        return load_scorer(rules.base_scorer, factors)
    except RulesError as exc:
        raise StudyError(f"底稿 {rules.base_scorer} 用不了: {exc}") from exc


def _check_version(version: str, base: ScorerRules) -> None:
    """版本名合法，且没有和包内已有的规则文件重名。"""
    try:
        ScorerRules.model_validate({**base.model_dump(), "scorer_version": version})
    except ValueError as exc:
        raise StudyError(f"版本名不合法: {version!r}，应形如 scorer_v1_0") from exc
    if resources.files("quant.rules").joinpath(scorer_filename(version)).is_file():
        raise StudyError(f"版本 {version} 已存在：规则文件一经上线不再修改，请换一个版本名")


def _check_history(split: Split, rules: FitRules) -> None:
    days = (split.dev_to_ms - split.dev_from_ms) / DAY_MS
    if days < rules.min_train_days:
        raise StudyError(
            f"扣掉留出集后只有 {days:.0f} 天可用于定权，少于要求的 {rules.min_train_days} 天；"
            "请先回补更长的历史并重建面板"
        )


def _plan(store: ResearchStore, args: FitScorerArgs) -> _Plan:
    """核对前提；任何一条不满足都在登记之前拒绝。"""
    factors, rules = load_factor_set(), fit_rules()
    base = _load_base(rules, factors)
    _check_version(args.scorer_version, base.rules)
    windows = tuple(sorted({base.rules.target_h, *rules.aux_windows_h}))
    meta = require_panel(store, args.panel_id, factors)
    split = split_holdout(meta.from_ms, meta.to_ms, embargo_h=max(EMBARGO_H, *windows))
    _check_history(split, rules)
    folds = walk_forward(split.dev_from_ms, split.dev_to_ms, train_months=rules.train_months,
                         test_months=rules.test_months)  # fmt: skip
    return _Plan(args.scorer_version, factors, rules, base, meta, split, folds, windows)


def _investigate(plan: _Plan, data: SealedData) -> FitFindings:
    """测量、筛选、聚类。"""
    shared = study_rules()
    sample = load_sample(data, plan.meta.panel_id, plan.factors, shared, plan.windows_h)
    measured = measure(sample, plan.folds, plan.target_h, shared.fdr_q)
    screened = screen_factors(measured.folds, measured.at(plan.target_h), plan.factors)
    winners = tuple(item.factor_id for item in screened if item.passed)
    _log.info("fit_screened", candidates=len(screened), passed=list(winners),
              refused={s.factor_id: s.reasons[0] for s in screened if s.reasons})  # fmt: skip
    pairs, clusters = winner_clusters(sample, winners, plan.factors, shared)
    return FitFindings(plan.meta, plan.split, plan.folds, sample, measured, screened, pairs,
                       clusters, plan.target_h)  # fmt: skip


def _produce(
    plan: _Plan, found: FitFindings, head: ReportHead, run_dir: Path, now_ms: int
) -> FitOutcome:
    """定权并写规则文件；入选因子太少时不写，原因放进结果。"""
    base = plan.base.rules
    satellite = tuple(item for item in base.weights if item.layer == "satellite")
    try:
        weights = allocate_weights(
            found.screened, found.clusters, plan.factors, base.caps, satellite
        )
    except StudyError as exc:
        _log.warning("fit_no_new_version", scorer_version=plan.version, reason=str(exc))
        return FitOutcome(problem=str(exc))
    origin = provenance_of(run_dir.name, head, plan.split, plan.target_h, now_ms)
    rules, band_note = complete_rules(
        assemble_rules(base, plan.version, weights), origin, found.sample, plan.factors,
        plan.rules, head.market_note,
    )  # fmt: skip
    path = run_dir / scorer_filename(plan.version)
    scorer = write_scorer(path, dump_rules(rules), plan.factors)
    _log.info("fit_weights", scorer_version=plan.version, config_hash=scorer.config_hash,
              weights={w.factor: w.weight * w.sign for w in weights if w.weight})  # fmt: skip
    return FitOutcome(scorer, path.name, None, band_note)


def _fit(ctx: CommandContext, store: ResearchStore, args: FitScorerArgs) -> FitOutcome:
    plan, shared = _plan(store, args), study_rules()
    params = {"panel_id": plan.meta.panel_id, "scorer_version": plan.version,
              "windows_h": list(plan.windows_h), "fit_rules": plan.rules.rule_version,
              "study_rules": shared.rule_version}  # fmt: skip
    run = start_run(ctx, store, "fit", plan.meta.data_hash, params, unseal_holdout=False)
    data = SealedData(store, ResearchReader(store.series, plan.meta.symbol), plan.split, run)
    found = _investigate(plan, data)
    rows = found.sample.rows
    head = study_head(
        store, run, span_ms=(rows[0].ts_ms, rows[-1].ts_ms), n_bars=len(rows),
        windows_h=plan.windows_h, above=found.sample.grid.above,
        n_hypotheses=found.measured.n_tested,
    )  # fmt: skip
    run_dir = ctx.settings.runs_dir / run.run_id
    outcome = _produce(plan, found, head, run_dir, ctx.clock.now_ms())
    body = fit_body(found, outcome, plan.base, plan.factors, plan.rules, shared)
    finish_run(ctx, store, run, head, body)
    return outcome


def run_fit_scorer(ctx: CommandContext, args: FitScorerArgs) -> int:
    """`fit scorer` 命令：只用开发区；产出 `status="experimental"`、`holdout.checked=false`
    的规则文件，写到本次运行的产物目录，不直接改包内文件。

    入选因子不够凑满核心层时不产出规则文件，但报告照写、登记照记，再以失败退出。

    Raises:
        StudyError: 样本不足两年，或没有因子入选。
    """
    store = open_store(ctx.settings.db_url)
    try:
        outcome = _fit(ctx, store, args)
    finally:
        store.close()
    if outcome.problem is not None:
        raise StudyError(f"没有产出新版本：{outcome.problem}；详见本次运行的报告")
    return 0
