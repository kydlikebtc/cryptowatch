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
from market.runtime.p2.awake import AwakeWatch
from market.runtime.p2.bootstrap import Restored
from market.runtime.p2.context_note import ContextNote
from market.runtime.p2.events import StoreEventLog
from market.runtime.p2.live import LiveFrames
from market.runtime.p2.macro_feed import MacroFeed
from market.runtime.p2.rule_windows import expiry_reference, liq_start_ms, liq_window
from market.runtime.p2.runner import PART_SENTINELS, RoundResult, Runner
from market.runtime.p2.sliding import SlidingWindow
from market.runtime.p2.snapshot import Extras, carry_live
from market.runtime.p2.states import Meta, P2States, meta_record, state_records
from market.runtime.p2.step import PART_STRUCTURE, StepOutput, without_traps
from market.runtime.tuning import HOUR_MS, MINUTE_MS
from market.sentinel.types import DataKind, Snapshot
from market.storage import StorageError

__all__ = ["BLOCK_PIVOTS", "BLOCK_RANGE", "BLOCK_SENTINELS", "P2Inputs", "P2Pipeline", "P2Result"]

_log = get_logger(__name__)

BLOCK_RANGE: Final = "range"
BLOCK_PIVOTS: Final = "pivots"
BLOCK_SENTINELS: Final = "sentinels"
_NOT_READY: Final = "结构状态还在重建"
_FOREVER_MS: Final = 2**62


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
        step: 这一步的计算器输出（P4 抽取结构序列用）；整轮跳过时为 None。欠着一次从零重建时
            不带套单（见 `step.without_traps`），页面上的块不受影响。
        catching_up: 中间断过档，正等着从断档之前补算过来（见 `p2.ledger`）。块照常能用，但
            `step` 是一步跨过来的，不能当作整点那一刻的读数记下来。
    """

    blocks: Mapping[str, BaseModel] = field(default_factory=lambda: MappingProxyType({}))
    extras: LadderExtras | None = None
    new_events: tuple[SentinelEvent, ...] = ()
    failed: tuple[str, ...] = ()
    skipped: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    step: StepOutput | None = None
    catching_up: bool = False


def _breakouts(states: P2States) -> tuple[BreakoutTrack, ...]:
    tracks: list[BreakoutTrack] = []
    for box in (states.box_4h, states.box_1h):
        tracks.extend(box.breakout.past)
        if box.breakout.active is not None:
            tracks.append(box.breakout.active)
    return tuple(sorted(tracks, key=lambda track: (track.brk_ms, track.timeframe)))


@dataclass(slots=True)
class P2Pipeline:
    """线上的 P2。`adopt` / `freeze` 在事件循环线程里调用，`run` 在计算线程里，不会同时进行。

    Attributes:
        pause_ms: 与上一轮相隔超过它，算自己中断过（见 `ledger.pause_limit_ms`）。
    """

    runner: Runner
    store: Store
    frames: LiveFrames
    pause_ms: int = 3 * MINUTE_MS
    _states: P2States | None = None
    _prev: Snapshot | None = None
    _meta: Meta | None = None
    _saved: P2States | None = None
    _reset: bool = False
    _frozen: bool = False
    _walked_ms: int | None = None
    _awake: AwakeWatch = field(init=False)
    _macro: MacroFeed = field(init=False)
    _liq_window: SlidingWindow[LiqBucket] = field(init=False)
    _note: ContextNote = field(init=False)

    def __post_init__(self) -> None:
        runner = self.runner
        self._awake = AwakeWatch(self.pause_ms)
        self._macro = MacroFeed(self.store, runner.rules, runner.symbol, runner.macro)
        self._liq_window = liq_window(self.store, runner.symbol)
        self._note = ContextNote(self.store, runner.symbol)

    @property
    def ready(self) -> bool:
        """状态已准备好，可以出块。"""
        return self._states is not None

    @property
    def meta(self) -> Meta | None:
        """当前状态的来历；还没准备好为 None。`stepped_ms` 是库里那份走到的时刻。"""
        return self._meta

    @property
    def walked_ms(self) -> int | None:
        """线上那份状态走到的时刻；还没准备好为 None。"""
        return self._walked_ms

    @property
    def frozen(self) -> bool:
        """库里那份状态是否定在断档之前（见 `freeze`）。"""
        return self._frozen

    @property
    def _oi_late(self) -> bool:
        return self._meta is not None and self._meta.oi_late

    def note_audit(self, audit_to_ms: int, audit_bars: int) -> None:
        """更新点数基准（见 `Meta.audit_*`）；随下一轮的来历记录一起写库。还没准备好时不做事。"""
        if self._meta is not None:
            self._meta = replace(self._meta, audit_to_ms=audit_to_ms, audit_bars=audit_bars)

    def note_oi_late(self) -> None:
        """在来历里记下「还欠一次从零重建」（见 `Meta.oi_late`），随下一轮一起写库。"""
        if self._meta is not None:
            self._meta = replace(self._meta, oi_late=True)

    def adopt(self, restored: Restored) -> None:
        """换上准备好的状态并整份写回库里（先清掉旧的）；没写成的下一轮再写。

        「上一轮」里补算走不出来的部分（基差、期权、健康……）沿用线上那份，这些规则才不会少比一轮。
        """
        self._prev = carry_live(restored.prev, self._prev)
        self._states, self._meta, self._walked_ms = restored.states, restored.meta, restored.to_ms
        self._saved, self._reset, self._frozen = None, True, False
        self._save(restored.states, restored.meta.stepped_ms)
        _log.info(
            "p2_states_adopted",
            mode=restored.mode,
            stepped_ms=restored.meta.stepped_ms,
            cursor_ms=restored.states.cursor_ms,
        )

    def freeze(self) -> None:
        """把库里那份状态定在现在的位置，直到下一次 `adopt`；线上照常推进、照常出块，只是不落库。"""
        self._frozen = True

    # ------------------------------------------------------------ 取数
    def _liq(self, now_ms: int) -> tuple[LiqBucket, ...]:
        start_ms = liq_start_ms(self.runner.cfg, now_ms)
        return () if start_ms is None else self._liq_window.read(start_ms, now_ms + MINUTE_MS)

    def _record_expiries(self, inputs: P2Inputs) -> None:
        if not inputs.options_fresh or inputs.options is None:
            return
        stats = [
            ExpiryStat(self.runner.symbol, inputs.now_ms, row.expiry, row.max_pain, row.oi_btc)
            for row in inputs.options.expiries
        ]
        self.store.insert_expiry_stats(stats)

    def _extras(self, inputs: P2Inputs, health_since_ms: int | None) -> Extras:
        """P1 的块、强平桶、24 小时前的痛点、经济日历；读库失败只少那一样（记日志）。"""
        kinds: set[DataKind] = {"health"}
        liq: tuple[LiqBucket, ...] = ()
        expiry_prev: tuple[ExpiryStat, ...] = ()
        symbol, cfg = self.runner.symbol, self.runner.cfg
        try:
            liq = self._liq(inputs.now_ms)
            if inputs.options is not None:
                self._record_expiries(inputs)
                expiry_prev = expiry_reference(self.store, symbol, cfg, inputs.now_ms)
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
            health=self._awake.on_this_clock(inputs.health, inputs.now_ms),
            health_since_ms=health_since_ms,
            macro=macro,
            kinds=frozenset(kinds),
        )

    # ------------------------------------------------------------ 落库与出块
    def _save(self, states: P2States, stepped_ms: int) -> None:
        """把变化了的状态写回库里。失败只记日志：内存里的状态照常用，下一轮再写。"""
        version = self.runner.rules.rule_version
        meta = None if self._meta is None else replace(self._meta, stepped_ms=stepped_ms)
        changed = state_records(states, self._saved, version, stepped_ms)
        source = () if meta is None else (meta_record(meta, version, stepped_ms),)
        try:
            self.store.save_calc_states((*changed, *source), replace=self._reset)
        except StorageError:
            _log.exception("p2_states_save_failed", stepped_ms=stepped_ms, replace=self._reset)
            return
        self._saved, self._meta, self._reset = states, meta, False
        if changed:
            _log.info("p2_states_saved", written=len(changed), cursor_ms=states.cursor_ms)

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

    def _context(self, result: RoundResult, range_block: RangeBlock | None) -> str | None:
        """本轮的上下文句，与本轮事件附的是同一句；箱体没算出来、或句子拼不出来为 None。"""
        if range_block is None:
            return None
        snapshot = replace(result.snapshot, range_block=range_block)
        try:
            return self.runner.calcs.context_line(snapshot)
        except Exception as exc:  # 附注拼不出来不许影响出块
            _log.exception("p2_context_line_failed", now_ms=snapshot.ts_ms,
                           error=type(exc).__name__)  # fmt: skip
            return None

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
        since_ms = self._awake.tick(now_ms)  # 先记下：后面读库失败，这一轮也是醒着的
        frame = self.frames.frame(now_ms, inputs.price)
        result = self.runner.run(
            states, frame, self._extras(inputs, since_ms), self._prev, StoreEventLog(self.store),
            isolate=True, eager_profile=True,
        )  # fmt: skip
        self._states, self._prev, self._walked_ms = result.states, result.next_prev, now_ms
        if not self._frozen:
            self._save(result.states, now_ms)
        shown = result.profiled if result.profiled is not None else result.out
        range_block = shown.range_block(self.runner.rules.rule_version)
        blocks, failed = self._blocks(result, range_block, now_ms)
        self._note.write(now_ms, self._context(result, range_block))
        _log.info(
            "p2_round_done",
            now_ms=now_ms,
            blocks=list(blocks),
            failed=failed,
            new_events=len(result.events),
            cursor_ms=result.states.cursor_ms,
            catching_up=self._frozen,
        )
        return P2Result(
            blocks=MappingProxyType(blocks),
            extras=self._ladder_extras(result, range_block, now_ms),
            new_events=result.events,
            failed=tuple(failed),
            step=without_traps(shown) if self._oi_late else shown,
            catching_up=self._frozen,
        )
