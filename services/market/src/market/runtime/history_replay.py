"""历史回放（P2 规格第 6 节）：`python -m market history-replay --from … --to … [--out …]`。

用库里的历史按固定步长推进，每一步调用与线上完全相同的计算器与哨兵引擎（同一个 `Runner`），
只给它那一刻之前已收盘 / 已采到的数据。从数据起点开始预热，只输出 `[from, to]` 内的结果。
不写库、不发布、不推送；输出里不含任何墙上时钟，所以同一段数据回放两次逐字节相同。

输出为 JSON Lines（键排序、紧凑），每行一个对象，按时间升序；同一步内的顺序固定为
box（4h、1h）→ wave → pivot（small、mid、large）→ event，最后一行是汇总：

- `{"type":"box","timeframe","ts_ms","in_range","start_ms","high","low","breakout"}`：
  某周期的箱体或破位状态变了（箱体成立 / 被破位、TP 命中、破位失败、跟踪结束）；
- `{"type":"wave","ts_ms","phase","phase_code","dir","label"}`：波段阶段切换；
- `{"type":"pivot","ts_ms","level","timeframe","kind","price","extreme_ms","confirmed_ms",
  "context"}`：新确认的拐点；`context` 是确认那一刻的盘面（契约 `PivotContext`），一项都没有为
  null；
- `{"type":"event","ts_ms","event":{…SentinelEvent…}}`：哨兵事件；
- `{"type":"summary",…}`：步数、各规则事件数、重复数、因缺数据而跳过的规则（`skipped_rules` 整段缺
  数据种类、`partly_skipped_rules` 只在部分步缺，缺的区间在 `skipped_ranges`；`starved_rules`
  数据种类在但历史太短而不可能触发）、箱体数量与持续时间分布。

基差、强平、期权痛点按时刻从库里取（见 `p2.history_extras`）；经济日历、日度宏观与数据源健康没有
历史，依赖它们的规则恒在 `skipped_rules` 里。回放按步长抽查：强平规则看的是每一步之前五分钟，步长
比它长时两步之间的放量看不到，要连续覆盖就把 `--step-min` 设成 5。
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, TextIO

from common.logging import get_logger
from contract import PivotsBlock, RangeInfo, SentinelEvent, WaveInfo
from market.calc.states import ClosedBox
from market.domain import Venue
from market.domain_p2 import TIMEFRAME_MS
from market.ports import Store
from market.rules.structure_model import StructureRules
from market.runtime.p2.bootstrap import history_params
from market.runtime.p2.calcs import Calcs
from market.runtime.p2.events import MemoryEventLog
from market.runtime.p2.history import History, load_history
from market.runtime.p2.history_extras import ExtrasParams, HistoryExtras
from market.runtime.p2.history_reach import Gaps, Reach
from market.runtime.p2.pivot_contexts import PivotContexts
from market.runtime.p2.runner import RoundResult, Runner, no_extras, step_times, walk
from market.runtime.p2.states import P2States, init_states
from market.runtime.tuning import HOUR_MS, MINUTE_MS, Tuning
from market.sentinel.registry import Registry
from market.sentinel.types import DataKind, EngineCfg

__all__ = ["HistoryReplayError", "ReplayWindow", "run_history_replay", "starved_rules"]

_log = get_logger(__name__)
_TIMEFRAMES: Final = ("4h", "1h")
_PROGRESS_STEPS: Final = 1000
_KIND_TRAPS: Final = "traps"


class HistoryReplayError(Exception):
    """回放无法进行：区间不合法，或库里没有可回放的历史。"""


@dataclass(frozen=True, slots=True)
class ReplayWindow:
    """回放区间 `[from_ms, to_ms]`（UTC 毫秒）与步长。"""

    from_ms: int
    to_ms: int
    step_min: int

    def __post_init__(self) -> None:
        if self.to_ms < self.from_ms:
            raise HistoryReplayError("--to 不能早于 --from")


def starved_rules(
    oi_times: Mapping[Venue, Sequence[int]], rules: StructureRules, registry: Registry, end_ms: int
) -> dict[str, str]:
    """数据种类具备、但历史太短而**不可能**触发的规则 → 原因（免得把「没数据」读成「没事」）。

    目前只有依赖套单的规则：套单要先攒够 `traps.oi_min_samples` 根 K 线的 OI 增量样本。各场所
    `end_ms` 之前的 OI 快照跨度都不足这么长时，这些规则在整段回放里都不会有候选。

    Args:
        oi_times: 场所 → 该所 OI 快照时刻（升序）。
        end_ms: 回放实际走到的时刻；之后的快照不算。
    """
    cfg = rules.traps
    need_ms = cfg.oi_min_samples * TIMEFRAME_MS[cfg.timeframe]
    spans = [max(0, min(times[-1], end_ms) - times[0]) for times in oi_times.values() if times]
    span_ms = max(spans, default=0)
    if span_ms >= need_ms:
        return {}
    reason = (
        f"OI 历史只有 {span_ms / HOUR_MS:.1f} 小时，"
        f"套单的分位样本至少要 {need_ms / HOUR_MS:.0f} 小时"
    )
    return {spec.rule_id: reason for spec in registry.specs if _KIND_TRAPS in spec.needs}


def _line(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _box_view(info: RangeInfo) -> dict[str, Any]:
    brk = info.breakout
    return {
        "in_range": info.in_range,
        "start_ms": info.start_ms,
        "high": info.high,
        "low": info.low,
        "breakout": None
        if brk is None
        else {
            "dir": brk.dir, "brk_px": brk.brk_px, "brk_ms": brk.brk_ms, "tp1": brk.tp1,
            "tp2": brk.tp2, "vol_tag": brk.vol_tag, "tp1_hit": brk.tp1_hit,
            "tp2_hit": brk.tp2_hit, "failed": brk.failed,
        },
    }  # fmt: skip


def _wave_view(wave: WaveInfo) -> dict[str, Any]:
    phase = wave.wave
    return {
        "phase": phase.phase, "phase_code": phase.phase_code, "dir": phase.dir,
        "label": phase.phase_label,
    }  # fmt: skip


@dataclass(slots=True)
class _Tracker:
    """上一步的箱体 / 波段 / 拐点视图：只在它们变了的那一步出一行。"""

    boxes: dict[str, dict[str, Any]] = field(default_factory=dict)
    wave: dict[str, Any] | None = None
    pivots: set[tuple[str, str, int]] = field(default_factory=set)
    ended: dict[str, int] = field(default_factory=dict)
    durations: dict[str, list[float]] = field(default_factory=lambda: {"4h": [], "1h": []})

    def _box_lines(self, result: RoundResult, emit: bool) -> Iterator[dict[str, Any]]:
        infos = {"4h": result.out.range_4h, "1h": result.out.range_1h}
        for timeframe in _TIMEFRAMES:
            info = infos[timeframe]
            if info is None:
                continue
            view = _box_view(info)
            if self.boxes.get(timeframe) != view and emit:
                yield {"type": "box", "timeframe": timeframe, "ts_ms": result.out.now_ms, **view}
            self.boxes[timeframe] = view

    def _pivot_lines(
        self, block: PivotsBlock | None, t_ms: int, emit: bool
    ) -> Iterator[dict[str, Any]]:
        for level in () if block is None else block.levels:
            for point in level.confirmed:
                key = (level.level, point.kind, point.extreme_ms)
                if key in self.pivots:
                    continue
                self.pivots.add(key)
                if emit:
                    yield {
                        "type": "pivot", "ts_ms": t_ms, "level": level.level,
                        "timeframe": level.timeframe, "kind": point.kind, "price": point.price,
                        "extreme_ms": point.extreme_ms, "confirmed_ms": point.confirmed_ms,
                        "context": None if point.context is None else point.context.model_dump(),
                    }  # fmt: skip

    def _note_closed(self, states: P2States, emit: bool) -> None:
        """记下回放区间内结束的箱体的持续时间（汇总用）。"""
        boxes = {"4h": states.box_4h.range.closed, "1h": states.box_1h.range.closed}
        for timeframe, closed in boxes.items():
            last: ClosedBox | None = closed[-1] if closed else None
            if last is None or self.ended.get(timeframe) == last.end_ms:
                continue
            self.ended[timeframe] = last.end_ms
            if emit:
                self.durations[timeframe].append(last.duration_h)

    def lines(self, result: RoundResult, emit: bool) -> Iterator[dict[str, Any]]:
        """这一步的状态变化行；`emit=False`（预热期）时只更新记录、不出行。"""
        t_ms = result.out.now_ms
        yield from self._box_lines(result, emit)
        wave = None if result.out.wave is None else _wave_view(result.out.wave)
        if wave is not None:
            if self.wave != wave and emit:
                yield {"type": "wave", "ts_ms": t_ms, **wave}
            self.wave = wave
        yield from self._pivot_lines(result.out.pivots, t_ms, emit)
        self._note_closed(result.states, emit)


def _distribution(hours: list[float]) -> dict[str, Any]:
    if not hours:
        return {"count": 0, "duration_h": None}
    return {
        "count": len(hours),
        "duration_h": {
            "min": min(hours), "median": statistics.median(hours),
            "mean": statistics.fmean(hours), "max": max(hours),
        },
    }  # fmt: skip


@dataclass(slots=True)
class _Totals:
    """汇总用的计数。"""

    steps: int = 0
    by_rule: Counter[str] = field(default_factory=Counter)
    by_cat: Counter[str] = field(default_factory=Counter)
    keys: Counter[str] = field(default_factory=Counter)
    lines: Counter[str] = field(default_factory=Counter)
    gaps: Gaps = field(default_factory=Gaps)

    def summary(
        self, window: ReplayWindow, tracker: _Tracker, versions: Mapping[str, str],
        data: tuple[int, int], starved: Mapping[str, str],
    ) -> dict[str, Any]:  # fmt: skip
        always = sorted(rule for rule, n in self.gaps.steps.items() if n == self.steps)
        partly = sorted(rule for rule, n in self.gaps.steps.items() if n < self.steps)
        return {
            "type": "summary",
            "from_ms": window.from_ms,
            "to_ms": window.to_ms,
            "step_min": window.step_min,
            "data_from_ms": data[0],
            "data_to_ms": data[1],
            "steps": self.steps,
            "events": {
                "total": sum(self.by_rule.values()),
                "by_rule": dict(sorted(self.by_rule.items())),
                "by_cat": dict(sorted(self.by_cat.items())),
                "duplicates": sum(n - 1 for n in self.keys.values() if n > 1),
            },
            "state_changes": dict(sorted(self.lines.items())),
            "skipped_rules": always,
            "partly_skipped_rules": partly,
            "skipped_ranges": {rule: self.gaps.ranges(rule) for rule in partly},
            "starved_rules": dict(sorted(starved.items())),
            "boxes": {tf: _distribution(tracker.durations[tf]) for tf in _TIMEFRAMES},
            "rule_versions": dict(versions),
        }


def _skipped(calcs: Calcs, available: frozenset[DataKind]) -> tuple[str, ...]:
    """这一步因缺数据而没求值的规则；宏观哨兵那一组恒在其中（经济日历没有历史）。"""
    return (*calcs.registry.skipped(available), *calcs.macro_registry.skipped(available))


@dataclass(slots=True)
class _Writer:
    """把每一步写成若干行，同时累计汇总要用的数。"""

    calcs: Calcs
    out: TextIO
    from_ms: int
    reach: Reach
    tracker: _Tracker = field(default_factory=_Tracker)
    totals: _Totals = field(default_factory=_Totals)

    def _event(self, event: SentinelEvent) -> None:
        self.totals.by_rule[event.rule_id] += 1
        self.totals.by_cat[event.cat] += 1
        self.totals.keys[event.dedup_key] += 1
        row = {"type": "event", "ts_ms": event.ts_ms, "event": event.model_dump(mode="json")}
        self.out.write(_line(row) + "\n")

    def step(self, result: RoundResult) -> None:
        """写一步；预热期（`from_ms` 之前）只更新记录，不出行、不计数。"""
        now_ms, totals = result.out.now_ms, self.totals
        emit = now_ms >= self.from_ms
        for row in self.tracker.lines(result, emit):
            totals.lines[row["type"]] += 1
            self.out.write(_line(row) + "\n")
        if not emit:
            return
        totals.steps += 1
        totals.gaps.note(now_ms, _skipped(self.calcs, result.snapshot.available))
        self.reach.note(result.snapshot)
        for event in result.events:
            self._event(event)
        if totals.steps % _PROGRESS_STEPS == 0:
            _log.info("history_replay_progress", steps=totals.steps, at_ms=now_ms)


def _replay_span(history: History, window: ReplayWindow) -> tuple[int, int]:
    """（从哪一刻开始预热, 实际走到哪一刻）。"""
    first_ms, last_ms = history.first_ms, history.last_ms
    if first_ms is None or last_ms is None:
        raise HistoryReplayError("库里没有主序列的 1m K 线，无法回放")
    end_ms = min(window.to_ms, last_ms)
    if end_ms < window.from_ms:
        raise HistoryReplayError("回放区间内没有数据（库里的历史在 --from 之前就结束了）")
    return first_ms, end_ms


def run_history_replay(
    store: Store, calcs: Calcs, rules: StructureRules, cfg: EngineCfg, symbol: str,
    window: ReplayWindow, tuning: Tuning, out: TextIO, *, extras: ExtrasParams | None = None,
) -> dict[str, Any]:  # fmt: skip
    """回放并把结果逐行写到 `out`，返回汇总（也是输出的最后一行）。

    Args:
        extras: 基差、强平、期权三类输入的口径；None 表示不取，依赖它们的规则整段跳过。

    Raises:
        HistoryReplayError: 库里没有主序列的 1m 条，或区间内没有任何一步。
        Exception: 计算器 / 规则抛出的异常原样上抛（回放不许悄悄少算）。
    """
    history = load_history(store, rules, symbol, history_params(window.to_ms, tuning))
    first_ms, end_ms = _replay_span(history, window)
    inputs = no_extras if extras is None else HistoryExtras(store, symbol, cfg, extras, end_ms).at
    runner = Runner(calcs, rules, cfg, symbol, contexts=PivotContexts(store, rules, symbol))
    writer = _Writer(calcs, out, window.from_ms, Reach(cfg))
    times = step_times(first_ms, end_ms, window.step_min * MINUTE_MS)
    _log.info("history_replay_started", from_ms=window.from_ms, to_ms=end_ms, warmup_from=first_ms)
    for result in walk(
        runner, history, init_states(calcs, rules), times, MemoryEventLog(),
        isolate=False, extras=inputs,
    ):  # fmt: skip
        writer.step(result)
    versions = {"structure": rules.rule_version, "sentinels": cfg.rule_version}
    starved = {
        **starved_rules(history.oi_times, rules, calcs.registry, end_ms),
        **writer.reach.starved(),
    }
    data = (first_ms, history.last_ms or end_ms)
    summary = writer.totals.summary(window, writer.tracker, versions, data, starved)
    out.write(_line(summary) + "\n")
    _log.info(
        "history_replay_done",
        steps=summary["steps"],
        events=summary["events"]["total"],
        skipped_rules=summary["skipped_rules"],
        partly_skipped_rules=summary["partly_skipped_rules"],
        starved_rules=sorted(starved),
    )
    return summary
