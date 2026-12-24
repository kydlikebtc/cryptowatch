"""日度宏观数据的取数（P6 规格 2.1）：链上已实现亏损读 P4 的点序列，稳定币总市值读主循环采的日度表。

只在计算线程里用、只读库。每一轮都重新读：两条序列一共一百来行，不值得为它维护一份缓存。
链上那条由 P4 的宏观任务落库；没启用 P4 时表都不存在，这属于「没有数据」，不是故障。
「有了数据」「读不出来」两种情况的日志只在变化时说一次。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, Literal

from sqlalchemy import inspect

from common.logging import get_logger
from market.p4.macro.pulls import LOSS_METRIC
from market.p4.models import MetricPointRow, p4_table
from market.p4.storage import P4Store
from market.ports import Store
from market.runtime.p2.frames import DAY_MS
from market.sentinel.macro_facts import DailyValue
from market.sentinel.types import EngineCfg, RuleCfg
from market.storage import StorageError
from market.storage.repo import MarketRepo

__all__ = ["DailyFeed"]

_log = get_logger(__name__)
_LOSS: Final = "onchain_loss"
_SHIFT: Final = "stablecoin_shift"
_SPARE_DAYS: Final = 2
"""取数窗口多留的天数：一天是数据日自己，一天是还没过完的今天。"""
_State = Literal["empty", "ready", "failed"]


class DailyFeed:
    """记着每条序列上一轮是什么情形——只用来决定这一轮要不要记日志。"""

    def __init__(self, store: Store, symbol: str, cfg: EngineCfg | None) -> None:
        """
        Args:
            cfg: 宏观哨兵规则；None 表示这条流水线不跑宏观规则。
        """
        self._store = store
        self._cfg = cfg
        # 点序列与行情在同一个库；测试里的替身存储没有这张表，当作没启用 P4
        self._points = P4Store(store._db, symbol) if isinstance(store, MarketRepo) else None
        self._has_table = False
        self._states: dict[str, _State] = {}

    def loss(self, now_ms: int) -> tuple[DailyValue, ...]:
        """链上已实现亏损：可报的那几天，加上最早一天之前的整段基线。"""

        def read(rule: RuleCfg) -> tuple[DailyValue, ...]:
            points = self._points
            if points is None or not self._table_exists(points):
                return ()
            days = rule.param("base_days") + rule.param("max_age_days") + _SPARE_DAYS
            start_ms = now_ms - round(days * DAY_MS)
            # 点序列按「可得时刻」筛：补来的历史可得时刻都很新，数据日的先后要自己排
            found = points.points(LOSS_METRIC, start_ms, now_ms)
            return tuple(
                DailyValue(point.ts_ms, point.value)
                for point in sorted(found, key=lambda point: point.ts_ms)
                if point.value is not None and point.ts_ms >= start_ms
            )

        return self._read(_LOSS, read, now_ms)

    def caps(self, now_ms: int) -> tuple[DailyValue, ...]:
        """稳定币总市值：到今天为止（今天那一点还在变，由规则剔除）。"""

        def read(rule: RuleCfg) -> tuple[DailyValue, ...]:
            days = rule.param("change_days") + rule.param("max_age_days") + _SPARE_DAYS
            rows = self._store.stablecoin_caps(now_ms - round(days * DAY_MS), now_ms + 1)
            return tuple(DailyValue(row.ts_ms, row.total_usd) for row in rows)

        return self._read(_SHIFT, read, now_ms)

    # ------------------------------------------------------------ 内部
    def _table_exists(self, points: P4Store) -> bool:
        if not self._has_table:
            name = p4_table(MetricPointRow).name
            self._has_table = points._db.read(
                "p4_table_exists", lambda conn: inspect(conn).has_table(name)
            )
        return self._has_table

    def _read(
        self, rule_id: str, read: Callable[[RuleCfg], tuple[DailyValue, ...]], now_ms: int
    ) -> tuple[DailyValue, ...]:
        """规则没登记、关掉、或读不出来都是空；读不出来下一轮再试，不影响其他宏观规则。"""
        rule = None if self._cfg is None else self._cfg.rules.get(rule_id)
        if rule is None or not rule.enabled:
            return ()
        try:
            found = read(rule)
        except StorageError as exc:
            if self._changed(rule_id, "failed"):
                _log.warning("macro_daily_read_failed", rule=rule_id, now_ms=now_ms, error=str(exc))
            return ()
        if self._changed(rule_id, "ready" if found else "empty") and found:
            _log.info("macro_daily_ready", rule=rule_id, now_ms=now_ms, days=len(found),
                      latest_day_ms=found[-1].day_ms)  # fmt: skip
        return found

    def _changed(self, rule_id: str, state: _State) -> bool:
        changed = self._states.get(rule_id) != state
        self._states[rule_id] = state
        return changed
