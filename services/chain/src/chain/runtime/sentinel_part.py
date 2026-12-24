"""`chain_sentinels` 块：组装快照 → 求值 → 去重限量 → 落库 → 交给推送（规格 9.6 / 第 10 节）。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Final

from chain.domain import Delivery, SourceHealth
from chain.ports import ChainStore, OpsStore
from chain.runtime import states
from chain.runtime.big_trades import closed_window
from chain.runtime.counters import (
    INITIAL_COUNTERS,
    SentinelCounters,
    next_counters,
    warm_kinds,
)
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, S_MS
from chain.sentinel import BigTradeWindow, ChainDataKind, ChainSnapshot, available_kinds
from chain.sentinel.rules.big_taker_trade import taker_total
from common.logging import get_logger
from contract import (
    CexPositionsBlock,
    HlPositionsBlock,
    LiqEstBlock,
    SentinelEvent,
    SentinelsBlock,
)
from sentinelkit import (
    Candidate,
    EngineCfg,
    Registry,
    build_sentinels_block,
    evaluate_rules,
    run,
)

__all__ = ["RoundInputs", "SentinelPart", "recent_events"]

_log = get_logger(__name__)
_HEALTH_RULE: Final = "chain_data_health"
_TAKER_RULE: Final = "big_taker_trade"
_SILENT_REASON: Final = "这类数据刚出现，历史状态不外推"

ChainRegistry = Registry[ChainSnapshot, ChainDataKind]


@dataclass(frozen=True, slots=True)
class RoundInputs:
    """一轮求值要的东西；`market_ok` 为 None 表示没有配置只读市场库。"""

    now_ms: int
    hl: HlPositionsBlock | None
    cex: CexPositionsBlock | None
    liq_est: LiqEstBlock | None
    health: tuple[SourceHealth, ...]
    hl_enabled: bool
    market_ok: bool | None
    leaderboard_last_ok_ms: int | None
    hl_429_10m: int


@dataclass(frozen=True, slots=True)
class _Outcome:
    snapshot: ChainSnapshot
    counters: SentinelCounters
    block: SentinelsBlock


def recent_events(
    store: OpsStore, candidates: Sequence[Candidate], now_ms: int, cfg: EngineCfg
) -> tuple[SentinelEvent, ...]:
    """引擎要的近期事件：`recent_window_h` 内的全部，加上去重期更长的候选各自按键补查的。

    动向与强平的去重期是 30 天，远长于近期窗口；不补查，重启或窗口滑过之后就会重复报。
    """
    window_ms = round(cfg.engine.recent_window_h * HOUR_MS)
    found = {event.id: event for event in store.sentinel_events(now_ms - window_ms, now_ms + 1)}
    for key, rule_id in {cand.dedup_key: cand.rule_id for cand in candidates}.items():
        rule = cfg.rules.get(rule_id)
        if rule is None or rule.dedup_s * S_MS <= window_ms:
            continue
        for event in store.sentinel_events_by_key(key, now_ms - round(rule.dedup_s * S_MS)):
            found[event.id] = event
    return tuple(found.values())


class SentinelPart:
    """跨轮状态 = 上一轮的快照（只在内存）+ 计数（存库，重启不丢）。

    Args:
        big_settle_ms: 大额成交的窗口收完后再等多久才求值，让晚到的单元先落库。
        channels: 已配置的推送渠道；不外推的事件给它们各记一条 `skipped`，重启后的补发扫描就不会
            把这些历史状态再推出去。
        submit: 把要外推的事件交给推送；同步、立即返回。
    """

    def __init__(
        self,
        store: ChainStore,
        cfg: EngineCfg,
        registry: ChainRegistry,
        *,
        symbol: str,
        big_settle_ms: int,
        channels: Sequence[str] = (),
        submit: Callable[[Sequence[SentinelEvent]], object] = lambda _events: None,
    ) -> None:
        self._store = store
        self._cfg = cfg
        self._registry = registry
        self._symbol = symbol
        self._big_settle_ms = big_settle_ms
        self._channels = tuple(channels)
        self._submit = submit
        self._needs = {spec.rule_id: spec.needs for spec in registry.specs}
        self._resume_ms = round(cfg.notify.redeliver_window_s * S_MS)
        self._coverage_min = float(cfg.rule(_HEALTH_RULE).param("coverage_min_pct"))
        self._taker = cfg.rule(_TAKER_RULE)
        self._prev: ChainSnapshot | None = None
        self._counters: SentinelCounters | None = None

    async def round(self, inputs: RoundInputs) -> SentinelsBlock:
        """跑一轮，返回本轮的块；新事件已落库，该推的已入推送队列。

        Raises:
            chain.errors.StorageError: 读写库失败。跨轮状态不前进，没落库的下一轮重新比较后补报；
                已经落库的下一轮会被去重，所以这一轮照样外推。
        """
        push: list[SentinelEvent] = []  # 线程里边落库边往里加：中途失败也知道哪些已经落了
        try:
            outcome = await asyncio.to_thread(self._evaluate, inputs, push)
        except Exception as exc:
            _log.warning(
                "chain_sentinel_round_failed", now_ms=inputs.now_ms, error=type(exc).__name__,
                pushed=[event.id for event in push],
            )  # fmt: skip
            self._push(push)
            raise
        self._prev, self._counters = outcome.snapshot, outcome.counters
        self._push(push)
        return outcome.block

    def _push(self, events: Sequence[SentinelEvent]) -> None:
        if events:
            self._submit(tuple(events))

    # ------------------------------------------------------------ 线程里
    def _evaluate(self, inputs: RoundInputs, push: list[SentinelEvent]) -> _Outcome:
        """`push` 是出参：该外推的事件落库一条加一条。"""
        now_ms = inputs.now_ms
        before = self._counters or self._load_counters()
        snapshot = ChainSnapshot(
            now_ms=now_ms,
            hl=inputs.hl,
            cex=inputs.cex,
            liq_est=inputs.liq_est,
            big_trades_window=self._big_trades_window(now_ms),
            health=inputs.health,
            magnet_label_rounds=0,
            coverage_low_since_ms=None,
            leaderboard_last_ok_ms=inputs.leaderboard_last_ok_ms,
            marketdb_bad_since_ms=None,
            hl_429_10m=inputs.hl_429_10m,
        )
        kinds = available_kinds(snapshot)
        counters = next_counters(
            before,
            now_ms=now_ms,
            hl_enabled=inputs.hl_enabled,
            hl=inputs.hl,
            market_ok=inputs.market_ok,
            coverage_min_pct=self._coverage_min,
            kinds=kinds,
            resume_ms=self._resume_ms,
            leaderboard_ok_ms=inputs.leaderboard_last_ok_ms,
        )
        snapshot = replace(
            snapshot,
            magnet_label_rounds=counters.magnet_label_rounds,
            coverage_low_since_ms=counters.coverage_low_since_ms,
            marketdb_bad_since_ms=counters.marketdb_bad_since_ms,
            leaderboard_last_ok_ms=counters.leaderboard_since_ms,
        )
        candidates = evaluate_rules(
            snapshot, self._prev, self._cfg, self._registry, ts_ms=now_ms, available=kinds
        )
        recent = recent_events(self._store, candidates, now_ms, self._cfg)
        events = run(candidates, recent, now_ms, self._cfg, self._registry)
        self._record(events, warm_kinds(before, now_ms, self._resume_ms), now_ms, push)
        states.save(
            self._store, states.KEY_COUNTERS, counters, rule_version=self._cfg.rule_version,
            cursor_ms=now_ms, now_ms=now_ms,
        )  # fmt: skip
        return _Outcome(snapshot, counters, self._block(now_ms))

    def _big_trades_window(self, now_ms: int) -> BigTradeWindow:
        """最近一个收完的窗口；换了新窗口时把两个方向的合计记进日志（不到门槛的不会有事件）。"""
        window = closed_window(
            self._store, self._symbol, now_ms,
            window_ms=round(self._taker.param("window_min") * MINUTE_MS),
            settle_ms=self._big_settle_ms,
        )  # fmt: skip
        if self._prev is None or self._prev.big_trades_window.start_ms != window.start_ms:
            min_tier = self._taker.param("min_tier")
            cells = [item for item in window.cells if item.tier >= min_tier]
            _log.info(
                "big_trade_window_closed", start_ms=window.start_ms, end_ms=window.end_ms,
                cells=len(window.cells), counted=len(cells),
                buy_usd=round(taker_total(cells, "buy").usd),
                sell_usd=round(taker_total(cells, "sell").usd),
                min_usd=self._taker.param("min_usd"),
            )  # fmt: skip
        return window

    def _load_counters(self) -> SentinelCounters:
        saved = states.load_or_none(
            self._store, states.KEY_COUNTERS, SentinelCounters, self._cfg.rule_version
        )
        return saved or INITIAL_COUNTERS

    def _record(
        self,
        events: Sequence[SentinelEvent],
        warm: frozenset[str],
        now_ms: int,
        push: list[SentinelEvent],
    ) -> None:
        """逐条落库，该外推的加进 `push`；依赖的数据刚出现的只落库。"""
        silent: list[str] = []
        for event in events:
            if self._store.insert_sentinel_events([event]) != 1:
                continue  # 同键同刻已存在（重启后重走同一轮）
            if self._needs[event.rule_id] <= warm:
                push.append(event)
                continue
            silent.append(event.id)
            for channel in self._channels:
                self._store.record_delivery(
                    Delivery(event.id, channel, "skipped", 0, now_ms, _SILENT_REASON)
                )
        if push or silent:
            _log.info(
                "chain_sentinel_recorded", now_ms=now_ms, push=[e.id for e in push],
                silent=silent, rules=sorted({e.rule_id for e in events}), warm=sorted(warm),
            )  # fmt: skip

    def _block(self, now_ms: int) -> SentinelsBlock:
        engine = self._cfg.engine
        since = now_ms - round(engine.counts_window_h * HOUR_MS)
        window = self._store.sentinel_events(since, now_ms + 1)
        latest = self._store.latest_sentinel_events(engine.block_events)
        return build_sentinels_block((*window, *latest), now_ms, self._cfg)
