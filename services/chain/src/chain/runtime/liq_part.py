"""`liq_est` 块：推进清算估算模型，再组装（规格第 7 节 / 9.3）。全部同步，在线程里跑。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

from chain.calc import liq_est as liq_calc
from chain.calc.liq_est import CalibrationAttempt, CalibrationResult, LiqEstInputs, LiqEstState
from chain.domain import CexVenue, LiqMinute
from chain.errors import MarketDbError
from chain.ports import ChainStore, MarketReader
from chain.rules import LiqEstRules
from chain.runtime import states
from chain.runtime.liq_inputs import LiqInputs
from chain.runtime.market_view import last_price, market_ready, oi_window
from chain.runtime.receipts import GapGate, find_filled
from chain.runtime.states import Held
from chain.runtime.tuning import HOUR_MS, S_MS, Tuning, floor_to
from common.logging import get_logger
from contract import LiqEstBlock

__all__ = ["LiqPart"]

_log = get_logger(__name__)
_PROFILE_LONG: Final = "major"


@dataclass(slots=True)
class LiqPart:
    """模型状态与组装。`halted` 与 `persist` 见 `CexPart`。"""

    symbol: str
    venues: tuple[CexVenue, ...]
    store: ChainStore
    market: MarketReader
    rules: LiqEstRules
    tuning: Tuning
    grace_ms: int
    halted: Callable[[], bool] = lambda: False
    persist: bool = True
    _held: Held[LiqEstState] | None = None
    _lagging: tuple[CexVenue, ...] = ()
    _inputs: LiqInputs = field(init=False)
    _gate: GapGate = field(init=False)

    def __post_init__(self) -> None:
        self._inputs = LiqInputs(self.symbol, self.venues, self.store, self.market, self.rules)
        self._gate = GapGate(round(self.tuning.gap_hold_s * S_MS))

    @property
    def _state(self) -> LiqEstState | None:
        return None if self._held is None else self._held.state

    def build(self, now_ms: int) -> LiqEstBlock:
        """推进到最近一个数据到齐的 5 分钟边界，组装整个块；推进失败时用上次的状态。"""
        mmr = liq_calc.mmr_by_venue(self.store.mmr_tiers(self.symbol), self.venues, self.rules)
        try:
            self._held = self._advance(now_ms, mmr)
        except Exception as exc:
            _log.exception("liq_est_advance_failed", error=type(exc).__name__)
        state = self._state if self._state is not None and self._state.cursor_ms else None
        since = now_ms - round(self.rules.swept.window_h * HOUR_MS)
        return liq_calc.build_liq_est_block(
            LiqEstInputs(
                symbol=self.symbol,
                now_ms=now_ms,
                price=last_price(self.market, self.symbol, now_ms, self.tuning.price_max_age_min),
                state=state,
                oi_base=self._latest_oi(now_ms),
                mmr=mmr,
                liq_minutes=self._liq_minutes(since, now_ms),
                liq_orders=self.store.liq_orders(self.symbol, since, now_ms + 1),
                # 旧规则下的校准也要读出来：由计算器标成 stale，而不是当成「从未校准」
                calibration=states.load_or_none(
                    self.store, states.KEY_CALIBRATION, CalibrationResult, None
                ),
                lagging=self._lagging,
                attempt=states.load_or_none(
                    self.store, states.KEY_CALIBRATION_ATTEMPT, CalibrationAttempt, None
                ),
            ),
            self.rules,
        )

    # ------------------------------------------------------------ 模型推进
    def _advance(self, now_ms: int, mmr: dict[CexVenue, float]) -> Held[LiqEstState]:
        window_ms = round(self.rules.profiles[_PROFILE_LONG].window_h * HOUR_MS)
        held = self._usable(now_ms, window_ms)
        begun = held.state.cursor_ms
        horizon = self._inputs.horizon(begun, now_ms, self.grace_ms, self._gate)
        self._note_lagging(horizon.lagging)
        start_ms = begun or floor_to(now_ms - window_ms, HOUR_MS)
        steps = 0
        while start_ms < horizon.end_ms and not self.halted():
            next_hour = floor_to(start_ms, HOUR_MS) + self.tuning.rebuild_chunk_h * HOUR_MS
            stop_ms = min(horizon.end_ms, next_hour)
            piece = self._inputs.read(start_ms, stop_ms)
            state = liq_calc.step_liq_est(held.state, piece.buckets, mmr, self.rules)
            receipt = held.receipt.extended(
                piece.short, cursor_ms=state.cursor_ms, since_ms=now_ms - window_ms
            )
            held, steps, start_ms = Held(state, receipt), steps + len(piece.buckets), stop_ms
        if steps:
            self._save(held, now_ms)
            _log.info(
                "liq_est_advanced", from_ms=begun, cursor_ms=held.state.cursor_ms, buckets=steps,
                mmr=mmr, short=len(held.receipt.short),
            )  # fmt: skip
        return held

    def _usable(self, now_ms: int, window_ms: int) -> Held[LiqEstState]:
        """手上能接着用的状态；太旧、或走过的历史后来又补进了数据，都从空状态重来。"""
        held = self._held or states.load_held(
            self.store, states.KEY_LIQ_EST, LiqEstState, self.rules.rule_version
        )
        fresh = Held(liq_calc.initial_liq_est_state(self.rules))
        if held is None or not held.state.cursor_ms:
            return fresh
        if now_ms - held.state.cursor_ms > window_ms:
            _log.warning("liq_est_state_too_old", cursor_ms=held.state.cursor_ms)
            return fresh
        filled = find_filled(held.receipt, self._inputs.loaders())
        if filled is not None:
            _log.warning(
                "liq_est_state_rebuild", reason="这段历史后来补进了数据", venue=filled.venue,
                kind=filled.kind, from_ms=filled.start_ms, to_ms=filled.end_ms, had=filled.got,
                cursor_ms=held.state.cursor_ms,
            )  # fmt: skip
            return fresh
        return held

    def _save(self, held: Held[LiqEstState], now_ms: int) -> None:
        if self.persist:
            states.save_held(
                self.store, states.KEY_LIQ_EST, held, rule_version=self.rules.rule_version,
                now_ms=now_ms,
            )  # fmt: skip

    def _note_lagging(self, lagging: tuple[CexVenue, ...]) -> None:
        if lagging != self._lagging:
            _log.warning("liq_est_venues_lagging", venues=lagging, before=self._lagging)
        self._lagging = lagging

    # ------------------------------------------------------------ 组装用的读数
    def _latest_oi(self, now_ms: int) -> dict[CexVenue, float]:
        """各所近一小时内最新的单边 OI；没有的不列。"""
        found: dict[CexVenue, float] = {}
        for venue in self.venues:
            points = oi_window(self.store, venue, self.symbol, now_ms - HOUR_MS, now_ms + 1)
            if points:
                found[venue] = points[-1].oi_base
        return found

    def _liq_minutes(self, since_ms: int, now_ms: int) -> tuple[LiqMinute, ...] | None:
        """实际强平桶；只读市场库不可用为 None（块里输出 null，而不是当成没有强平）。"""
        if not market_ready(self.market, self.symbol):
            return None
        try:
            return self.market.liq_minutes(self.symbol, since_ms, now_ms)
        except MarketDbError as exc:
            _log.warning("liq_minutes_failed", detail=str(exc)[:200])
            return None
