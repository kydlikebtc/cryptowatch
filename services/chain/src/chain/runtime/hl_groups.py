"""各群体的净变化在运行时里的那一半：登记成员、查仓位变动表、存取登记（P6 规格 4.2）。

算法在 `chain.calc.hl.group_ledger` 与 `group_flow`；这里只管什么时候读写，
以及算不出时把原因写进日志。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from chain.calc import hl as hl_calc
from chain.calc.hl import EMPTY_LEDGER, GroupFlows, GroupLedger, LedgerLimits
from chain.domain import PollGap
from chain.ports import ChainStore
from chain.rules import ChainRules
from chain.runtime import states
from chain.runtime.tuning import HOUR_MS
from chain.universe import UniverseSnapshot
from common.logging import get_logger
from contract import GroupFlow, HlGroup

__all__ = ["LEDGER_VERSION", "GroupTracker"]

_log = get_logger(__name__)

LEDGER_VERSION: Final = "hl-groups-1"
"""登记的格式版本；只在字段含义变了时才换（换了要重新攒满 24 小时）。"""
_SECOND_MS: Final = 1_000


def _limits(rules: ChainRules) -> LedgerLimits:
    freshness = rules.universe.freshness_s
    max_gap_ms = round(freshness.hot * _SECOND_MS)
    return LedgerLimits(
        max_gap_ms=max_gap_ms,
        late_ms=round(freshness.tail * _SECOND_MS),
        keep_ms=max(hl_calc.FLOW_WINDOWS_H) * HOUR_MS + max_gap_ms,
        max_stale_pct=rules.hl_calc.coverage.degraded_stale_pct,
    )


class GroupTracker:
    """登记状态的持有者。`step` 在事件循环里调；其余方法只读写库，可以放进线程。"""

    def __init__(self, symbol: str, store: ChainStore, rules: ChainRules) -> None:
        self._symbol = symbol
        self._store = store
        self._freshness = rules.universe.freshness_s
        self._limits = _limits(rules)
        self._ledger = EMPTY_LEDGER
        self._saved = EMPTY_LEDGER

    def restore(self) -> None:
        """读回登记；没有或格式变了就从头攒（同步）。

        Raises:
            chain.errors.StorageError: 读库失败。
        """
        saved = states.load_or_none(self._store, states.KEY_HL_GROUPS, GroupLedger, LEDGER_VERSION)
        self._ledger = self._saved = saved or EMPTY_LEDGER
        _log.info("hl_groups_restored", found=saved is not None, cursor_ms=self._ledger.cursor_ms,
                  spans=len(self._ledger.spans), watched=len(self._ledger.observed))  # fmt: skip

    def step(self, snapshot: UniverseSnapshot, gaps: Sequence[PollGap], now_ms: int) -> GroupLedger:
        """登记本轮的成员。"""
        fresh, stale = hl_calc.split_fresh(snapshot.positions, now_ms, self._freshness)
        self._ledger = hl_calc.step_ledger(
            self._ledger, fresh, stale, gaps, now_ms=now_ms, limits=self._limits
        )
        return self._ledger

    def flows(
        self, ledger: GroupLedger, snapshot: UniverseSnapshot, now_ms: int, *, flushed: bool
    ) -> GroupFlows:
        """两个窗口的净变化（同步，读库）。

        Args:
            flushed: 快照之前的仓位变化是否都已落库；没有的话变动表比快照旧，这一轮不算。

        Raises:
            chain.errors.StorageError: 读库失败。
        """
        if not flushed:
            _log.warning("hl_group_flow_skipped", reason="changes_not_flushed", now_ms=now_ms)
            return hl_calc.NO_FLOWS
        h1, h24 = (
            self._window(ledger, snapshot, now_ms - hours * HOUR_MS, now_ms)
            for hours in hl_calc.FLOW_WINDOWS_H
        )
        _log.info("hl_group_flow_built", now_ms=now_ms, known_1h=h1 is not None,
                  known_24h=h24 is not None, registered=ledger.cursor_ms == now_ms,
                  watched_from_ms=ledger.observed[-1][0] if ledger.observed else None,
                  spans=len(ledger.spans), unclear=len(ledger.gaps))  # fmt: skip
        return GroupFlows(h1=h1, h24=h24)

    @staticmethod
    def watched_since(ledger: GroupLedger, now_ms: int, *, flushed: bool) -> int | None:
        """从哪一刻起一直看着，给现价带的加减仓用；与 `flows` 同一份登记、同一个落库条件。

        Args:
            flushed: 见 `flows`：没落库的变化表里查不到，照加会少算，这一轮当作不知道。
        """
        return hl_calc.watched_since(ledger, now_ms) if flushed else None

    def _window(
        self, ledger: GroupLedger, snapshot: UniverseSnapshot, since_ms: int, now_ms: int
    ) -> Mapping[HlGroup, GroupFlow] | None:
        if not hl_calc.window_known(ledger, since_ms, now_ms):
            return None  # 先判断再查库：刚部署的头一天不必每分钟白查一遍
        # 快照比 now_ms 晚取一瞬，期间到的变化也要读进来，否则与快照对不上
        until_ms = now_ms + self._limits.max_gap_ms
        edges = self._store.position_edges(self._symbol, since_ms + 1, until_ms)
        return hl_calc.group_flow(
            ledger, snapshot.positions, edges, since_ms=since_ms, now_ms=now_ms,
            limits=self._limits,
        )  # fmt: skip

    def save(self, ledger: GroupLedger, now_ms: int) -> None:
        """登记有变化才写（同步）。

        Raises:
            chain.errors.StorageError: 写库失败；下一轮会带着更新的登记再写。
        """
        if ledger is self._saved:
            return
        states.save(
            self._store, states.KEY_HL_GROUPS, ledger, rule_version=LEDGER_VERSION,
            cursor_ms=ledger.cursor_ms, now_ms=now_ms,
        )  # fmt: skip
        self._saved = ledger
