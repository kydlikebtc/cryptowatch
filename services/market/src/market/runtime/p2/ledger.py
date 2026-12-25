"""线上那份状态与库里那份（账本）什么时候分开、什么时候补算。

线上每轮照常推进、照常出块。账本只记数据没有断过的推进：主机休眠或断网之后，线上那份会拿着旧
K 线一步跨到现在，中间的整点值与事件就此缺掉。所以一发现断档就把账本定在断档之前（线上照跑，只是
不落库），等 K 线与持仓量补齐，再从账本逐步补算过来、换掉线上那份。

这里只判断，不重建；重建由 `service.py` 安排。只在事件循环线程里用。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from common.logging import get_logger
from market.ports import Store
from market.runtime.p2.pipeline import P2Pipeline
from market.runtime.tuning import MINUTE_MS, Tuning
from market.storage import StorageError

__all__ = ["LedgerWatch", "pause_limit_ms"]

_log = get_logger(__name__)

_S_MS = 1000
_PAUSE_CYCLES = 3
"""线上隔了超过这么多个主周期没有推进才算断档：偶尔有一轮跑得慢、晚了一拍，不算。"""
_MISSED_CYCLES = 2
"""主序列有一轮没取到时，最新一根 K 线会旧到两个主周期。"""


def pause_limit_ms(tuning: Tuning, cycle_s: float) -> int:
    """线上相邻两轮隔了超过多久才算中间断过（主机休眠、停机）。"""
    return max(tuning.p2_pause_min * MINUTE_MS, round(_PAUSE_CYCLES * cycle_s * _S_MS))


@dataclass(slots=True)
class LedgerWatch:
    """见模块说明。

    Attributes:
        cycle_s: 主周期，秒；配得长时相邻两轮本来就隔得久，不能当成断档。
        _asked_ms: 这次断档要求回补的时刻；还没要求过为 None。
        _whole_ms: 数据齐到哪一刻：要求回补的时刻，加上之后一轮接一轮没有断过的那一段。
    """

    pipeline: P2Pipeline
    store: Store
    tuning: Tuning
    cycle_s: float
    _current: bool = False
    _asked_ms: int | None = None
    _whole_ms: int = 0

    @property
    def _limit_ms(self) -> int:
        return pause_limit_ms(self.tuning, self.cycle_s)

    @property
    def _fresh_ms(self) -> int:
        """最新一根 K 线旧到多久算没到眼前；主周期长时，一轮没取到就会旧这么多，不算。"""
        cycles_ms = round(_MISSED_CYCLES * self.cycle_s * _S_MS) + MINUTE_MS
        return max(self.tuning.p2_price_fresh_min * MINUTE_MS, cycles_ms)

    def _bounds(self, now_ms: int) -> tuple[int, int] | None:
        """主序列 1m K 线的首尾开盘时刻；没有或读不到为 None。"""
        runner = self.pipeline.runner
        primary = runner.rules.primary
        try:
            return self.store.bar_1m_bounds(primary.venue, primary.market, runner.symbol)
        except StorageError:
            _log.exception("p2_ledger_bounds_failed", now_ms=now_ms)
            return None

    def _bars_current(self, now_ms: int, bounds: tuple[int, int] | None) -> bool:
        """主序列的 1m K 线是否已经到眼前；读库失败按没有算。"""
        return bounds is not None and now_ms - bounds[1] <= self._fresh_ms

    def first_target(self, now_ms: int, stepped_ms: int) -> int:
        """启动后第一次准备到哪一刻：K 线还没到眼前（网络没通）时，停在库里那份走到的地方。

        没有 K 线也一路走到现在的话，停机期间的整点就跳过去了，网通之后不会再回头；停在原地，
        换上后就按断档处理：等 K 线、回补、再逐步补算。库里没有状态、或状态比现存全部 K 线还旧
        （停用很久，老 K 线已清掉）时没有可停的地方，走到现在。

        Args:
            now_ms: 本轮时刻。
            stepped_ms: 库里那份走到的时刻；没有为 0。
        """
        bounds = self._bounds(now_ms)
        if self._bars_current(now_ms, bounds) or (bounds is not None and bounds[0] >= stepped_ms):
            return now_ms
        return stepped_ms or now_ms

    def observe(self, now_ms: int) -> None:
        """每轮先调用一次：发现断档就定住账本；定住之后记着数据齐到了哪一刻。"""
        walked_ms = self.pipeline.walked_ms
        if walked_ms is None:
            return
        self._current = self._bars_current(now_ms, self._bounds(now_ms))
        if self.pipeline.frozen:
            if self._current and now_ms - self._whole_ms <= self._limit_ms:
                self._whole_ms = now_ms
            return
        if self._current and now_ms - walked_ms <= self._limit_ms:
            return
        self.pipeline.freeze()
        self._asked_ms, self._whole_ms = None, 0
        _log.warning(
            "p2_ledger_frozen", now_ms=now_ms, walked_ms=walked_ms,
            gap_s=(now_ms - walked_ms) // _S_MS, bars_current=self._current,
        )  # fmt: skip

    def target(
        self, now_ms: int, *, hold: Callable[[], bool], refill: Callable[[], None]
    ) -> int | None:
        """账本定住期间，这一轮该补算到哪一刻；还不到时候为 None。

        K 线到了眼前（说明网络通了）才要求回补：刚醒来就要求，多半整遍失败，而失败的一遍也算跑完，
        缺口还没填上就会开始补算。然后等它跑完，最多 `p2_refill_wait_min` 分钟——有一家交易所连不上
        时，一遍回补要拖很久。
        """
        if self._asked_ms is None:
            if not self._current:
                return None
            self._asked_ms = self._whole_ms = now_ms
            refill()
        waited_ms, unfinished = now_ms - self._asked_ms, hold()
        if unfinished and waited_ms < self.tuning.p2_refill_wait_min * MINUTE_MS:
            return None
        self._asked_ms = None
        _log.info(
            "p2_ledger_due", now_ms=now_ms, to_ms=self._whole_ms, waited_s=waited_ms // _S_MS,
            refill_unfinished=unfinished,
        )  # fmt: skip
        return self._whole_ms
