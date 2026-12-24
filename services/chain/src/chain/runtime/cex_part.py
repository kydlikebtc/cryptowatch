"""`cex_positions` 块：推进各所的批次状态机，再组装（规格第 6 节 / 9.2）。全部同步，在线程里跑。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from chain.calc import cex as cex_calc
from chain.calc.cex import BatchState, CexBlockInputs
from chain.domain import CexVenue, DataRes, RatioKind, RatioPoint
from chain.ports import ChainStore, MarketReader
from chain.rules import CexRules
from chain.runtime import states
from chain.runtime.cex_inputs import CexInputs, grace_ms, load_hours
from chain.runtime.market_view import last_price
from chain.runtime.receipts import GapGate, find_filled
from chain.runtime.states import Held
from chain.runtime.tuning import DAY_MS, HOUR_MS, S_MS, Tuning, floor_to
from common.logging import get_logger
from contract import CexPositionsBlock, CostBand
from contract.cex_positions import TILT_ROWS

__all__ = ["CexPart", "grace_ms", "load_hours"]

_log = get_logger(__name__)
_RESOLUTIONS: tuple[DataRes, ...] = ("5m", "1h")


@dataclass(slots=True)
class CexPart:
    """各所的批次状态与组装。

    Attributes:
        halted: 停机时返回 True；重建 30 天历史要一会儿，每读完一段就看一眼要不要停。
        persist: 要不要把推进后的状态存进库；`once` 命令不存（它没有补历史，不该留下半份状态）。
    """

    symbol: str
    venues: tuple[CexVenue, ...]
    store: ChainStore
    market: MarketReader
    rules: CexRules
    tuning: Tuning
    halted: Callable[[], bool] = lambda: False
    persist: bool = True
    _held: dict[CexVenue, Held[BatchState]] = field(default_factory=dict)
    _inputs: CexInputs = field(init=False)
    _gate: GapGate = field(init=False)

    def __post_init__(self) -> None:
        self._inputs = CexInputs(self.symbol, self.store, self.market, self.rules, self.tuning)
        self._gate = GapGate(round(self.tuning.gap_hold_s * S_MS))

    @property
    def _states(self) -> dict[CexVenue, BatchState]:
        return {venue: held.state for venue, held in self._held.items()}

    @property
    def cursors(self) -> Mapping[CexVenue, int]:
        """各所的批次已经推进到哪个整点；还没有状态的不在里面。与最近一次 `build` 的块对应。"""
        return {venue: state.cursor_ms for venue, state in self._states.items()}

    def build(self, now_ms: int, hl_cost_bands: tuple[CostBand, ...] | None) -> CexPositionsBlock:
        """推进到最近一个数据到齐的整点，组装整个块。单所推进失败时用它上次的状态。"""
        for venue in self.venues:
            try:
                self._held[venue] = self._advance(venue, now_ms)
            except Exception as exc:
                _log.exception("cex_advance_failed", venue=venue, error=type(exc).__name__)
        return cex_calc.build_cex_block(
            CexBlockInputs(
                symbol=self.symbol,
                now_ms=now_ms,
                price=last_price(self.market, self.symbol, now_ms, self.tuning.price_max_age_min),
                venues=self.venues,
                states=self._states,
                ratios=self._ratios(now_ms),
                hl_cost_bands=hl_cost_bands,
                max_lag_h=self.tuning.batch_max_lag_h,
                tilt_max_periods=self.tuning.tilt_max_periods,
            ),
            self.rules,
        )

    # ------------------------------------------------------------ 批次状态机
    def _advance(self, venue: CexVenue, now_ms: int) -> Held[BatchState]:
        history_ms = round((self.rules.baseline.window_days + 1) * DAY_MS)
        held = self._usable(venue, now_ms, history_ms)
        begun = held.state.cursor_ms
        end_ms = self._inputs.target(venue, begun, now_ms, self._gate)
        start_ms = begun or floor_to(now_ms - history_ms, HOUR_MS)
        done = 0
        while start_ms < end_ms and not self.halted():
            stop_ms = min(end_ms, start_ms + self.tuning.rebuild_chunk_h * HOUR_MS)
            piece = self._inputs.read(venue, start_ms, stop_ms)
            state = cex_calc.step_batches(held.state, piece.hours, self.rules)
            receipt = held.receipt.extended(
                piece.short, cursor_ms=state.cursor_ms, since_ms=now_ms - history_ms
            )
            held, done, start_ms = Held(state, receipt), done + len(piece.hours), stop_ms
        if held.state.cursor_ms != begun:
            self._save(venue, held, now_ms)
            _log.info(
                "cex_state_advanced", venue=venue, from_ms=begun, cursor_ms=held.state.cursor_ms,
                hours=done, batches=len(held.state.batches), short=len(held.receipt.short),
            )  # fmt: skip
        return held

    def _usable(self, venue: CexVenue, now_ms: int, history_ms: int) -> Held[BatchState]:
        """手上能接着用的状态；太旧、或走过的历史后来又补进了数据，都从空状态重来。"""
        held = self._held.get(venue) or states.load_held(
            self.store, states.batch_key(venue), BatchState, self.rules.rule_version
        )
        fresh = Held(cex_calc.initial_batch_state(venue, self.rules))
        if held is None or not held.state.cursor_ms:
            return fresh
        if now_ms - held.state.cursor_ms > history_ms:
            _log.warning("cex_state_too_old", venue=venue, cursor_ms=held.state.cursor_ms)
            return fresh
        filled = find_filled(held.receipt, self._inputs.loaders())
        if filled is not None:
            _log.warning(
                "cex_state_rebuild", venue=venue, reason="这段历史后来补进了数据",
                kind=filled.kind, from_ms=filled.start_ms, to_ms=filled.end_ms, had=filled.got,
                cursor_ms=held.state.cursor_ms,
            )  # fmt: skip
            return fresh
        return held

    def _save(self, venue: CexVenue, held: Held[BatchState], now_ms: int) -> None:
        if self.persist:
            states.save_held(
                self.store, states.batch_key(venue), held, rule_version=self.rules.rule_version,
                now_ms=now_ms,
            )  # fmt: skip

    # ------------------------------------------------------------ 大户倾向
    def _ratios(self, now_ms: int) -> dict[tuple[CexVenue, RatioKind], tuple[RatioPoint, ...]]:
        """各所各口径基线窗口内的点；两种粒度混在一起按时刻升序。"""
        baselines = self.rules.tilt.baseline
        found: dict[tuple[CexVenue, RatioKind], tuple[RatioPoint, ...]] = {}
        for venue, kind in TILT_ROWS:
            if venue not in self.venues:
                continue
            start_ms = now_ms - round((baselines[venue].window_days + 1) * DAY_MS)
            rows = [
                point
                for res in _RESOLUTIONS
                for point in self.store.ratio_points(
                    venue, self.symbol, kind, res, start_ms, now_ms + 1
                )
            ]
            found[venue, kind] = tuple(sorted(rows, key=lambda p: (p.ts_ms, p.period)))
        return found
