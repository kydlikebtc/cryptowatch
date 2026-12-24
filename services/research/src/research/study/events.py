"""事件研究（P4 规格 4.5）：规则 × 方向 × 严重度 × 窗口的顺向胜率、收益与相对基准的差。

统计口径与线上「事后表现」是同一份代码（`quant.outcomes`）。事件格式的适配只许写在
`load_events` 一处；取数一律经过 `research.study._sealed`，没登记开封就用不到留出集。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from common.logging import get_logger
from quant.exchange import ExchangeError, decode_event
from quant.labels import Label
from quant.outcomes import (
    Outcome,
    OutcomeEvent,
    OutcomeRules,
    StatsRow,
    aggregate,
    baseline_stats,
    load_outcome_rules,
)
from quant.series import HOUR_MS, OFFICIAL_STEP_MS
from quant.stats.effn import non_overlapping
from research.commands import CommandContext, StudyEventsArgs
from research.errors import StudyError
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta
from research.study._event_edge import edge_test, with_edge_fdr
from research.study._event_inputs import (
    TercileCuts,
    check_split_factor,
    event_labels,
    event_span,
    events_data_hash,
    values_at,
)
from research.study._event_report import EventInput, EventSegment, SplitBy, event_body
from research.study._factor_stats import norms_of
from research.study._head import study_head
from research.study._labels import GridSample, load_grid
from research.study._rules import study_rules
from research.study._sealed import SealedData, Segment, require_panel
from research.study.report import finish_run, start_run
from research.study.splits import EMBARGO_H, Split, split_holdout

__all__ = ["EventStudy", "Tercile", "load_events", "run_study_events", "study_events"]

_log = get_logger(__name__)
Tercile = Literal["low", "mid", "high"]
_TERCILES: Final[tuple[Tercile, ...]] = ("low", "mid", "high")


@dataclass(frozen=True, slots=True)
class EventStudy:
    """一个分组在一个窗口上的统计；收益都是顺向口径，百分数。

    Attributes:
        rule_id / rule_version / dir / severity / window_h: 分组键；不同规则版本不混算。
        tercile: 切分因子的三分位；没有切分为 None。
        segment: "dev" / "holdout"。
        n / n_eff: 有标签的事件数与互不重叠的事件数。
        win_rate_pct / ci_low_pct / ci_high_pct: 顺向胜率与按 n_eff 算的 Wilson 95% 区间；
            样本不足或无方向为 None。
        avg_ret_pct / med_ret_pct / avg_mfe_pct / avg_mae_pct: 样本不足为 None。
        cluster_share_pct: 与前一次触发间隔小于窗口的占比。
        edge_pct: 平均顺向收益 − dir × 同期全部正式格的平均收益。
        edge_t / edge_p: `edge_pct` 是否为 0 的 t 与双侧 p；有效样本不够为 None。
        edge_q / edge_fdr_pass: 整个区段一起做 BH 之后的 q 与是否通过；`study_events` 先留空，由
            调用方把同一区段的全部分组凑齐后统一填。
    """

    rule_id: str
    rule_version: str
    dir: Literal[1, -1, 0]
    severity: str
    window_h: int
    tercile: Tercile | None
    segment: Literal["dev", "holdout"]
    n: int
    n_eff: int
    win_rate_pct: float | None
    ci_low_pct: float | None
    ci_high_pct: float | None
    avg_ret_pct: float | None
    med_ret_pct: float | None
    avg_mfe_pct: float | None
    avg_mae_pct: float | None
    cluster_share_pct: float | None
    edge_pct: float | None
    edge_t: float | None = None
    edge_p: float | None = None
    edge_q: float | None = None
    edge_fdr_pass: bool = False


def _decode_lines(path: Path) -> list[OutcomeEvent]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise StudyError(f"读不到事件文件 {path}: {exc}") from exc
    events: list[OutcomeEvent] = []
    for number, line in enumerate(lines, 1):
        try:
            events.append(decode_event(line))
        except ExchangeError as exc:
            _log.error("event_line_invalid", path=str(path), line=number, detail=str(exc))
            raise StudyError(f"{path} 第 {number} 行不是合法的事件: {exc}") from exc
    return events


def _usable(events: Sequence[OutcomeEvent]) -> tuple[OutcomeEvent, ...]:
    """剔除不统计的类别，按（时刻，事件 id）升序；id 不许重复。"""
    excluded = load_outcome_rules().exclude_cats
    kept = sorted((e for e in events if e.cat not in excluded), key=lambda e: (e.ts_ms, e.event_id))
    if len({event.event_id for event in kept}) != len(kept):
        raise StudyError("事件里有重复的 event_id；同一批事件只能出现一次")
    return tuple(kept)


def load_events(path: Path) -> tuple[OutcomeEvent, ...]:
    """读事件文件（交换格式），按（时刻，事件 id）升序；`system` 类事件不收。

    Raises:
        StudyError: 文件不存在、有解析不了的行（带行号），或事件 id 重复。
    """
    events = _usable(_decode_lines(path))
    _log.info("events_loaded", path=str(path), events=len(events))
    return events


def _outcomes(
    events: Sequence[OutcomeEvent],
    labels: Mapping[tuple[str, int], Label],
    windows_h: Sequence[int],
) -> list[Outcome]:
    """标签 → 线上聚合认得的结果行；研究里没有回填延迟，回填时刻取窗口走完的那一刻。"""
    return [
        Outcome(e.event_id, h, found.ret_pct, found.mfe_pct, found.mae_pct, found.entry_px,
                found.used, found.expected, e.ts_ms + h * HOUR_MS)
        for e in events
        for h in windows_h
        if (found := labels.get((e.event_id, h))) is not None
    ]  # fmt: skip


def _edge(
    found: Sequence[Label], n_eff: int, base: Sequence[Label], direction: int, window_h: int
) -> tuple[float, float] | tuple[None, None]:
    """基准差的（t，p）；基准换成与事件同一个方向。"""
    tested = edge_test(
        [direction * label.ret_pct for label in found], n_eff,
        [direction * label.ret_pct for label in base], window_h, study_rules().min_n_eff_test,
    )  # fmt: skip
    return (None, None) if tested is None else tested


def _to_studies(
    row: StatsRow,
    events: Sequence[OutcomeEvent],
    labels: Mapping[tuple[str, int], Label],
    grid_labels: Mapping[int, Sequence[Label]],
    segment: Literal["dev", "holdout"],
    tercile: Tercile | None,
) -> list[EventStudy]:
    key = (row.rule_id, row.rule_version, row.dir, row.severity)
    members = [e for e in events if (e.rule_id, e.rule_version, e.dir, e.severity) == key]
    studies: list[EventStudy] = []
    for cell in row.by_window:
        kept = [e for e in members if (e.event_id, cell.window_h) in labels]
        n_eff = len(non_overlapping([e.ts_ms for e in kept], cell.window_h * HOUR_MS))
        found = [labels[e.event_id, cell.window_h] for e in kept]
        base = grid_labels.get(cell.window_h, ())
        edge = (
            (None, None)
            if cell.edge_pct is None
            else _edge(found, n_eff, base, row.dir, cell.window_h)
        )
        studies.append(
            EventStudy(
                *key,
                window_h=cell.window_h,
                tercile=tercile,
                segment=segment,
                n=cell.filled,
                n_eff=n_eff,
                win_rate_pct=cell.win_rate_pct,
                ci_low_pct=cell.ci_low_pct,
                ci_high_pct=cell.ci_high_pct,
                avg_ret_pct=cell.avg_ret_pct,
                med_ret_pct=cell.med_ret_pct,
                avg_mfe_pct=cell.avg_mfe_pct,
                avg_mae_pct=cell.avg_mae_pct,
                cluster_share_pct=cell.cluster_share_pct,
                edge_pct=cell.edge_pct,
                edge_t=edge[0],
                edge_p=edge[1],
            )
        )
    return studies


def _one_source(events: Sequence[OutcomeEvent]) -> None:
    if len({event.source for event in events}) > 1:
        raise StudyError("live 与 replay 的事件不能混在一次研究里：两者覆盖的时段不同，也永不合并")


def study_events(
    events: Sequence[OutcomeEvent],
    labels: Mapping[tuple[str, int], Label],
    grid_labels: Mapping[int, Sequence[Label]],
    windows_h: Sequence[int],
    segment: Literal["dev", "holdout"],
    terciles: Mapping[str, Tercile] | None = None,
) -> tuple[EventStudy, ...]:
    """分组统计；样本够不够的门槛与线上同一份规则（`outcomes_v1.json` 的 `min_n`）。

    组按样本数从多到少排，组内窗口升序；切分时先 low 再 mid、high。没有标签的组也列出（n = 0）。

    Args:
        labels: （事件 id，窗口）→ 做多视角的标签；没有标签的不在里面。
        grid_labels: 窗口 → 同期全部正式格的标签，用作无条件基准。
        terciles: 事件 id → 切分因子的三分位；None 不切分。不在里面的事件（当时没有因子值）不统计。

    Raises:
        StudyError: live 与 replay 混在一起。
    """
    _one_source(events)
    if not events:
        return ()
    ordered = sorted(events, key=lambda e: (e.ts_ms, e.event_id))
    windows = tuple(sorted(windows_h))
    rules: OutcomeRules = load_outcome_rules().model_copy(update={"windows_h": windows})
    last_cell = max((label.t_ms for cells in grid_labels.values() for label in cells), default=0)
    # 研究看的是已经走完的历史：「现在」取到所有窗口都走完之后，谁都不会因为「未到期」被剔除。
    now_ms = max(ordered[-1].ts_ms, last_cell) + windows[-1] * HOUR_MS
    baseline = baseline_stats(grid_labels, now_ms, rules)
    outcomes = _outcomes(ordered, labels, windows)
    studies: list[EventStudy] = []
    for tercile in (None,) if terciles is None else _TERCILES:
        part = [e for e in ordered if terciles is None or terciles.get(e.event_id) == tercile]
        for row in aggregate(part, outcomes, baseline, now_ms, rules):
            if row.period == "all":
                studies.extend(_to_studies(row, part, labels, grid_labels, segment, tercile))
    return tuple(studies)


def _load_input(
    ctx: CommandContext, store: ResearchStore, args: StudyEventsArgs
) -> tuple[EventInput, tuple[OutcomeEvent, ...]]:
    path = args.events_file
    if path is None:
        events = _usable(store.events.events(-1, ctx.clock.now_ms()))
    else:
        events = load_events(path)
    if not events:
        raise StudyError("没有事件：先导入长回放产物，或用 --events 指定线上导出的事件文件")
    _one_source(events)
    origin: Literal["file", "r_events"] = "r_events" if path is None else "file"
    return EventInput(origin, events[0].source, len(events)), events


def _panel_for(store: ResearchStore, args: StudyEventsArgs, symbol: str) -> PanelMeta | None:
    """面板只用来定切分区间与取切分因子；两样都不需要时可以没有。"""
    if args.panel_id is None:
        if args.split_factor is not None:
            raise StudyError("按因子切分需要同时给出面板")
        return None
    meta, factors = require_panel(store, args.panel_id)
    if args.split_factor is not None:
        check_split_factor(factors, args.split_factor)
    if meta.symbol != symbol:
        raise StudyError(f"面板 {meta.panel_id} 是 {meta.symbol} 的，事件研究的标的是 {symbol}")
    return meta


def _study_segment(
    data: SealedData,
    span: tuple[Segment, int, int],
    grid: GridSample,
    events: Sequence[OutcomeEvent],
    values: Mapping[str, float],
    cuts: TercileCuts | None,
) -> EventSegment:
    """一个区段：先出不切分的总表，给了切点再接三分位分表。"""
    segment, start, end = span
    chosen = data.events(tuple(events), start, end)
    windows = tuple(grid.labels)
    coverage = study_rules().label.min_coverage
    found = event_labels(grid.bars, chosen, windows, coverage)
    base = {window_h: tuple(cells.values()) for window_h, cells in grid.labels.items()}
    studies = study_events(chosen, found.labels, base, windows, segment)
    if cuts is not None:
        names: dict[str, Tercile] = {key: cuts.name(value) for key, value in values.items()}
        studies += study_events(chosen, found.labels, base, windows, segment, names)
    studies = with_edge_fdr(studies, study_rules().fdr_q)
    without = 0 if cuts is None else len(chosen) - len(values)
    result = EventSegment(segment, len(chosen), without, found, base, studies)
    _log.info("event_segment_studied", segment=segment, events=len(chosen), groups=len(studies),
              tested=result.n_tested, edge_tested=result.n_edge_tested,
              edge_passed=sum(study.edge_fdr_pass for study in studies),
              without_tercile=without)  # fmt: skip
    return result


def _dropped(
    events: Sequence[OutcomeEvent], split: Split, used: Sequence[EventSegment]
) -> dict[str, int]:
    """没参与统计的事件各有多少；三类加上用到的恰好等于全部。"""
    held = sum(split.holdout_from_ms <= e.ts_ms <= split.holdout_to_ms for e in events)
    outside = sum(not split.dev_from_ms <= e.ts_ms <= split.holdout_to_ms for e in events)
    sealed = held if len(used) == 1 else 0
    studied = sum(result.events for result in used)
    embargo = len(events) - outside - sealed - studied
    return {"outside": outside, "embargo": embargo, "sealed": sealed}


def _study_all(
    data: SealedData, args: StudyEventsArgs, events: Sequence[OutcomeEvent]
) -> tuple[list[EventSegment], dict[int, bool], SplitBy | None]:
    """逐区段研究；三分位切点在开发区定下，留出集沿用。"""
    results: list[EventSegment] = []
    above: dict[int, bool] = {}
    cuts: TercileCuts | None = None
    factor_id, panel_id = args.split_factor, args.panel_id
    for span in data.spans():
        _, start, end = span
        grid = load_grid(data, study_rules(), args.windows_h, start, end)
        above |= grid.above
        values: dict[str, float] = {}
        if factor_id is not None and panel_id is not None:
            norms = norms_of(factor_id, data.rows(panel_id, start, end))
            values = values_at(data.events(tuple(events), start, end), norms)
            cuts = cuts or TercileCuts.fit(tuple(values.values()))
        results.append(_study_segment(data, span, grid, events, values, cuts))
    split_by = None if cuts is None or factor_id is None else SplitBy(factor_id, cuts)
    return results, above, split_by


def _run(ctx: CommandContext, store: ResearchStore, args: StudyEventsArgs) -> None:
    rules, windows, symbol = study_rules(), args.windows_h, ctx.settings.symbol
    source, events = _load_input(ctx, store, args)
    meta = _panel_for(store, args, symbol)
    start, end = event_span(events) if meta is None else (meta.from_ms, meta.to_ms)
    split = split_holdout(start, end, embargo_h=max(EMBARGO_H, *windows))
    until = split.holdout_to_ms + max(windows) * HOUR_MS
    digest = events_data_hash(store, symbol, rules.label, events, meta, until)
    params = {"input": source.origin, "windows_h": list(windows), "panel_id": args.panel_id,
              "split_factor": args.split_factor, "study_rules": rules.rule_version}  # fmt: skip
    run = start_run(ctx, store, "events", digest, params, unseal_holdout=args.unseal_holdout)
    data = SealedData(store, ResearchReader(store.series, symbol), split, run)
    results, above, split_by = _study_all(data, args, events)
    spans = data.spans()
    head = study_head(
        store,
        run,
        span_ms=(spans[0][1], spans[-1][2]),
        n_bars=sum((last - first) // OFFICIAL_STEP_MS + 1 for _, first, last in spans),
        windows_h=windows,
        above=above,
        n_hypotheses=sum(result.n_tested for result in results),
    )
    opens = (head.holdout_opens, head.holdout_opens_all)
    dropped = _dropped(events, split, results)
    body = event_body(source, args.panel_id, split, dropped, split_by, results, rules, opens)
    finish_run(ctx, store, run, head, body)


def run_study_events(ctx: CommandContext, args: StudyEventsArgs) -> int:
    """`study events` 命令。不带开封参数时只用开发区；给了面板就按面板的区间切分。

    Raises:
        StudyError: 没有事件、live 与 replay 混在一起、面板不存在、切分因子不在面板里，
            或样本不足以切分。
    """
    if not args.windows_h:
        raise StudyError("至少要给一个统计窗口")
    store = open_store(ctx.settings.db_url)
    try:
        _run(ctx, store, args)
    finally:
        store.close()
    return 0
