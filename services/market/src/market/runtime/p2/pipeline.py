"""线上每轮的 P2：取数 → 一轮（计算器、快照、哨兵）→ 存状态 → 组装 range / pivots / sentinels 块。

同步，在计算线程里跑（由 `runtime.compute` 调用）。状态没准备好（重建中）时整轮跳过。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel

from common.logging import get_logger
from contract import DerivativesBlock, MarketBlock, OptionsBlock, RangeBlock, SentinelEvent
from contract.macro import MacroEvent
from market.calc.states import BreakoutTrack
from market.calc.types_p2 import LadderExtras
from market.domain import SourceHealth
from market.domain_p2 import ExpiryStat, LiqBucket
from market.ports import Store
from market.runtime.p2.bootstrap import Restored
from market.runtime.p2.events import StoreEventLog
from market.runtime.p2.live import LiveFrames
from market.runtime.p2.macro_feed import MacroFeed
from market.runtime.p2.runner import PART_SENTINELS, RoundResult, Runner
from market.runtime.p2.snapshot import Extras
from market.runtime.p2.states import Meta, P2States, save_meta, save_states
from market.runtime.p2.step import PART_STRUCTURE, StepOutput
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from market.sentinel.types import DataKind, Snapshot
from market.storage import StorageError

__all__ = ["BLOCK_PIVOTS", "BLOCK_RANGE", "BLOCK_SENTINELS", "P2Inputs", "P2Pipeline", "P2Result"]

_log = get_logger(__name__)

BLOCK_RANGE: Final = "range"
BLOCK_PIVOTS: Final = "pivots"
BLOCK_SENTINELS: Final = "sentinels"
_NOT_READY: Final = "结构状态还在重建"
_FOREVER_MS: Final = 2**62
_LIQ_RULE: Final = "liq_burst"
_MAXPAIN_RULE: Final = "maxpain_shift"


@dataclass(frozen=True, slots=True)
class P2Inputs:
    """一轮 P2 的输入（P1 本轮的产出）。

    Attributes:
        now_ms / price: 本轮时刻与现价。
        market / derivatives / options: 本轮的（或仍有效的最近一次）P1 块；没有为 None。
        options_fresh: `options` 是本轮刚算出来的（要把各交割日痛点记一笔，供 24 小时后对比）。
        health: 全部数据源的健康。
        macro_events: 经济日历上的事件（P4 记着的，含刚公布的）；没有为 None，宏观哨兵不求值。
    """

    now_ms: int
    price: float | None
    market: MarketBlock | None = None
    derivatives: DerivativesBlock | None = None
    options: OptionsBlock | None = None
    options_fresh: bool = False
    health: tuple[SourceHealth, ...] = ()
    macro_events: tuple[MacroEvent, ...] | None = None


@dataclass(frozen=True, slots=True)
class P2Result:
    """一轮 P2 的产出。

    Attributes:
        blocks: 算出来的块（range / pivots / sentinels 的子集）。
        extras: 梯度图 1.1 的 P2 输入；没算出箱体为 None。
        new_events: 本轮新产生的事件（要外推、并触发 sentinels 立即发布）。
        failed: 抛了异常的部分。
        skipped: 没算的块 → 原因。
        step: 这一步的计算器输出（P4 抽取结构序列用）；整轮跳过时为 None。
    """

    blocks: Mapping[str, BaseModel] = field(default_factory=lambda: MappingProxyType({}))
    extras: LadderExtras | None = None
    new_events: tuple[SentinelEvent, ...] = ()
    failed: tuple[str, ...] = ()
    skipped: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    step: StepOutput | None = None


def _breakouts(states: P2States) -> tuple[BreakoutTrack, ...]:
    tracks: list[BreakoutTrack] = []
    for box in (states.box_4h, states.box_1h):
        tracks.extend(box.breakout.past)
        if box.breakout.active is not None:
            tracks.append(box.breakout.active)
    return tuple(sorted(tracks, key=lambda track: (track.brk_ms, track.timeframe)))


@dataclass(slots=True)
class P2Pipeline:
    """线上的 P2。`adopt` 在事件循环线程里调用，`run` 在计算线程里调用，两者不会同时进行。"""

    runner: Runner
    store: Store
    frames: LiveFrames
    _states: P2States | None = None
    _prev: Snapshot | None = None
    _meta: Meta | None = None
    _saved: P2States | None = None
    _reset: bool = False
    _macro: MacroFeed = field(init=False)

    def __post_init__(self) -> None:
        runner = self.runner
        self._macro = MacroFeed(self.store, runner.rules, runner.symbol, runner.macro)

    @property
    def ready(self) -> bool:
        """状态已准备好，可以出块。"""
        return self._states is not None

    @property
    def meta(self) -> Meta | None:
        """当前状态的来历；还没准备好为 None。"""
        return self._meta

    def note_audit(self, audit_to_ms: int, audit_bars: int) -> None:
        """更新点数基准（见 `Meta.audit_*`）；随下一轮的来历记录一起写库。还没准备好时不做事。"""
        if self._meta is not None:
            self._meta = replace(self._meta, audit_to_ms=audit_to_ms, audit_bars=audit_bars)

    def adopt(self, restored: Restored) -> None:
        """换上准备好的状态；下一轮结束时整份写回库里（先清掉旧的）。"""
        self._states, self._prev, self._meta = restored.states, restored.prev, restored.meta
        self._saved, self._reset = None, True
        _log.info(
            "p2_states_adopted",
            mode=restored.mode,
            stepped_ms=restored.meta.stepped_ms,
            cursor_ms=restored.states.cursor_ms,
        )

    # ------------------------------------------------------------ 取数
    def _liq(self, now_ms: int) -> tuple[LiqBucket, ...]:
        rule = self.runner.cfg.rules.get(_LIQ_RULE)
        days = None if rule is None else rule.params.get("base_days")
        if days is None:
            return ()
        start_ms = now_ms - round(days * DAY_MS)
        return self.store.liq_buckets(self.runner.symbol, start_ms, now_ms + MINUTE_MS)

    def _expiry_prev(self, now_ms: int) -> tuple[ExpiryStat, ...]:
        """`lookback_h` 小时前（容差内最近）那次期权计算的各交割日痛点与持仓。"""
        rule = self.runner.cfg.rules.get(_MAXPAIN_RULE)
        if rule is None or not {"lookback_h", "tolerance_min"} <= set(rule.params):
            return ()
        target_ms = now_ms - round(rule.params["lookback_h"] * HOUR_MS)
        slack_ms = round(rule.params["tolerance_min"] * MINUTE_MS)
        rows = self.store.expiry_stats(
            self.runner.symbol, target_ms - slack_ms, target_ms + slack_ms + 1
        )
        if not rows:
            return ()
        nearest = min({row.ts_ms for row in rows}, key=lambda ts: (abs(ts - target_ms), ts))
        return tuple(row for row in rows if row.ts_ms == nearest)

    def _record_expiries(self, inputs: P2Inputs) -> None:
        if not inputs.options_fresh or inputs.options is None:
            return
        stats = [
            ExpiryStat(self.runner.symbol, inputs.now_ms, row.expiry, row.max_pain, row.oi_btc)
            for row in inputs.options.expiries
        ]
        self.store.insert_expiry_stats(stats)

    def _extras(self, inputs: P2Inputs) -> Extras:
        """P1 的块、强平桶、24 小时前的痛点、经济日历；读库失败只少那一样（记日志）。"""
        kinds: set[DataKind] = {"health"}
        liq: tuple[LiqBucket, ...] = ()
        expiry_prev: tuple[ExpiryStat, ...] = ()
        try:
            liq = self._liq(inputs.now_ms)
            if inputs.options is not None:
                self._record_expiries(inputs)
                expiry_prev = self._expiry_prev(inputs.now_ms)
        except StorageError:
            _log.exception("p2_extras_read_failed", now_ms=inputs.now_ms)
        if liq:
            kinds.add("liq")
        if inputs.derivatives is not None:
            kinds.add("basis")
        if inputs.options is not None:
            kinds.add("options")
        macro = self._macro.facts(inputs.macro_events, inputs.now_ms)
        if macro is not None:
            kinds.add("macro")
        return Extras(
            market=inputs.market,
            derivatives=inputs.derivatives,
            options=inputs.options,
            liq=liq,
            expiry_stats_prev=expiry_prev,
            health=inputs.health,
            macro=macro,
            kinds=frozenset(kinds),
        )

    # ------------------------------------------------------------ 落库与出块
    def _persist(self, result: RoundResult, now_ms: int) -> None:
        """把变化了的状态写回库里。失败只记日志：内存里的状态照常用，下一轮再写。"""
        version = self.runner.rules.rule_version
        meta = self._meta
        try:
            if self._reset:
                self.store.delete_calc_states()
                self._reset = False
            written = save_states(self.store, result.states, self._saved, version, now_ms)
            if meta is not None:
                meta = replace(meta, stepped_ms=now_ms)
                save_meta(self.store, meta, version, now_ms)
        except StorageError:
            _log.exception("p2_states_save_failed", now_ms=now_ms)
            return
        self._saved, self._meta = result.states, meta
        if written:
            _log.info("p2_states_saved", written=written, cursor_ms=result.states.cursor_ms)

    def _sentinels_block(self, now_ms: int) -> BaseModel:
        cfg, calcs = self.runner.cfg, self.runner.calcs
        latest = self.store.latest_sentinel_events(cfg.engine.block_events)
        since_ms = now_ms - round(cfg.engine.counts_window_h * HOUR_MS)
        counted = self.store.sentinel_events(since_ms, _FOREVER_MS)
        return calcs.build_sentinels_block((*latest, *counted), now_ms, cfg)

    def _blocks(
        self, result: RoundResult, range_block: RangeBlock | None, now_ms: int
    ) -> tuple[dict[str, BaseModel], list[str]]:
        blocks: dict[str, BaseModel] = {}
        failed = [BLOCK_RANGE if part == PART_STRUCTURE else part for part in result.failed]
        if range_block is not None:
            blocks[BLOCK_RANGE] = range_block
        if result.out.pivots is not None:
            blocks[BLOCK_PIVOTS] = result.out.pivots
        try:
            blocks[BLOCK_SENTINELS] = self._sentinels_block(now_ms)
        except Exception as exc:  # 事件流读不出 / 拼不出只少这一个块
            _log.exception("p2_sentinels_block_failed", now_ms=now_ms, error=type(exc).__name__)
            if PART_SENTINELS not in failed:
                failed.append(PART_SENTINELS)
        return blocks, failed

    def _ladder_extras(
        self, result: RoundResult, range_block: RangeBlock | None, now_ms: int
    ) -> LadderExtras | None:
        if range_block is None:
            return None
        return LadderExtras(
            now_ms=now_ms,
            range_block=range_block,
            pivots=result.out.pivots,
            breakouts=_breakouts(result.states),
            divergences=result.out.divergences or (),
            traps=result.out.traps or (),
            rules=self.runner.rules.ladder,
            breakout=self.runner.rules.breakout,
            rule_version=self.runner.rules.rule_version,
        )

    def run(self, inputs: P2Inputs) -> P2Result:
        """跑一轮。计算器各部分与哨兵互相隔离；取数失败会抛出（由调用方按整块失败处理）。"""
        states = self._states
        if states is None:
            skipped = dict.fromkeys((BLOCK_RANGE, BLOCK_PIVOTS, BLOCK_SENTINELS), _NOT_READY)
            return P2Result(skipped=MappingProxyType(skipped))
        now_ms = inputs.now_ms
        frame = self.frames.frame(now_ms, inputs.price)
        result = self.runner.run(
            states, frame, self._extras(inputs), self._prev, StoreEventLog(self.store),
            isolate=True, eager_profile=True,
        )  # fmt: skip
        self._states, self._prev = result.states, result.next_prev
        self._persist(result, now_ms)
        shown = result.profiled if result.profiled is not None else result.out
        range_block = shown.range_block(self.runner.rules.rule_version)
        blocks, failed = self._blocks(result, range_block, now_ms)
        _log.info(
            "p2_round_done",
            now_ms=now_ms,
            blocks=list(blocks),
            failed=failed,
            new_events=len(result.events),
            cursor_ms=result.states.cursor_ms,
        )
        return P2Result(
            blocks=MappingProxyType(blocks),
            extras=self._ladder_extras(result, range_block, now_ms),
            new_events=result.events,
            failed=tuple(failed),
            step=shown,
        )
