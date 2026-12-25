"""一轮「采集 →（P2 状态准备）→ 计算 → 新事件入推送队列 → 发布 → 清理」，以及各块的周期簿记。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from common.clock import Clock
from common.logging import get_logger
from contract import BlockEnvelope, OptionsBlock, build_envelope
from market.domain import HtfInterval, LastPrice, SourceHealth
from market.p4.link import P4Link
from market.ports import Store
from market.rules import MarketRules
from market.runtime.barcache import BarCache
from market.runtime.collect import DVOL_HISTORY, CollectPlan, CollectReport, collect_round
from market.runtime.compute import ComputeRequest, ComputeResult, compute_blocks
from market.runtime.health import gather_health
from market.runtime.inputs import Reader
from market.runtime.p2.pipeline import BLOCK_PIVOTS, BLOCK_SENTINELS
from market.runtime.p2.service import P2Service
from market.runtime.sources import Sources
from market.runtime.status import CycleStatus, write_status
from market.runtime.tuning import DAY_MS, PRIMARY_VENUE, Tuning
from market.storage import StorageError
from publish import Publisher, read_vitals

__all__ = ["Cadences", "CycleReport", "CycleState", "Service"]

_log = get_logger(__name__)
_MS_PER_S = 1000
_OPTIONS_VENUE = "deribit"


@dataclass(frozen=True, slots=True)
class Cadences:
    """各档周期（秒）：主周期、期权、宏观，以及 P2 的拐点块与事件流块。"""

    main_s: int
    options_s: int
    macro_s: int
    pivots_s: int = 900
    sentinels_s: int = 60

    def for_block(self, block: str) -> int:
        """信封里的 `cadence_s`。"""
        special = {
            "options": self.options_s,
            "macro": self.macro_s,
            BLOCK_PIVOTS: self.pivots_s,
            BLOCK_SENTINELS: self.sentinels_s,
        }
        return special.get(block, self.main_s)


@dataclass(frozen=True, slots=True)
class CycleState:
    """跨轮次的状态（不可变，每轮替换）。

    Attributes:
        options_done_ms / macro_done_ms: 最近一次**成功**完成期权 / 宏观采集与计算的时刻；
            失败的轮次不更新，下一个主周期就重试。
        options: 最近一次算出的 options 块（market 的期权 KPI 与 ladder 用）。
        collected_ms / published_ms: 最近一次采集成功 / 全部块发布成功的轮次时刻（探活用）。
        pivots_done_ms / sentinels_done_ms: 最近一次成功发布拐点块 / 事件流块的时刻。
        dvol_history_done_ms: 最近一次拉到 DVOL 日度历史的时刻。
    """

    options_done_ms: int | None = None
    macro_done_ms: int | None = None
    options: OptionsBlock | None = None
    collected_ms: int | None = None
    published_ms: int | None = None
    pivots_done_ms: int | None = None
    sentinels_done_ms: int | None = None
    dvol_history_done_ms: int | None = None


@dataclass(frozen=True, slots=True)
class CycleReport:
    """一轮的结果摘要。"""

    blocks: tuple[str, ...]
    failed: tuple[str, ...]
    published: bool
    collect_errors: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    @property
    def ok(self) -> bool:
        """本轮算是成功：至少出了一个块、没有计算器失败、全部发布成功。"""
        return bool(self.blocks) and not self.failed and self.published


def _due(done_ms: int | None, now_ms: int, cadence_s: float, slack_ms: int) -> bool:
    """到期判断；留半个主周期的余量，避免调度抖动让它整整晚一个主周期。"""
    return done_ms is None or now_ms - done_ms >= cadence_s * _MS_PER_S - slack_ms


@dataclass(slots=True)
class Service:
    """行情服务的一轮编排。除 `state` 每轮被替换外，其余字段只读。

    Attributes:
        live_price: 取实时价通道的最新价（没有价格流时恒为 None）。
        extra_health: 运行时自己产生的健康条目（价格流退回轮询等）。
        retention_ms: 保留期；None 表示不清理。
        monotonic: 单调时钟（秒），算时间预算用；测试可注入。
        status_path: 运行状态文件（探活读它）；None 表示不写。
        p2: P2 的管家（结构引擎、哨兵、推送）；None 表示不接 P2，行为与 P1 完全一致。
        p2_wait: True 时每轮都等状态重建做完再计算（`once` 模式：只跑一轮，等不到下一轮）。
        p4: P4 的唯一接入点；缺省不接 P4，行为与 P2 完全一致。
        archive: 每轮末尾调用一次，传本轮计算用的「现在」与算出的块名；不许阻塞、不许抛异常。
        mark: 每做完一步调用一次，传这一步的名字；看门狗报告卡死时用它说明卡在哪一步之后。
    """

    sources: Sources
    store: Store
    rules: MarketRules
    clock: Clock
    publisher: Publisher
    cadences: Cadences
    symbol: str
    book_depth_pct: float
    stablecoin_days: int
    tuning: Tuning = field(default_factory=Tuning)
    retention_ms: int | None = None
    live_price: Callable[[], LastPrice | None] = lambda: None
    extra_health: Callable[[], Sequence[SourceHealth]] = lambda: ()
    monotonic: Callable[[], float] = time.monotonic
    status_path: Path | None = None
    state: CycleState = field(default_factory=CycleState)
    p2: P2Service | None = None
    p2_wait: bool = False
    p4: P4Link = field(default_factory=P4Link)
    archive: Callable[[int, Collection[str]], None] = lambda _now_ms, _computed: None
    mark: Callable[[str], None] = lambda _stage: None
    _bars: BarCache | None = None
    _htf_primed: bool = False

    def bar_cache(self) -> BarCache:
        """本服务的 1m 条缓存（P1 结构块与 P2 共用同一份）。"""
        if self._bars is None:
            self._bars = BarCache(self.store, reread_min=self.tuning.bar_reread_min)
        return self._bars

    def _plan(self, now_ms: int) -> CollectPlan:
        slack_ms = self.cadences.main_s * _MS_PER_S // 2
        state, kpi, tuning = self.state, self.rules.kpi, self.tuning
        atr_limit = kpi.atr_period * tuning.htf_atr_factor
        limits: dict[HtfInterval, int] = {"1h": atr_limit, "4h": atr_limit, "1d": kpi.ma_period}
        dvol_days: float | None = None
        if self.p2 is not None:  # 中 / 大级拐点要更长的日线与周线；助推因子要 DVOL 日度历史
            limits["1d"] = max(limits["1d"], tuning.p2_htf_1d_limit)
            limits["1w"] = tuning.p2_htf_1w_limit
            if _due(state.dvol_history_done_ms, now_ms, tuning.dvol_history_interval_s, slack_ms):
                dvol_days = self.p2.dvol_days + 1
        return CollectPlan(
            symbol=self.symbol,
            budget_s=self.cadences.main_s * tuning.collect_budget_ratio,
            book_depth_pct=self.book_depth_pct,
            htf_limits=MappingProxyType(limits),
            with_options=_due(state.options_done_ms, now_ms, self.cadences.options_s, slack_ms),
            with_macro=_due(state.macro_done_ms, now_ms, self.cadences.macro_s, slack_ms),
            stablecoin_days=self.stablecoin_days,
            htf_force=self.p2 is not None and not self._htf_primed,
            dvol_history_days=dvol_days,
        )

    def _request(
        self, plan: CollectPlan, collected: CollectReport, deadline_s: float
    ) -> ComputeRequest:
        health = gather_health(
            self.sources,
            collected.errors,
            (*self.extra_health(), *self.p4.health()),
            error_chars=self.tuning.error_chars,
        )
        macro_venue = None if self.sources.macro is None else str(self.sources.macro.venue)
        macro_error = "未装配稳定币数据源" if macro_venue is None else None
        if macro_venue is not None:
            macro_error = collected.errors.get(macro_venue)
        return ComputeRequest(
            live_price=self.live_price(),
            health=health,
            with_options=plan.with_options,
            with_macro=plan.with_macro,
            options_stale_ms=int(
                self.tuning.options_stale_cycles * self.cadences.options_s * _MS_PER_S
            ),
            last_options=self.state.options,
            macro_error=macro_error,
            over_budget=lambda: self.monotonic() >= deadline_s,
            p2=None if self.p2 is None else self.p2.pipeline.run,
            macro_events=self.p4.macro_events(),
        )

    def _reader(self, now_ms: int) -> Reader:
        cycle_ms = self.cadences.main_s * _MS_PER_S
        return Reader(
            store=self.store,
            rules=self.rules,
            symbol=self.symbol,
            now_ms=now_ms,
            fresh_ms=int(self.tuning.snap_fresh_cycles * cycle_ms),
            htf_atr_factor=self.tuning.htf_atr_factor,
            book_prev_gap_ms=int(self.tuning.book_prev_max_cycles * cycle_ms),
            pair_skew_ms=int(self.tuning.spot_pair_max_skew_s * _MS_PER_S),
            bars=self.bar_cache(),
        )

    def _to_publish(self, result: ComputeResult, now_ms: int) -> dict[str, Any]:
        """本轮要发布的块。P1 的块算出来就发；拐点块按它自己的周期发；

        事件流块到周期或者**本轮有新事件**就发（新事件不等周期）。
        """
        slack_ms = self.cadences.main_s * _MS_PER_S // 2
        state, cadences = self.state, self.cadences
        has_events = result.p2 is not None and bool(result.p2.new_events)
        held: set[str] = set()
        if not _due(state.pivots_done_ms, now_ms, cadences.pivots_s, slack_ms):
            held.add(BLOCK_PIVOTS)
        if not has_events and not _due(
            state.sentinels_done_ms, now_ms, cadences.sentinels_s, slack_ms
        ):
            held.add(BLOCK_SENTINELS)
        return {name: payload for name, payload in result.blocks.items() if name not in held}

    def _generated_ms(self, started_ms: int, begun_s: float) -> int:
        """信封上的时刻：平时是发布这一刻；这一轮中途被冻住过就填它开始的时刻。

        主机休眠会把一轮冻在半路，醒来接着算、接着发：内容全是按开始那一刻取的，标成现在就等于把
        一小时前的数说成刚算的。各轮前后相接，上一轮标的时刻不会晚于这一轮的开始，所以不会倒退。
        """
        now_ms = self.clock.now_ms()
        limit_ms = self.tuning.publish_late_cycles * self.cadences.main_s * _MS_PER_S
        if now_ms - started_ms <= limit_ms:
            return now_ms
        _log.warning(
            "cycle_published_late",
            started_ms=started_ms,
            now_ms=now_ms,
            gap_s=round((now_ms - started_ms) / _MS_PER_S, 1),
            awake_s=round(self.monotonic() - begun_s, 1),  # 远小于 gap_s 是睡着了，接近则是真的慢
            limit_s=limit_ms / _MS_PER_S,
            waited_rebuild=self.p2_wait,  # `once` 会等状态重建几分钟，不是睡着
        )
        return started_ms

    def _envelopes(
        self, blocks: Mapping[str, Any], generated_ms: int
    ) -> tuple[BlockEnvelope[Any], ...]:
        return tuple(
            build_envelope(
                name,
                payload,
                generated_ms=generated_ms,
                cadence_s=self.p4.cadence_s(name, self.cadences.for_block(name)),
            )
            for name, payload in blocks.items()
        )

    def _next_state(
        self, plan: CollectPlan, collected: CollectReport, result: ComputeResult, now_ms: int
    ) -> CycleState:
        state = replace(self.state, options=result.options)
        options_ok = "options" in result.blocks and not collected.failed(_OPTIONS_VENUE)
        if plan.with_options and options_ok:
            state = replace(state, options_done_ms=now_ms)
        macro = self.sources.macro
        macro_ok = (
            "macro" in result.blocks
            and macro is not None
            and not collected.failed(str(macro.venue))
        )
        if plan.with_macro and macro_ok:
            state = replace(state, macro_done_ms=now_ms)
        if DVOL_HISTORY in collected.optional_done:
            state = replace(state, dvol_history_done_ms=now_ms)
        return state

    def _after_publish(self, sent: Mapping[str, Any], published: bool, now_ms: int) -> None:
        """发布成功后记下拐点块 / 事件流块这次发布的时刻（没发出去的下一轮重发）。"""
        if not published:
            return
        self.state = replace(self.state, published_ms=now_ms)
        if BLOCK_PIVOTS in sent:
            self.state = replace(self.state, pivots_done_ms=now_ms)
        if BLOCK_SENTINELS in sent:
            self.state = replace(self.state, sentinels_done_ms=now_ms)

    def _prune(self) -> None:
        """按保留期清理；失败只记日志，下一轮再试（数据已发布，不能因此判这一轮失败）。"""
        if self.retention_ms is None:
            return
        now_ms = self.clock.now_ms()
        cutoff_ms = now_ms - self.retention_ms
        try:
            self.store.prune_before(cutoff_ms)
            if self.p2 is not None:
                self.store.prune_sentinel_events(now_ms - self.p2.sentinel_retention_ms)
        except StorageError:
            _log.exception("prune_skipped", cutoff_ms=cutoff_ms)

    async def _publish(self, envelopes: Sequence[BlockEnvelope[Any]], started_s: float) -> bool:
        """并发发布本轮的信封，整体不超过本轮的发布截止时刻；全部成功才返回 True。

        中继不可用时，串行重试会把一轮拖到几分钟、推迟下一轮采集。这里到点就取消还没发出去的
        ——它们已经要被下一轮更新的信封取代了，不值得再等。
        """
        if not envelopes:
            return False
        deadline_s = started_s + self.cadences.main_s * self.tuning.publish_budget_ratio
        budget_s = max(deadline_s - self.monotonic(), self.tuning.publish_min_budget_s)
        tasks = {
            asyncio.ensure_future(self.publisher.publish(envelope)): envelope.block
            for envelope in envelopes
        }
        done, pending = await asyncio.wait(tasks, timeout=budget_s)
        for task in pending:
            task.cancel()
            _log.warning("publish_over_budget", block=tasks[task], budget_s=round(budget_s, 1))
        await asyncio.gather(*pending, return_exceptions=True)
        return not pending and all(task.exception() is None and task.result() for task in done)

    def _write_status(self, now_ms: int, blocks: tuple[str, ...]) -> None:
        if self.status_path is None:
            return
        status = CycleStatus(
            cycle_ms=now_ms,
            collected_ms=self.state.collected_ms,
            published_ms=self.state.published_ms,
            blocks=blocks,
            **asdict(read_vitals(self.publisher.counts)),
        )
        write_status(self.status_path, status)

    def _log_done(self, report: CycleReport, result: ComputeResult, now_ms: int) -> None:
        _log.info(
            "cycle_done",
            blocks=list(report.blocks),
            failed=list(report.failed),
            skipped=dict(result.skipped),
            published=report.published,
            new_events=0 if result.p2 is None else len(result.p2.new_events),
            collect_errors=dict(report.collect_errors),
            duration_ms=self.clock.now_ms() - now_ms,
        )

    async def run_cycle(self) -> CycleReport:
        """跑一轮。采集 / 计算 / 发布各自的失败都不抛出，体现在 `CycleReport` 里。"""
        now_ms = self.clock.now_ms()
        begun_s = started_s = self.monotonic()
        plan = self._plan(now_ms)
        collected = await self.p4.alongside(
            collect_round(self.sources, self.store, self.clock, plan, self.tuning), now_ms
        )
        self.mark("collect")
        if self.p2 is not None:
            self._htf_primed = self._htf_primed or not collected.failed(PRIMARY_VENUE)
            await self.p2.prepare(now_ms, wait=self.p2_wait)
            self.mark("prepare")
            if self.p2_wait:  # 重建可能要几分钟，不算进这一轮的预算：否则后面的块会被整个跳过
                started_s = self.monotonic()
        deadline_s = started_s + self.cadences.main_s * self.tuning.cycle_budget_ratio
        request = self._request(plan, collected, deadline_s)
        result = await asyncio.to_thread(compute_blocks, self._reader(now_ms), request)
        self.mark("compute")
        if self.p2 is not None and result.p2 is not None:
            self.p2.notify(result.p2.new_events)  # 只入队，不等发送
        sent = await self.p4.augment(now_ms, self._to_publish(result, now_ms), result.p2)
        self.mark("augment")
        envelopes = self._envelopes(sent, self._generated_ms(now_ms, begun_s))
        published = await self._publish(envelopes, started_s)
        self.mark("publish")
        self.p4.after_publish(published)
        self.state = self._next_state(plan, collected, result, now_ms)
        if collected.any_ok:
            self.state = replace(self.state, collected_ms=now_ms)
        self._after_publish(sent, published, now_ms)
        self.archive(now_ms, tuple(result.blocks))
        self._prune()
        self.mark("prune")
        self._write_status(now_ms, tuple(sent))
        report = CycleReport(
            blocks=tuple(sent),
            failed=result.failed,
            published=published,
            collect_errors=collected.errors,
        )
        self._log_done(report, result, now_ms)
        return report


def retention_ms(retention_days: float, rules: MarketRules, backfill_days: int) -> int:
    """保留期（毫秒）：取配置值，但不低于计算还要回看的最长窗口（裸 POC 的月线回看）。"""
    month_days = 31
    floor_days = max((rules.vp.month.naked_lookback + 1) * month_days, backfill_days) + 1
    if retention_days < floor_days:
        _log.warning(
            "retention_raised_to_floor", configured_days=retention_days, floor_days=floor_days
        )
    return int(max(retention_days, floor_days) * DAY_MS)
