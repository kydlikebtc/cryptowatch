"""评分任务（规格 5.4 / 5.5 / 9.1）：面板落库后打分，写 `p4_score_values`，出 `score` 块。

- 只有正式格落库；其余整点是线上版本的预览，只出现在块里。
- 正式格的面板可能晚到（见 `panel_job`）：来了就打分，不等当前整点的预览，过了这一格的也照补。
- 线上与影子版本对同一行面板各算各的。影子从加载、打分到落库，哪一步出错都只丢掉影子那一节。
- 只追加：库里已有的分数不改写。重算结果不同说明代码在同一个 `config_hash` 下变了，记 error 日志。
- 分数为 null 表示有数据的权重不够，照样落库（缺口要能解释），但不进历史曲线。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from statistics import quantiles
from typing import Final

from common.logging import get_logger
from contract import (
    MAX_TOP_FACTORS,
    Disclosure,
    DisclosureIc,
    DisclosureSample,
    FactorRow,
    ScoreBlock,
    ScoreConflict,
    ScorePoint,
    ScorePreview,
    ScoreRange,
    ScoreView,
    TopFactor,
    TrainedSpan,
)
from market.config import Settings
from market.p4.api import NOTHING, CycleCtx, JobResult, P4Deps
from market.p4.owed_slots import MAX_OWED_MS
from market.p4.panel_job import hour_grid, load_factors, official_of, stored_row
from market.p4.storage import P4Store, ScoreRecord, ScoreRole, ScoreSource
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorSpec, FactorValue
from quant.scorer.model import LoadedScorer, load_scorer
from quant.scorer.score import (
    Contribution,
    ScoreResult,
    disclosure_notes,
    score_row,
    top_contributions,
)
from quant.series import DAY_MS, official_grid

__all__ = ["RescoreReport", "ScorerJob", "build_job", "rescore"]

_log = get_logger(__name__)
_BLOCK: Final = "score"
_HISTORY_MS: Final = 30 * DAY_MS
"""历史曲线与分位区间的长度，契约字段 `history` / `range_30d` 规定为 30 日。"""
_LATE_MS: Final = MAX_OWED_MS + DAY_MS
"""往回看多久、有没有晚到的正式格：面板最多欠这么久，多留一天余量。"""
_DECILES: Final = 10
_RANGE_DIGITS: Final = 1
_NO_SCORE_LABEL: Final = "数据不足"


# ---------------------------------------------------------------- 落库
def _record(result: ScoreResult, role: ScoreRole, source: ScoreSource, now_ms: int) -> ScoreRecord:
    return ScoreRecord(
        ts_ms=result.ts_ms, scorer_version=result.scorer_version, config_hash=result.config_hash,
        source=source, role=role, official=result.official, score=result.score, band=result.band,
        coverage=result.coverage, core_coverage=result.core_coverage,
        contributions=result.contributions, created_ms=now_ms,
    )  # fmt: skip


def _live_rows(
    store: P4Store, scorer: LoadedScorer, start_ms: int, end_ms: int
) -> tuple[ScoreRecord, ...]:
    """这一版（版本号与配置哈希都相同）在 `(start_ms, end_ms]` 里线上算出的记录。"""
    rows = store.scores(start_ms, end_ms, scorer_version=scorer.rules.scorer_version, source="live")
    return tuple(row for row in rows if row.config_hash == scorer.config_hash)


def _persist(
    store: P4Store, scorer: LoadedScorer, result: ScoreResult, role: ScoreRole, now_ms: int
) -> None:
    """这一格还没有就追加；已经有了就只核对。"""
    found = _live_rows(store, scorer, result.ts_ms - 1, result.ts_ms)
    if not found:
        store.insert_scores((_record(result, role, "live", now_ms),))
        return
    was = found[0]
    if (was.score, was.band, was.coverage) != (result.score, result.band, result.coverage):
        _log.error("score_differs_from_stored", ts_ms=result.ts_ms, role=role,
                   scorer_version=result.scorer_version, config_hash=result.config_hash,
                   stored=was.score, computed=result.score, stored_coverage=was.coverage,
                   computed_coverage=result.coverage)  # fmt: skip


def _unscored(store: P4Store, factors: FactorSet, slot_ms: int) -> tuple[PanelRow, ...]:
    """到 `slot_ms` 为止有面板、却还没有任何线上分数的正式格，升序。

    只看有没有线上身份的分数，不问是哪一版：旧版本已经打过的格，换版之后不拿新版本补打。
    """
    start_ms = slot_ms - _LATE_MS
    done = {r.ts_ms for r in store.scores(start_ms, slot_ms, source="live") if r.role == "live"}
    waiting = (ts_ms for ts_ms in official_grid(start_ms, slot_ms) if ts_ms not in done)
    return tuple(row for ts_ms in waiting if (row := stored_row(store, factors, ts_ms)) is not None)


# ---------------------------------------------------------------- 拼块
def _view(result: ScoreResult, scorer: LoadedScorer, specs: dict[str, FactorSpec]) -> ScoreView:
    labels = {band.code: band.label for band in scorer.rules.bands}
    origin = scorer.rules.provenance
    return ScoreView(
        scorer_version=result.scorer_version, config_hash=result.config_hash,
        status=scorer.rules.status, score=result.score, band=result.band,
        band_label=_NO_SCORE_LABEL if result.band is None else labels[result.band],
        coverage=result.coverage, core_coverage=result.core_coverage,
        n_used=result.n_used, n_total=result.n_total,
        top=tuple(
            TopFactor(factor_id=c.factor_id, label=specs[c.factor_id].label, points=c.points)
            for c in top_contributions(result, MAX_TOP_FACTORS)
            if c.points is not None
        ),
        conflict=ScoreConflict(active=result.conflict.active, reason=result.conflict.reason),
        trained=None if origin is None else TrainedSpan(
            from_ms=origin.train_from_ms, to_ms=origin.train_to_ms, run_id=origin.run_id
        ),
    )  # fmt: skip


def _factor_row(spec: FactorSpec, value: FactorValue, scored: Contribution | None) -> FactorRow:
    """因子表的一行；`scored` 为 None 表示这个因子只观察不计分。"""
    return FactorRow(
        id=spec.id, family=spec.family, label=spec.label,
        layer="watch" if scored is None else scored.layer,
        history_class=spec.history_class, parity=spec.parity, raw=value.raw,
        raw_unit=spec.raw_unit, norm=value.norm, cat=value.cat, coverage=value.coverage,
        reason=value.reason, as_of_ms=value.as_of_ms,
        weight=0 if scored is None else scored.weight,
        sign=spec.prior_sign if scored is None else 1 if scored.sign > 0 else -1,
        points=None if scored is None else scored.points,
        baseline_n=value.baseline_n, seed_share=value.seed_share,
    )  # fmt: skip


def _history(store: P4Store, scorer: LoadedScorer, slot_ms: int) -> tuple[ScorePoint, ...]:
    """近 30 日的线上记录；分数为 null 的格不下发，曲线在那里断开。"""
    return tuple(
        ScorePoint(ts_ms=row.ts_ms, score=row.score, band=row.band)
        for row in _live_rows(store, scorer, slot_ms - _HISTORY_MS, slot_ms)
        if row.score is not None and row.band is not None
    )


def _range(history: Sequence[ScorePoint]) -> ScoreRange | None:
    scores = [point.score for point in history]
    if not scores:
        return None
    # 只有一个点时分位就是它自己；quantiles 在 3.12 上要求至少两个点
    cuts = quantiles(scores * 2 if len(scores) == 1 else scores, n=_DECILES, method="inclusive")
    return ScoreRange(min=min(scores), max=max(scores), p10=round(cuts[0], _RANGE_DIGITS),
                      p90=round(cuts[-1], _RANGE_DIGITS))  # fmt: skip


def _disclosure(
    scorer: LoadedScorer, factors: FactorSet, *, since_ms: int, now_ms: int, has_shadow: bool
) -> Disclosure:
    origin, sample, ic = scorer.rules.provenance, None, None
    if origin is not None:
        span_days = (origin.train_to_ms - origin.train_from_ms) // DAY_MS
        sample = DisclosureSample(span_days=span_days, n_bars=origin.n_bars, n_eff=origin.n_eff)
        held = origin.holdout
        if held.ic is not None and held.t_adj is not None and held.n_eff is not None:
            ic = DisclosureIc(window_h=scorer.rules.target_h, value=held.ic, t_adj=held.t_adj,
                              n_eff=held.n_eff)  # fmt: skip
    return Disclosure(
        sample=sample, ic=ic,
        hypotheses_tested=None if origin is None else origin.hypotheses_tested,
        holdout_checked=origin is not None and origin.holdout.checked,
        live_since_ms=since_ms, live_days=max(0, now_ms - since_ms) // DAY_MS,
        notes=disclosure_notes(scorer, factors, has_shadow=has_shadow),
    )  # fmt: skip


# ---------------------------------------------------------------- 任务
class ScorerJob:
    """见模块说明。只在计算线程里用，不加锁。游标只在内存里：重启后第一轮就重新出块。"""

    name = "scorer"

    def __init__(self, factors: FactorSet, live: LoadedScorer, shadow: LoadedScorer | None) -> None:
        self._factors = factors
        self._specs = dict(factors.by_id())
        self._live = live
        self._shadow = shadow
        self._cursor = -1
        self._shown_ms = -1
        self._since_ms: int | None = None

    def due(self, now_ms: int) -> bool:
        """本小时的预览还没出过。晚到的正式格都在它之前落库，所以也包括在内。"""
        return hour_grid(now_ms) > self._cursor

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        """给有了面板的正式格打分、落库、出块；没有新东西就等下一轮。"""
        store, grid_ms = deps.store, hour_grid(ctx.now_ms)
        slot_ms = official_of(grid_ms)
        late = _unscored(store, self._factors, slot_ms)
        official = stored_row(store, self._factors, slot_ms) or (late[-1] if late else None)
        current = stored_row(store, self._factors, grid_ms)
        if official is None or (current is None and official.ts_ms <= self._shown_ms):
            _log.debug("scorer_waiting_for_panel", grid_ms=grid_ms, slot_ms=slot_ms,
                       official=official is not None, current=current is not None)  # fmt: skip
            return NOTHING
        for row in late:
            if row.ts_ms < official.ts_ms:
                self._score(store, row, ctx.now_ms)
        live, shadow = self._score(store, official, ctx.now_ms)
        preview = None if current is None or slot_ms == grid_ms else self._preview(current)
        block = self._block(store, official, live, shadow, preview, ctx.now_ms)
        self._shown_ms = official.ts_ms
        if current is not None:
            self._cursor = grid_ms
        self._report(live, block)
        return JobResult(extra={_BLOCK: block})

    def _score(
        self, store: P4Store, row: PanelRow, now_ms: int
    ) -> tuple[ScoreResult, ScoreView | None]:
        """一格的线上与影子分数，都落库。"""
        live = score_row(row, self._live, self._factors)
        _persist(store, self._live, live, "live", now_ms)
        return live, self._shadow_view(store, row, now_ms)

    def _shadow_view(self, store: P4Store, row: PanelRow, now_ms: int) -> ScoreView | None:
        """影子版本的一节；任何一步出错都返回 None，不影响线上。"""
        scorer = self._shadow
        if scorer is None:
            return None
        try:
            result = score_row(row, scorer, self._factors)
            _persist(store, scorer, result, "shadow", now_ms)
            return _view(result, scorer, self._specs)
        except Exception as exc:
            _log.exception("scorer_shadow_failed", ts_ms=row.ts_ms, error=type(exc).__name__,
                           scorer_version=scorer.rules.scorer_version)  # fmt: skip
            return None

    def _preview(self, row: PanelRow) -> ScorePreview:
        result = score_row(row, self._live, self._factors)
        return ScorePreview(
            as_of_ms=row.ts_ms, score=result.score, band=result.band, coverage=result.coverage
        )

    def _block(
        self, store: P4Store, row: PanelRow, live: ScoreResult, shadow: ScoreView | None,
        preview: ScorePreview | None, now_ms: int,
    ) -> ScoreBlock:  # fmt: skip
        history = _history(store, self._live, row.ts_ms)
        scored = {item.factor_id: item for item in live.contributions}
        return ScoreBlock(
            symbol=row.symbol, as_of_ms=row.ts_ms, factor_set_version=row.factor_set_version,
            live=_view(live, self._live, self._specs), shadow=shadow, preview=preview,
            history=history, range_30d=_range(history),
            factors=tuple(
                _factor_row(self._specs[value.factor_id], value, scored.get(value.factor_id))
                for value in row.values
            ),
            disclosure=_disclosure(
                self._live, self._factors, since_ms=self._live_since(store, now_ms),
                now_ms=now_ms, has_shadow=shadow is not None,
            ),
        )  # fmt: skip

    def _live_since(self, store: P4Store, now_ms: int) -> int:
        """这一版第一次以线上身份落库的时刻；当影子的日子不算。还没有过就从现在算起。"""
        if self._since_ms is None:
            rows = _live_rows(store, self._live, 0, now_ms)
            self._since_ms = next((row.created_ms for row in rows if row.role == "live"), None)
        return now_ms if self._since_ms is None else self._since_ms

    @staticmethod
    def _report(live: ScoreResult, block: ScoreBlock) -> None:
        _log.info(
            "score_block_built", as_of_ms=block.as_of_ms, scorer_version=live.scorer_version,
            config_hash=live.config_hash, score=live.score, band=live.band,
            coverage=live.coverage, core_coverage=live.core_coverage,
            excluded={c.factor_id: c.excluded for c in live.contributions if c.excluded},
            conflict=live.conflict.active, history=len(block.history),
            shadow=None if block.shadow is None else block.shadow.score,
            preview=None if block.preview is None else block.preview.score,
        )  # fmt: skip


# ---------------------------------------------------------------- 事后重算
@dataclass(frozen=True, slots=True)
class RescoreReport:
    """一次事后重算的结果：区间内的正式格数、有完整面板并打了分的、没有而跳过的、新写入的行数。"""

    grids: int
    scored: int
    skipped: int
    inserted: int


def rescore(
    store: P4Store, factors: FactorSet, scorer: LoadedScorer, span: tuple[int, int], now_ms: int
) -> RescoreReport:
    """用一版规则重算 `(span[0], span[1]]` 内的正式格（规格 5.5）。

    只用已经落库的因子值，写 `source="replay"` 的新行；线上记录一行不动，块里的历史也不会混进它们。
    """
    grid = official_grid(*span)
    rows = [row for ts_ms in grid if (row := stored_row(store, factors, ts_ms)) is not None]
    results = [score_row(row, scorer, factors) for row in rows]
    records = [_record(result, "shadow", "replay", now_ms) for result in results]
    inserted = store.insert_scores(records)
    report = RescoreReport(len(grid), len(rows), len(grid) - len(rows), inserted)
    _log.info("scores_replayed", scorer_version=scorer.rules.scorer_version,
              config_hash=scorer.config_hash, start_ms=span[0], end_ms=span[1],
              grids=report.grids, scored=report.scored, skipped=report.skipped,
              inserted=report.inserted)  # fmt: skip
    return report


def _load_shadow(settings: Settings, factors: FactorSet) -> LoadedScorer | None:
    version = settings.scorer_shadow
    if version is None:
        return None
    try:
        return load_scorer(version, factors, rules_dir=settings.p4_rules_dir)
    except Exception as exc:
        _log.exception("scorer_shadow_disabled", scorer_version=version, error=type(exc).__name__)
        return None


def build_job(settings: Settings, store: P4Store) -> ScorerJob:
    """启动时调用一次：读因子集与两版评分规则。

    线上版本读不到就抛异常，只让这一个任务停用（记 error 日志）；影子版本读不到只丢影子。

    Raises:
        RulesError: 因子集或线上评分规则读不到、内容有误。
    """
    factors = load_factors(settings.p4_rules_dir)
    live = load_scorer(settings.scorer_live, factors, rules_dir=settings.p4_rules_dir)
    shadow = _load_shadow(settings, factors)
    _log.info("scorer_job_built", symbol=store.symbol, live=settings.scorer_live,
              live_hash=live.config_hash, live_status=live.rules.status,
              shadow=None if shadow is None else shadow.rules.scorer_version)  # fmt: skip
    return ScorerJob(factors, live, shadow)
