"""后台回补有没有改动 P2 状态已经走过的历史。

计算器只处理游标之后的 K 线：游标之前的历史变了，只能从零重建。这里只负责看出来，不负责重建。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from common.logging import get_logger
from market.ports import Store
from market.runtime.p2.pipeline import P2Pipeline
from market.runtime.p2.states import Meta
from market.runtime.tuning import MINUTE_MS, Tuning
from market.storage import StorageError

__all__ = ["HistoryWatch"]

_log = get_logger(__name__)


@dataclass(slots=True)
class HistoryWatch:
    """跨轮看着主序列的 1m 条。只在事件循环线程里用。"""

    pipeline: P2Pipeline
    store: Store
    tuning: Tuning
    monotonic: Callable[[], float]
    _grown: tuple[tuple[int, int], float] | None = None
    _audit_due_s: float = 0.0
    _extra_behind: int = 0

    def reset(self) -> None:
        """换上了新状态：以它的来历为准，重新看起。"""
        self._grown, self._extra_behind, self._audit_due_s = None, 0, 0.0

    def _count(self, start_ms: int, end_ms: int) -> int:
        primary, symbol = self.pipeline.runner.rules.primary, self.pipeline.runner.symbol
        return self.store.count_bars_1m(primary.venue, primary.market, symbol, start_ms, end_ms)

    def _filled_behind(self, meta: Meta, last_ms: int) -> int:
        """游标之前比状态算出来时多了多少根主序列 1m 条（0 = 没有；评审 L-06）。

        每 `p2_history_audit_s` 秒点一次数：没变多就把基准推进到库里最新一根（之后那一段也纳入
        看管）；变多了保持基准不动，直到重建换上新的来历。读库失败只记日志，按没变多处理。
        """
        now_s = self.monotonic()
        if now_s < self._audit_due_s:
            return self._extra_behind
        self._audit_due_s = now_s + self.tuning.p2_history_audit_s
        try:
            if meta.audit_to_ms is None or meta.audit_bars is None:
                # 老的来历记录没有点数：以现在的库为准补记，之后才查得出变化
                bars = self._count(meta.history_from_ms, last_ms + MINUTE_MS)
                self.pipeline.note_audit(last_ms, bars)
                _log.info("p2_history_audit_started", audit_to_ms=last_ms, bars=bars)
                return 0
            counted = self._count(meta.history_from_ms, meta.audit_to_ms + MINUTE_MS)
            extra = counted - meta.audit_bars
            if extra <= 0 and last_ms > meta.audit_to_ms:
                tail = self._count(meta.audit_to_ms + MINUTE_MS, last_ms + MINUTE_MS)
                self.pipeline.note_audit(last_ms, counted + tail)
        except StorageError:
            _log.exception("p2_history_audit_failed")
            return self._extra_behind
        if extra > 0 and extra != self._extra_behind:
            _log.warning(
                "p2_history_filled_behind_cursor",
                extra_bars=extra,
                counted=counted,
                expected=meta.audit_bars,
                audit_to_ms=meta.audit_to_ms,
                history_from_ms=meta.history_from_ms,
            )
        self._extra_behind = max(extra, 0)
        return self._extra_behind

    def grew(self) -> bool:
        """后台回补是否改动了状态已经走过的历史，并且已经停下来一阵（停稳了才值得从零重建）。

        两种改动：往前填了更早的历史（最早一根 1m 条前移超过 `p2_history_grow_min`），或在游标
        之前填进了当时缺的 K 线（那一段的条数变多）。
        """
        meta, primary = self.pipeline.meta, self.pipeline.runner.rules.primary
        if meta is None:
            return False
        try:
            bounds = self.store.bar_1m_bounds(
                primary.venue, primary.market, self.pipeline.runner.symbol
            )
        except StorageError:
            _log.exception("p2_history_bounds_failed")
            return False
        if bounds is None:
            self._grown = None
            return False
        grow_ms = self.tuning.p2_history_grow_min * MINUTE_MS
        earlier = bounds[0] < meta.history_from_ms - grow_ms
        extra = self._filled_behind(meta, bounds[1])
        if not earlier and extra == 0:
            self._grown = None
            return False
        seen, now_s = (bounds[0], extra), self.monotonic()
        if self._grown is None or self._grown[0] != seen:
            self._grown = (seen, now_s)
            _log.info(
                "p2_history_growing",
                first_ms=bounds[0],
                built_from_ms=meta.history_from_ms,
                extra_behind_cursor=extra,
            )
            return False
        return now_s - self._grown[1] >= self.tuning.p2_history_settle_s
