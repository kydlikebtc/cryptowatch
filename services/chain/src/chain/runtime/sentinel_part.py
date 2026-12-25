"""`chain_sentinels` 块：读窗口 → 判一轮 → 落库 → 交给推送（规格 9.6 / 第 10 节）。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from chain.domain import Delivery
from chain.ports import ChainStore
from chain.runtime import states
from chain.runtime.big_trades import closed_window
from chain.runtime.counters import INITIAL_COUNTERS, SentinelCounters
from chain.runtime.sentinel_resume import load_resume, pack_round, save_round
from chain.runtime.sentinel_round import (
    ChainRegistry,
    RoundInputs,
    RoundMemory,
    SentinelJudge,
    recent_events,
)
from chain.runtime.tuning import HOUR_MS, MINUTE_MS
from chain.sentinel import BigTradeWindow, FillSpan, is_late
from chain.sentinel.rules.big_taker_trade import received_minutes, taker_total
from common.logging import get_logger
from contract import SentinelEvent, SentinelsBlock
from sentinelkit import EngineCfg, build_sentinels_block

__all__ = ["RoundInputs", "SentinelPart", "recent_events"]

_log = get_logger(__name__)
_TAKER_RULE: Final = "big_taker_trade"


def _no_context(_now_ms: int) -> str | None:
    return None


def _no_spans() -> Mapping[str, FillSpan]:
    return {}


@dataclass(frozen=True, slots=True)
class _Outcome:
    memory: RoundMemory
    block: SentinelsBlock


class SentinelPart:
    """跨轮状态 = 上一轮的快照 + 计数，两者都存库：重启后计数接着累计，短暂停机的变化能补报。

    Args:
        big_settle_ms: 大额成交的窗口收完后再等多久才求值，让晚到的单元先落库。
        round_gap_ms: 与上一轮相隔超过它，算自己中断过（电脑睡眠、停机），「持续了多久」从恢复的
            那一轮重新算。正常每分钟一轮。
        fill_spans: 取本进程确认过的强平的成交时刻，见 `LiqWatcher.fill_spans`；在事件循环里调用。
        channels: 已配置的推送渠道；不外推的事件给它们各记一条 `skipped`，重启后的补发扫描就不会
            把这些历史状态再推出去。
        submit: 把要外推的事件交给推送；同步、立即返回。
        context: 本轮时刻 → 行情侧的上下文句；没有为 None。
    """

    def __init__(
        self,
        store: ChainStore,
        cfg: EngineCfg,
        registry: ChainRegistry,
        *,
        symbol: str,
        big_settle_ms: int,
        round_gap_ms: int,
        fill_spans: Callable[[], Mapping[str, FillSpan]] = _no_spans,
        channels: Sequence[str] = (),
        submit: Callable[[Sequence[SentinelEvent]], object] = lambda _events: None,
        context: Callable[[int], str | None] = _no_context,
    ) -> None:
        self._store = store
        self._cfg = cfg
        self._judge = SentinelJudge(cfg, registry)
        self._symbol = symbol
        self._big_settle_ms = big_settle_ms
        self._round_gap_ms = round_gap_ms
        self._fill_spans = fill_spans
        self._channels = tuple(channels)
        self._submit = submit
        self._context = context
        self._taker = cfg.rule(_TAKER_RULE)
        self._memory: RoundMemory | None = None

    async def round(self, inputs: RoundInputs) -> SentinelsBlock:
        """跑一轮，返回本轮的块；新事件已落库，该推的已入推送队列。

        Raises:
            chain.errors.StorageError: 读写库失败。跨轮状态不前进，没落库的下一轮重新比较后补报；
                已经落库的下一轮会被去重，所以这一轮照样外推。
        """
        push: list[SentinelEvent] = []  # 线程里边落库边往里加：中途失败也知道哪些已经落了
        timed = replace(inputs, liq_spans=self._fill_spans())
        try:
            outcome = await asyncio.to_thread(self._evaluate, timed, push)
        except Exception as exc:
            _log.warning(
                "chain_sentinel_round_failed", now_ms=inputs.now_ms, error=type(exc).__name__,
                pushed=[event.id for event in push],
            )  # fmt: skip
            self._push(push)
            raise
        self._memory = outcome.memory
        self._push(push)
        return outcome.block

    def _push(self, events: Sequence[SentinelEvent]) -> None:
        if events:
            self._submit(tuple(events))

    # ------------------------------------------------------------ 线程里
    def _evaluate(self, inputs: RoundInputs, push: list[SentinelEvent]) -> _Outcome:
        """`push` 是出参：该外推的事件落库一条加一条。"""
        now_ms = inputs.now_ms
        memory = self._memory or self._load_memory(now_ms)
        window = self._big_trades_window(now_ms, memory)
        paused = self._paused(memory.counters.last_round_ms, now_ms)
        judged = self._judge.judge(
            inputs, window, memory, self._store, self._context, paused=paused
        )
        self._record(judged.events, judged.warm, now_ms, push)
        self._save(judged.memory, now_ms)
        return _Outcome(judged.memory, self._block(now_ms))

    def _paused(self, last_ms: int, now_ms: int) -> bool:
        """与上一轮之间自己是不是中断过；从来没跑过的不算。"""
        paused = 0 < last_ms < now_ms - self._round_gap_ms
        if paused:
            _log.info(
                "sentinel_pause_detected", now_ms=now_ms, last_round_ms=last_ms,
                gap_ms=now_ms - last_ms, limit_ms=self._round_gap_ms,
            )  # fmt: skip
        elif last_ms > now_ms:  # 时钟往回校正过，`next_counters` 会丢掉落在未来的起点
            _log.warning(
                "sentinel_clock_stepped_back", now_ms=now_ms, last_round_ms=last_ms,
                back_ms=last_ms - now_ms,
            )  # fmt: skip
        return paused

    def _save(self, memory: RoundMemory, now_ms: int) -> None:
        """事件落库之后才存：中途失败的话，下一轮仍和原来的上一轮比，已经落库的由去重挡住。"""
        version = self._cfg.rule_version
        states.save(
            self._store, states.KEY_COUNTERS, memory.counters, rule_version=version,
            cursor_ms=now_ms, now_ms=now_ms,
        )  # fmt: skip
        if memory.prev is not None:
            save_round(self._store, pack_round(memory.prev, memory.resume), rule_version=version)

    def _big_trades_window(self, now_ms: int, memory: RoundMemory) -> BigTradeWindow:
        """最近一个收完的窗口；换了新窗口时把两个方向的合计记进日志（不到门槛的不会有事件）。"""
        window = closed_window(
            self._store, self._symbol, now_ms,
            window_ms=round(self._taker.param("window_min") * MINUTE_MS),
            settle_ms=self._big_settle_ms,
        )  # fmt: skip
        prev = memory.prev
        if prev is None or prev.big_trades_window.start_ms != window.start_ms:
            min_tier = self._taker.param("min_tier")
            cells = [item for item in window.cells if item.tier >= min_tier]
            _log.info(
                "big_trade_window_closed", start_ms=window.start_ms, end_ms=window.end_ms,
                cells=len(window.cells), counted=len(cells), received_min=received_minutes(window),
                buy_usd=round(taker_total(cells, "buy").usd),
                sell_usd=round(taker_total(cells, "sell").usd),
                min_usd=self._taker.param("min_usd"),
            )  # fmt: skip
        return window

    def _load_memory(self, now_ms: int) -> RoundMemory:
        version = self._cfg.rule_version
        counters = states.load_or_none(self._store, states.KEY_COUNTERS, SentinelCounters, version)
        resume = load_resume(
            self._store, now_ms=now_ms, resume_ms=self._judge.resume_ms, rule_version=version
        )
        return RoundMemory(counters or INITIAL_COUNTERS, resume=resume)

    def _record(
        self,
        events: Sequence[SentinelEvent],
        warm: frozenset[str],
        now_ms: int,
        push: list[SentinelEvent],
    ) -> None:
        """逐条落库，该外推的加进 `push`；其余的只落库，投递记录里写明为什么不推。"""
        silent: list[str] = []
        for event in events:
            if self._store.insert_sentinel_events([event]) != 1:
                continue  # 同键同刻已存在（重启后重走同一轮）
            reason = self._judge.silent_reason(event, warm)
            if reason is None:
                push.append(event)
                continue
            silent.append(event.id)
            for channel in self._channels:
                self._store.record_delivery(
                    Delivery(event.id, channel, "skipped", 0, now_ms, reason)
                )
        if push or silent:
            _log.info(
                "chain_sentinel_recorded", now_ms=now_ms, push=[e.id for e in push],
                silent=silent, late=[e.id for e in events if is_late(e.dedup_key)],
                rules=sorted({e.rule_id for e in events}), warm=sorted(warm),
                with_context=any(e.context is not None for e in events),
            )  # fmt: skip

    def _block(self, now_ms: int) -> SentinelsBlock:
        engine = self._cfg.engine
        since = now_ms - round(engine.counts_window_h * HOUR_MS)
        window = self._store.sentinel_events(since, now_ms + 1)
        latest = self._store.latest_sentinel_events(engine.block_events)
        return build_sentinels_block((*window, *latest), now_ms, self._cfg)
