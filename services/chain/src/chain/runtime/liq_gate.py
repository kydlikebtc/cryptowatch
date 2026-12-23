"""强平确认的放行：与调度器共用 `event` 类的记账，急跌时不许把热层刷新挤停（规格 5.1）。"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Final

from chain.rules import BudgetRules
from chain.universe import BudgetState

__all__ = ["ConfirmGate"]

_WINDOW_S: Final = 60.0


class ConfirmGate:
    """一次确认查询能不能现在发。

    一次确认要花成交触发的刷新十倍的权重。不加限制的话，九条疑似就用完 `event` 的配额，几十条会让
    调度器在一分钟里派不出任何轮询。所以每分钟至多用 `event` 配额的 `share`；额外的只在桶里过半
    空闲时放行。花掉的照常记在 `event` 名下，调度器会相应少派成交刷新。
    """

    def __init__(
        self,
        rules: BudgetRules,
        state: Callable[[], BudgetState],
        *,
        share: float,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cost = rules.weights.fills_page
        self._own_limit = rules.quotas_per_min.event * share
        self._slack = rules.burst / 2
        self._state = state
        self._monotonic = monotonic
        self._starts: deque[float] = deque()

    def take(self) -> bool:
        """可以发就占下一次并返回 True；额度暂停期间、或本分钟的份额用完且没有富余时返回 False。"""
        now_s, state = self._monotonic(), self._state()
        while self._starts and self._starts[0] <= now_s - _WINDOW_S:
            self._starts.popleft()
        if state.paused_until_ms is not None:
            return False
        own = (len(self._starts) + 1) * self._cost
        if own > self._own_limit * state.rate_factor and state.available < self._slack:
            return False
        self._starts.append(now_s)
        return True
