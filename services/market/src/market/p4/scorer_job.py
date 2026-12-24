"""评分任务（规格 5.4 / 5.5 / 9.1）：面板落库后打分，写 `p4_score_values`，出 `score` 块。

- 只有正式格落库；其余整点是线上版本的预览，只出现在块里。
- 正式格的面板可能晚到（见 `panel_job`）：来了就打分，不等当前整点的预览，过了这一格的也照补。
- 线上与影子版本各用自己绑定的因子集，从同一张因子表里拼行、各算各的。影子从加载、打分到落库，
  哪一步出错都只丢掉影子那一节。
- 只追加：库里已有的分数不改写。重算结果不同说明代码在同一个 `config_hash` 下变了，记 error 日志。
- 分数为 null 表示有数据的权重不够，照样落库（缺口要能解释），但不进历史曲线。
- 页面的因子表显示面板那一套因子。刚换因子集、新因子还没算好的那几轮，先用线上绑定的那一套出块，
  补齐了再出一次。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import ScoreBlock, ScorePoint, ScorePreview, ScoreView, ShadowTrack
from market.config import Settings
from market.p4.api import NOTHING, CycleCtx, JobResult, P4Deps
from market.p4.owed_slots import MAX_OWED_MS
from market.p4.panel_job import hour_grid, load_factors, official_of, row_of
from market.p4.score_evidence import read_evidence
from market.p4.score_rules import BoundScorer, check_panel, load_bound
from market.p4.score_track import ScoreTrack, build_track
from market.p4.score_view import (
    disclosure,
    factor_rows,
    history_points,
    replayed_points,
    score_range,
    view,
)
from market.p4.storage import P4Store, ScoreRecord, ScoreRole, ScoreSource
from quant.evidence import Evidence
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorValue
from quant.scorer.model import LoadedScorer
from quant.scorer.score import ScoreResult, score_row
from quant.series import DAY_MS, official_grid

__all__ = ["RescoreReport", "ScorerJob", "build_job", "rescore"]

_log = get_logger(__name__)
_BLOCK: Final = "score"
_HISTORY_MS: Final = 30 * DAY_MS
"""历史曲线与分位区间的长度，契约字段 `history` / `range_30d` 规定为 30 日。"""
_LATE_MS: Final = MAX_OWED_MS + DAY_MS
"""往回看多久、有没有晚到的正式格：面板最多欠这么久，多留一天余量。"""


@dataclass(frozen=True, slots=True)
class _Cell:
    """一格已经落库的全部取值，以及从中拼出的、线上那一版绑定的面板行。"""

    found: tuple[FactorValue, ...]
    row: PanelRow

    @property
    def ts_ms(self) -> int:
        return self.row.ts_ms


@dataclass(frozen=True, slots=True)
class _Scored:
    """一格的打分结果；`shadow` 为 None 表示没有影子版本，或影子这一格没算成。"""

    live: ScoreResult
    shadow: ScoreView | None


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


def _cell(store: P4Store, live: BoundScorer, ts_ms: int) -> _Cell | None:
    """线上绑定的整套因子都落了库才有。"""
    found = store.factor_row(ts_ms)
    row = live.full_row(store.symbol, ts_ms, found)
    return None if row is None else _Cell(found, row)


def _unscored(store: P4Store, live: BoundScorer, slot_ms: int) -> tuple[_Cell, ...]:
    """到 `slot_ms` 为止有面板、却还没有任何线上分数的正式格，升序。

    只看有没有线上身份的分数，不问是哪一版：旧版本已经打过的格，换版之后不拿新版本补打。
    """
    start_ms = slot_ms - _LATE_MS
    done = {r.ts_ms for r in store.scores(start_ms, slot_ms, source="live") if r.role == "live"}
    waiting = (ts_ms for ts_ms in official_grid(start_ms, slot_ms) if ts_ms not in done)
    return tuple(cell for ts_ms in waiting if (cell := _cell(store, live, ts_ms)) is not None)


def _replayed(store: P4Store, scorer: LoadedScorer, slot_ms: int) -> tuple[ScorePoint, ...]:
    """同一套规则在近 30 日里事后补算的点；当时有记录的格不重复给。"""
    start_ms = slot_ms - _HISTORY_MS
    rows = store.scores(
        start_ms, slot_ms, scorer_version=scorer.rules.scorer_version, source="replay"
    )
    same = [row for row in rows if row.config_hash == scorer.config_hash]
    recorded = {row.ts_ms for row in _live_rows(store, scorer, start_ms, slot_ms)} if same else ()
    return replayed_points(same, recorded)


# ---------------------------------------------------------------- 任务
class ScorerJob:
    """见模块说明。只在计算线程里用，不加锁。游标只在内存里：重启后第一轮就重新出块。"""

    name = "scorer"

    def __init__(
        self, panel: FactorSet, live: BoundScorer, shadow: BoundScorer | None, *,
        evidence: Evidence | None, track: ScoreTrack | None,
    ) -> None:  # fmt: skip
        """
        Args:
            panel: 面板算的因子集，页面因子表显示的就是它。
            evidence: 长历史检验的结论；读不到为 None。
            track: 影子对照；没有影子版本、或收益口径读不到时为 None。
        """
        self._panel = panel
        self._live = live
        self._shadow = shadow
        self._evidence = evidence
        self._track = track
        self._cursor = -1
        self._shown = (-1, "")
        self._previewed_ms = -1
        self._since_ms: int | None = None

    def due(self, now_ms: int) -> bool:
        """本小时的预览还没出过。晚到的正式格都在它之前落库，所以也包括在内。"""
        return hour_grid(now_ms) > self._cursor

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        """给有了面板的正式格打分、落库、出块；没有新东西就等下一轮。"""
        store, grid_ms = deps.store, hour_grid(ctx.now_ms)
        slot_ms = official_of(grid_ms)
        late = _unscored(store, self._live, slot_ms)
        official = _cell(store, self._live, slot_ms) or (late[-1] if late else None)
        current = _cell(store, self._live, grid_ms)
        if official is None or not self._is_news(official, current, grid_ms):
            _log.debug("scorer_waiting_for_panel", grid_ms=grid_ms, slot_ms=slot_ms,
                       official=official is not None, current=current is not None)  # fmt: skip
            return NOTHING
        for cell in late:
            if cell.ts_ms < official.ts_ms:
                self._score(store, cell, ctx.now_ms)
        scored = self._score(store, official, ctx.now_ms)
        preview = None if current is None or slot_ms == grid_ms else self._preview(current)
        block = self._block(deps, official, scored, preview, ctx)
        self._mark(official, current, grid_ms)
        self._report(scored.live, block)
        return JobResult(extra={_BLOCK: block})

    # ------------------------------------------------------------ 出不出块
    def _table(self, cell: _Cell) -> tuple[PanelRow, FactorSet]:
        """因子表用的那一行：面板那一套；新因子还没补上时退回线上绑定的那一套。"""
        row = row_of(cell.row.symbol, cell.ts_ms, cell.found, self._panel)
        return (cell.row, self._live.factors) if row is None else (row, self._panel)

    def _is_news(self, official: _Cell, current: _Cell | None, grid_ms: int) -> bool:
        """有没有值得再出一次块的东西：更新的正式格、补齐了的因子表，或当前整点的第一次预览。"""
        shown_ms, shown_set = self._shown
        if official.ts_ms != shown_ms:
            return official.ts_ms > shown_ms or current is not None
        if self._table(official)[0].factor_set_version != shown_set:
            return True
        return current is not None and self._previewed_ms != grid_ms

    def _mark(self, official: _Cell, current: _Cell | None, grid_ms: int) -> None:
        """记下这次出了什么；当前整点的面板整套都齐了，这个小时才算完。"""
        self._shown = (official.ts_ms, self._table(official)[0].factor_set_version)
        if current is None:
            return
        self._previewed_ms = grid_ms
        if self._table(current)[1] is self._panel:
            self._cursor = grid_ms

    # ------------------------------------------------------------ 打分
    def _score(self, store: P4Store, cell: _Cell, now_ms: int) -> _Scored:
        """一格的线上与影子分数，都落库。"""
        live = score_row(cell.row, self._live.scorer, self._live.factors)
        _persist(store, self._live.scorer, live, "live", now_ms)
        return _Scored(live, self._shadow_view(store, cell, now_ms))

    def _shadow_view(self, store: P4Store, cell: _Cell, now_ms: int) -> ScoreView | None:
        """影子版本的一节；任何一步出错都返回 None，不影响线上。"""
        bound = self._shadow
        if bound is None:
            return None
        try:
            row = bound.scoring_row(store.symbol, cell.ts_ms, cell.found)
            if row is None:
                _log.info("scorer_shadow_waiting", ts_ms=cell.ts_ms, scorer_version=bound.version,
                          factor_set_version=bound.factors.factor_set_version)  # fmt: skip
                return None
            result = score_row(row, bound.scorer, bound.factors)
            _persist(store, bound.scorer, result, "shadow", now_ms)
            return view(result, bound, self._evidence)
        except Exception as exc:
            _log.exception("scorer_shadow_failed", ts_ms=cell.ts_ms, error=type(exc).__name__,
                           scorer_version=bound.version)  # fmt: skip
            return None

    def _preview(self, cell: _Cell) -> ScorePreview:
        result = score_row(cell.row, self._live.scorer, self._live.factors)
        return ScorePreview(
            as_of_ms=cell.ts_ms, score=result.score, band=result.band, coverage=result.coverage
        )

    # ------------------------------------------------------------ 拼块
    def _block(
        self, deps: P4Deps, cell: _Cell, scored: _Scored, preview: ScorePreview | None,
        ctx: CycleCtx,
    ) -> ScoreBlock:  # fmt: skip
        store, slot_ms = deps.store, cell.ts_ms
        live = self._live
        history = history_points(_live_rows(store, live.scorer, slot_ms - _HISTORY_MS, slot_ms))
        table, factors = self._table(cell)
        has_shadow = scored.shadow is not None
        return ScoreBlock(
            symbol=store.symbol, as_of_ms=slot_ms, factor_set_version=table.factor_set_version,
            live=view(scored.live, live, self._evidence), shadow=scored.shadow, preview=preview,
            history=history, range_30d=score_range(history),
            factors=factor_rows(table, factors.by_id(), scored.live, self._evidence),
            disclosure=disclosure(
                live, self._evidence, since_ms=self._live_since(store, ctx.now_ms),
                now_ms=ctx.now_ms, has_shadow=has_shadow,
            ),
            shadow_track=self._compare(deps, slot_ms, ctx.now_ms) if has_shadow else None,
            replayed=_replayed(store, live.scorer, slot_ms),
        )  # fmt: skip

    def _compare(self, deps: P4Deps, slot_ms: int, now_ms: int) -> ShadowTrack | None:
        """影子对照；出错只丢掉这一节。"""
        if self._shadow is None or self._track is None:
            return None
        try:
            ours, theirs = (
                _live_rows(deps.store, bound.scorer, 0, slot_ms)
                for bound in (self._live, self._shadow)
            )
            return self._track.build(ours, theirs, deps.reader, now_ms)
        except Exception as exc:
            _log.exception("score_track_failed", slot_ms=slot_ms, error=type(exc).__name__,
                           scorer_version=self._shadow.version)  # fmt: skip
            return None

    def _live_since(self, store: P4Store, now_ms: int) -> int:
        """这一版第一次以线上身份落库的时刻；当影子的日子不算。还没有过就从现在算起。"""
        if self._since_ms is None:
            rows = _live_rows(store, self._live.scorer, 0, now_ms)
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
            shadow_days=None if block.shadow_track is None else block.shadow_track.days,
            preview=None if block.preview is None else block.preview.score,
            factor_set_version=block.factor_set_version, factors=len(block.factors),
            tested=sum(row.evidence is not None for row in block.factors),
            replayed=len(block.replayed),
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
    只要求打分用得到的因子都在：换因子集之前落库的格，新版评分也能补算。
    """
    grid = official_grid(*span)
    bound = BoundScorer(scorer, factors)
    rows = [
        row for ts_ms in grid
        if (row := bound.scoring_row(store.symbol, ts_ms, store.factor_row(ts_ms))) is not None
    ]  # fmt: skip
    results = [score_row(row, scorer, factors) for row in rows]
    records = [_record(result, "shadow", "replay", now_ms) for result in results]
    inserted = store.insert_scores(records)
    report = RescoreReport(len(grid), len(rows), len(grid) - len(rows), inserted)
    _log.info("scores_replayed", scorer_version=scorer.rules.scorer_version,
              config_hash=scorer.config_hash, start_ms=span[0], end_ms=span[1],
              grids=report.grids, scored=report.scored, skipped=report.skipped,
              inserted=report.inserted)  # fmt: skip
    return report


