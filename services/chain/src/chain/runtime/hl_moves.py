"""动向判定的有状态外壳：成交攒齐再喂、谁有资格出事件、确认、重启后接着算（规格 5.6）。

计算器 `step_moves` 是纯函数，但有四件事只有运行时知道：
- **同一毫秒的多笔成交要一次给齐**：大单一次吃掉许多挂单，成交编号不同、时刻相同，而计算器的
  游标按时刻推进。所以成交先放 `settle_ms` 再喂；
- **鲸标记要有黏性**：鲸把仓位平掉之后名义额是 0，若按当下的名义额判断，刚发生的「平仓」会因为
  「不再是鲸」而消失。近 `window_h` 小时内当过鲸的都保留资格；
- **刚获得资格的地址要补前文**：从零开到 $1,000 万往往是几十笔成交，越过门槛的只有最后几笔，
  不补前面的就会把「开仓」认成「加仓」；
- **轮询结果比成交快**：它已经包含最近一两秒的成交，而那些成交还没到齐。立刻拿来确认，会把刚开的仓
  倒推成一笔方向相反的平仓。所以轮询结果也先放着，等不晚于它的成交都喂完再确认。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from chain.calc import hl as hl_calc
from chain.calc.hl import MoverIdentity, MovesState
from chain.calc.hl._moves_keep import move_order
from chain.domain import (
    HlAccountState,
    HlPositionChange,
    HlPositionCur,
    HlProfile,
    HlTag,
    HlTrackedTrade,
)
from chain.profile import is_whale
from chain.rules import ProfileRules
from chain.runtime.tuning import HOUR_MS
from common.logging import get_logger
from contract import RecentPnl, SmartEvent

__all__ = ["HlMemory", "MovesTracker", "account_from_row", "recent_pnl"]

_log = get_logger(__name__)
_EVENT_TAGS: Final = frozenset({"smart", "weak"})
Segments = Callable[[], Iterator[Sequence[HlTrackedTrade]]]


@dataclass(frozen=True, slots=True)
class HlMemory:
    """重启后从库里读回来、用来恢复动向判定的东西。

    Attributes:
        state: 上次保存的状态；没有或规则变了为 None（从 `trades` 重建）。
        trades: 成交，升序；至少从状态游标（没有状态时为窗口起点）开始，更早的由计算器跳过。
        changes: 事件窗口内的仓位变化，用来找回「当过鲸」的地址。
    """

    state: MovesState | None = None
    trades: tuple[HlTrackedTrade, ...] = ()
    changes: tuple[HlPositionChange, ...] = ()
    positions: tuple[HlPositionCur, ...] = ()
    profiles: tuple[HlProfile, ...] = ()


def recent_pnl(profile: HlProfile) -> RecentPnl:
    """7 天窗口的画像 → 动向卡上的统计。"""
    return RecentPnl(
        pnl_usd=profile.net_pnl_usd, rounds_n=profile.rounds_n, win_rate_pct=profile.win_rate_pct
    )


def account_from_row(row: HlPositionCur) -> HlAccountState:
    """落库的最新状态 → 账户状态（重启后用它确认停机前那几笔动作）。"""
    return HlAccountState(
        address=row.address,
        ts_ms=row.ts_ms,
        account_value_usd=row.account_value_usd,
        total_ntl_usd=row.total_ntl_usd,
        maint_margin_usd=row.maint_margin_usd,
        withdrawable_usd=row.withdrawable_usd,
        positions=() if row.position is None else (row.position,),
        n_positions=row.n_positions,
    )


def _order(trade: HlTrackedTrade) -> tuple[int, int, str]:
    return trade.ts_ms, trade.tid, trade.address


class MovesTracker:
    """见模块说明。只在事件循环线程里使用。"""

    def __init__(
        self, *, symbol: str, rules: ProfileRules, window_h: float, settle_ms: int, adopt_ms: int
    ) -> None:
        self._symbol = symbol
        self._rules = rules
        self._window_h = window_h
        self._settle_ms = settle_ms
        self._adopt_ms = adopt_ms
        self._state = hl_calc.initial_moves_state(rules)
        self._pending: list[HlTrackedTrade] = []
        self._polled: dict[str, HlAccountState] = {}  # 等成交到齐之后再拿来确认的轮询结果
        self._fed: deque[HlTrackedTrade] = deque()  # 近 adopt_ms 内喂过的成交，补前文用
        self._tags: dict[str, HlTag] = {}
        self._d7: dict[str, RecentPnl] = {}
        self._whale_ms: dict[str, int] = {}
        self._watched: frozenset[str] = frozenset()

    @property
    def state(self) -> MovesState:
        """当前状态（不可变，可以直接交给别的线程保存）。"""
        return self._state

    def set_profile(self, tag: HlTag | None, d7: HlProfile) -> None:
        """记下一个地址的最新画像。"""
        if tag is not None:
            self._tags[d7.address] = tag
        self._d7[d7.address] = recent_pnl(d7)

    def add(self, trades: Sequence[HlTrackedTrade]) -> None:
        """收下新成交；到齐之后由 `advance` 喂给计算器。"""
        self._pending.extend(trades)

    def watch(self, now_ms: int) -> dict[str, MoverIdentity]:
        """此刻有资格出事件的地址及其身份。"""
        since = now_ms - round(self._window_h * HOUR_MS)
        whales = {address for address, ts in self._whale_ms.items() if ts >= since}
        tagged = {address for address, tag in self._tags.items() if tag in _EVENT_TAGS}
        return {
            address: MoverIdentity(
                self._tags.get(address), address in whales, self._d7.get(address)
            )
            for address in sorted(whales | tagged)
        }

    def advance(self, now_ms: int) -> None:
        """把已经到齐的成交喂给计算器，再用同样到齐了的轮询结果确认。"""
        cut_ms = now_ms - self._settle_ms
        ready = sorted((t for t in self._pending if t.ts_ms <= cut_ms), key=_order)
        if ready:
            self._feed(ready, cut_ms, now_ms)
        due = [account for account in self._polled.values() if account.ts_ms <= cut_ms]
        for account in due:
            del self._polled[account.address]
            self._state = hl_calc.confirm_moves(self._state, account, self._symbol, self._rules)

    def _feed(self, ready: Sequence[HlTrackedTrade], cut_ms: int, now_ms: int) -> None:
        self._pending = [t for t in self._pending if t.ts_ms > cut_ms]
        self._note_whales(ready)
        watch = self.watch(now_ms)
        self._adopt(watch, now_ms)
        self._state = self._step(self._state, ready, watch, now_ms)
        self._fed.extend(ready)
        while self._fed and self._fed[0].ts_ms < now_ms - self._adopt_ms:
            self._fed.popleft()

    def confirm(self, account: HlAccountState, mark_price: float | None, now_ms: int) -> None:
        """收下一次轮询结果：鲸标记立即更新，动作等不晚于它的成交都到齐后再确认。"""
        for position in account.positions:
            price = mark_price or position.entry_price
            self._note_whale(account.address, abs(position.size_base) * price, account.ts_ms)
        self._polled[account.address] = account
        self.advance(now_ms)

    def events(self, now_ms: int, max_events: int) -> tuple[SmartEvent, ...]:
        """对外的动向事件。"""
        return hl_calc.to_smart_events(
            self._state, self.watch(now_ms), now_ms=now_ms, window_h=self._window_h,
            max_events=max_events, rules=self._rules,
        )  # fmt: skip

    def restore(
        self,
        memory: HlMemory,
        now_ms: int,
        segments: Segments | None = None,
        *,
        save: Callable[[MovesState], None] | None = None,
    ) -> None:
        """重启后恢复：接上停机期间已落库的成交，并用库里最新的仓位确认停机前的动作。

        Args:
            segments: 分段给出 `memory.trades` 该有的成交（升序、首尾相接），会从头取两遍；
                None 时直接用 `memory.trades`。规则改版后要重放 72 小时，一次读进内存放不下。
            save: 每喂完一段调一次，把进度存下来：中途被杀掉时下次从这里接着算。
        """
        source = segments or (lambda: iter((memory.trades,)))
        self._recall_identities(memory)
        for trades in source():  # 先认出谁当过鲸：越过门槛的往往是最后几笔，前文也要算上
            self._note_whales(trades)
        watch = self.watch(now_ms)
        state = memory.state or hl_calc.initial_moves_state(self._rules)
        count = 0
        for trades in source():
            if not trades:
                continue
            state = self._step(state, trades, watch, now_ms)
            count += len(trades)
            self._fed.extend(t for t in trades if t.ts_ms >= now_ms - self._adopt_ms)
            if save is not None:
                save(state)
        self._state, self._watched = self._confirmed(state, memory.positions), frozenset(watch)
        _log.info(
            "hl_moves_restored", from_state=memory.state is not None, trades=count,
            moves=len(state.moves), watched=len(watch), cursor_ms=state.cursor_ms,
        )  # fmt: skip

    def _recall_identities(self, memory: HlMemory) -> None:
        """从画像、仓位变化与最新仓位里找回标签与「当过鲸」的地址。"""
        for profile in memory.profiles:
            if profile.tag is not None:
                self._tags[profile.address] = profile.tag
            if profile.window_days == self._rules.short_window_days:
                self._d7[profile.address] = recent_pnl(profile)
        for change in memory.changes:
            size = max(abs(change.prev_size), abs(change.new_size))
            self._note_whale(change.address, size * change.mark_price, change.ts_ms)
        for row in memory.positions:
            if row.position is not None:
                self._note_whale(row.address, row.position.position_usd, row.ts_ms)

    def _confirmed(self, state: MovesState, positions: Sequence[HlPositionCur]) -> MovesState:
        waiting = {move.address for move in state.moves if not move.confirmed}
        for row in positions:
            if row.address in waiting:
                state = hl_calc.confirm_moves(
                    state, account_from_row(row), self._symbol, self._rules
                )
        return state

    # ------------------------------------------------------------ 内部
    def _step(
        self,
        state: MovesState,
        trades: Sequence[HlTrackedTrade],
        watch: Mapping[str, MoverIdentity],
        now_ms: int,
    ) -> MovesState:
        return hl_calc.step_moves(
            state, trades, watch, now_ms=now_ms, window_h=self._window_h, rules=self._rules
        )

    def _note_whales(self, trades: Sequence[HlTrackedTrade]) -> None:
        for trade in trades:
            size = max(abs(trade.prev_size_base), abs(trade.new_size_base))
            self._note_whale(trade.address, size * trade.price, trade.ts_ms)

    def _note_whale(self, address: str, notional_usd: float, ts_ms: int) -> None:
        if is_whale(notional_usd, self._rules):
            self._whale_ms[address] = max(ts_ms, self._whale_ms.get(address, 0))

    def _adopt(self, watch: Mapping[str, MoverIdentity], now_ms: int) -> None:
        """给刚获得资格的地址补上近 `adopt_ms` 内已经喂过、当时被忽略的成交。"""
        known = {move.address for move in self._state.moves}
        fresh = {a: watch[a] for a in watch if a not in self._watched and a not in known}
        self._watched = frozenset(watch)
        past = [trade for trade in self._fed if trade.address in fresh]
        if not past:
            return
        empty = hl_calc.initial_moves_state(self._rules)
        adopted = self._step(empty, sorted(past, key=_order), fresh, now_ms).moves
        moves = sorted((*self._state.moves, *adopted), key=move_order)
        self._state = replace(self._state, moves=tuple(moves))
        _log.info("hl_moves_adopted", addresses=sorted({m.address for m in adopted}),
                  moves=len(adopted))  # fmt: skip
