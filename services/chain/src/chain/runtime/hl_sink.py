"""`UniverseSink` 的实现：运行器每次轮询 / 每笔被追踪成交的下游（规格 5.4–5.7）。

只做内存里的判定与登记，落库交给写缓冲，所以回调几乎不耗时。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from typing import Final

from chain.calc import hl as hl_calc
from chain.domain import HlCohortRow, HlPositionChange, HlPositionCur, HlTrade, PollGap, StreamGap
from chain.rules import HlCalcRules
from chain.runtime.hl_buffer import HlWriteBuffer
from chain.runtime.hl_liq import LiqWatcher
from chain.runtime.hl_moves import MovesTracker
from chain.runtime.parts import ProfileLike, UniverseLike
from chain.universe import AccountObservation
from common.clock import Clock
from common.logging import get_logger

__all__ = ["HlSink"]

_log = get_logger(__name__)
_MIN_SIZE: Final = 1e-9
_MAX_GAPS: Final = 50_000
"""两轮之间最多记这么多次变化的查询间隔；平时每分钟几十次，满了丢最早的，不让内存一直涨。"""


def _implied_mark(prev: HlPositionCur | None, cur: HlPositionCur) -> float | None:
    """没有标的上下文时，用接口给的名义额反推标记价（同一份响应里的数，口径一致）。"""
    for row in (cur, prev):
        if row is not None and row.position is not None:
            size = abs(row.position.size_base)
            if size > _MIN_SIZE and row.position.position_usd > 0:
                return row.position.position_usd / size
    return None


class HlSink:
    """见模块说明。构造后要先 `restore` 再 `bind`，然后才能交给运行器。"""

    def __init__(
        self,
        *,
        rules: HlCalcRules,
        buffer: HlWriteBuffer,
        moves: MovesTracker,
        liq: LiqWatcher,
        profiles: ProfileLike,
        clock: Clock,
    ) -> None:
        self._rules = rules
        self._buffer = buffer
        self._moves = moves
        self._liq = liq
        self._profiles = profiles
        self._clock = clock
        self._universe: UniverseLike | None = None
        self._cohorts: dict[tuple[float, str, str], HlCohortRow] = {}
        self._open: dict[str, HlCohortRow] = {}
        self._last: dict[str, HlPositionCur] = {}  # 没关闭的原班成员最近一次的状态
        self._gaps: deque[PollGap] = deque(maxlen=_MAX_GAPS)

    def bind(self, universe: UniverseLike) -> None:
        """运行器与下游互相引用：先建下游，再把运行器接回来（写回标签用）。"""
        self._universe = universe

    def restore(
        self, cohorts: Sequence[HlCohortRow], positions: Sequence[HlPositionCur] = ()
    ) -> None:
        """重启后恢复原班地址登记，以及其中没关闭的成员最近一次的状态。"""
        self._remember(cohorts)
        self._last = {cur.address: cur for cur in positions if cur.address in self._open}

    def cohorts(self) -> tuple[HlCohortRow, ...]:
        """全部原班登记（含已关闭的），顺序不保证。"""
        return tuple(self._cohorts.values())

    def cohort_last(self) -> tuple[HlPositionCur, ...]:
        """没关闭的原班成员最近一次轮询的状态；减到小额、不再被追踪的也在内。"""
        return tuple(self._last.values())

    def take_gaps(self) -> tuple[PollGap, ...]:
        """取走上次以来每次仓位变化的查询间隔（算群体净变化时判断变化发生在哪一段）。"""
        taken = tuple(self._gaps)
        self._gaps.clear()
        return taken

    def drop_closed_cohorts(self, cutoff_ms: int) -> int:
        """忘掉早就关闭的登记，与库里的清理同一口径；返回条数。"""
        kept = {
            key: row
            for key, row in self._cohorts.items()
            if row.closed_ms is None or row.closed_ms >= cutoff_ms
        }
        dropped = len(self._cohorts) - len(kept)
        self._cohorts = kept
        return dropped

    # ------------------------------------------------------------ UniverseSink
    async def on_account(self, observation: AccountObservation) -> None:
        """最新状态、仓位变化、原班登记、动向确认、疑似强平。"""
        cur, now_ms = observation.cur, self._clock.now_ms()
        self._buffer.add_position(cur)
        change = self._change(observation)
        if change is not None:
            self._buffer.add_change(change)
            if observation.prev is not None:
                self._gaps.append(PollGap(cur.address, observation.prev.ts_ms, cur.ts_ms))
        rows = hl_calc.update_cohorts(
            self._open.get(cur.address), cur, self._rules.cost_band.width_usd
        )
        if rows:
            self._remember(rows)
            self._buffer.add_cohorts(rows)
        if cur.address in self._open:
            self._last[cur.address] = cur
        else:
            self._last.pop(cur.address, None)
        self._moves.confirm(observation.state, observation.mark_price, now_ms)
        self._check_liquidation(observation, change)

    async def on_trade(self, trade: HlTrade, sizes: Mapping[str, float]) -> None:
        """被追踪一方或双方的成交：落库，并交给动向判定。"""
        rows = hl_calc.tracked_trades(trade, sizes)
        self._buffer.add_trades(rows)
        self._moves.add(rows)

    async def on_gap(self, gap: StreamGap) -> None:
        """缺口期间的成交补不回来；仓位由运行器的补扫找回，这里只留下痕迹。"""
        _log.warning(
            "hl_trade_gap", symbol=gap.symbol, from_ms=gap.from_ms, to_ms=gap.to_ms,
            gap_ms=gap.to_ms - gap.from_ms,
        )  # fmt: skip

    async def refresh_profile(self, address: str) -> None:
        """画像增量并写回标签；取数或写库失败原样抛给运行器（它记日志、下次再排）。"""
        month, week = await self._profiles.refresh(address)
        self._moves.set_profile(month.tag, week)
        if month.tag is not None and self._universe is not None:
            self._universe.apply_tag(address, month.tag, month.rule_version)
        _log.info(
            "hl_profile_refreshed", address=address, tag=month.tag, rounds_n=month.rounds_n,
            win_rate_pct=month.win_rate_pct, net_pnl_usd=month.net_pnl_usd,
        )  # fmt: skip

    # ------------------------------------------------------------ 内部
    def _change(self, observation: AccountObservation) -> HlPositionChange | None:
        prev, cur = observation.prev, observation.cur
        mark = observation.mark_price or _implied_mark(prev, cur)
        if mark is None:
            if prev is not None and abs(prev.size_base - cur.size_base) > _MIN_SIZE:
                _log.warning("hl_change_without_price", address=cur.address, ts_ms=cur.ts_ms)
            return None
        return hl_calc.diff_position(prev, cur, mark_price=mark, cause=observation.cause)

    def _remember(self, rows: Sequence[HlCohortRow]) -> None:
        for row in rows:
            self._cohorts[row.band_lo, row.side, row.address] = row
            if row.closed_ms is None:
                self._open[row.address] = row
            elif (known := self._open.get(row.address)) is not None and (
                known.band_lo, known.side) == (row.band_lo, row.side):  # fmt: skip
                del self._open[row.address]

    def _check_liquidation(
        self, observation: AccountObservation, change: HlPositionChange | None
    ) -> None:
        low, high = observation.price_lo, observation.price_hi
        if low is None or high is None:
            return
        suspect = hl_calc.detect_suspect(
            observation.prev, observation.cur, price_lo=low, price_hi=high, rules=self._rules
        )
        if suspect is not None:
            self._liq.open(suspect, change)