def _load(version: str, settings: Settings, panel: FactorSet) -> BoundScorer:
    """按版本名加载，并核对面板算着它要的每个因子。

    Raises:
        RulesError: 读不到、内容有误，或面板算不出它绑定的因子。
    """
    folder = settings.p4_rules_dir
    bound = load_bound(version, scorer_dir=folder, factors_dir=folder)
    check_panel(bound, panel)
    return bound


def _load_shadow(settings: Settings, panel: FactorSet) -> BoundScorer | None:
    version = settings.scorer_shadow
    if version is None:
        return None
    try:
        return _load(version, settings, panel)
    except Exception as exc:
        _log.exception("scorer_shadow_disabled", scorer_version=version, error=type(exc).__name__)
        return None


def build_job(settings: Settings, store: P4Store) -> ScorerJob:
    """启动时调用一次：读面板的因子集、两版评分规则（各带自己绑定的因子集）与检验结论。

    线上版本读不到就抛异常，只让这一个任务停用（记 error 日志）；影子版本读不到只丢影子，
    检验结论读不到只是页面上显示未知。

    Raises:
        RulesError: 因子集或线上评分规则读不到、内容有误，或两者对不上。
    """
    folder = settings.p4_rules_dir
    panel = load_factors(folder)
    live = _load(settings.scorer_live, settings, panel)
    shadow = _load_shadow(settings, panel)
    evidence = read_evidence(folder)
    track = None if shadow is None else build_track(store, folder)
    _log.info("scorer_job_built", symbol=store.symbol, live=live.version,
              live_hash=live.scorer.config_hash, live_status=live.scorer.rules.status,
              live_factors=live.factors.factor_set_version, panel=panel.factor_set_version,
              shadow=None if shadow is None else shadow.version,
              shadow_hash=None if shadow is None else shadow.scorer.config_hash,
              shadow_factors=None if shadow is None else shadow.factors.factor_set_version,
              evidence=None if evidence is None else evidence.run_id)  # fmt: skip
    return ScorerJob(panel, live, shadow, evidence=evidence, track=track)
