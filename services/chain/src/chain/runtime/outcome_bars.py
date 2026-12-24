"""事后表现用的行情：币安永续的 15 分钟条与触发后的第一口价，以及「行情库现在能不能用」。

15 分钟条由只读行情库的 1 分钟条合成（与行情侧同一口径：自身缺分钟太多的一根当作没有，否则停机
时段会被悄悄算进覆盖率）。每轮新建一个 `OutcomeBars`，同一天只读一次库。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from chain.domain import MktBar1m
from chain.errors import MarketDbError
from chain.ports import MarketReader
from chain.runtime.market_view import PRICE_VENUE, read_bars
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, floor_to
from common.logging import get_logger
from quant.series import TF_MS, Bar

__all__ = ["MarketState", "MarketWatch", "OutcomeBars"]

_log = get_logger(__name__)
_MARKET: Final = "perp"
_BAR_MS: Final = TF_MS["15m"]
_MIN_LAG_MS: Final = 5 * MINUTE_MS
"""1 分钟条正常也要收盘后一两分钟才入库；落后不到这么多不算落后。"""
_ERROR_CHARS: Final = 200


def _total(values: Sequence[float | None]) -> float | None:
    """合计；缺一项就整体为 None，不拿部分之和冒充。"""
    present = [value for value in values if value is not None]
    return sum(present) if len(present) == len(values) else None


def _fold(open_ms: int, bars: Sequence[MktBar1m]) -> Bar:
    """同一个 15 分钟桶里的 1 分钟条（升序、至少一根）→ 一根 15 分钟条。"""
    return Bar(
        open_ms=open_ms, close_ms=open_ms + _BAR_MS, open=bars[0].open,
        high=max(bar.high for bar in bars), low=min(bar.low for bar in bars), close=bars[-1].close,
        vol_base=sum(bar.vol_base for bar in bars),
        buy_base=_total([bar.buy_base for bar in bars]),
        sell_base=_total([bar.sell_base for bar in bars]),
        coverage=len(bars) * MINUTE_MS / _BAR_MS,
    )  # fmt: skip


class OutcomeBars:
    """一轮之内的行情读取，带按日缓存；看不到 `end_ms` 之后的数据。"""

    def __init__(
        self, market: MarketReader, symbol: str, end_ms: int, *, min_coverage: float
    ) -> None:
        """
        Args:
            end_ms: 行情已经到齐的整分钟（最新一根 1 分钟条的收盘，且不晚于现在）。
            min_coverage: 一根 15 分钟条里至少要有多大比例的分钟，0–1。
        """
        self._market = market
        self._symbol = symbol
        self._end_ms = end_ms
        self._need = min_coverage
        self._days: dict[int, tuple[Bar, ...]] = {}
        self._opens: dict[int, float | None] = {}

    def day(self, index: int) -> tuple[Bar, ...]:
        """第 `index` 个 UTC 日里已收盘、够完整的 15 分钟条，升序。

        Raises:
            MarketDbError: 库现在读不到；这一天不会被记成空的。
        """
        if index not in self._days:
            start_ms = index * DAY_MS
            end_ms = min(start_ms + DAY_MS, floor_to(self._end_ms, _BAR_MS))
            self._days[index] = self._load(start_ms, end_ms) if end_ms > start_ms else ()
        return self._days[index]

    def _load(self, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        rows = read_bars(self._market, PRICE_VENUE, _MARKET, self._symbol, start_ms, end_ms)
        quarters = groupby(rows, key=lambda bar: floor_to(bar.open_ms, _BAR_MS))
        folded = (_fold(open_ms, tuple(bars)) for open_ms, bars in quarters)
        return tuple(bar for bar in folded if bar.coverage >= self._need)

    def window(self, t_ms: int, window_h: int) -> tuple[Bar, ...]:
        """整根落在 `[t_ms, t_ms + window_h 小时]` 里的 15 分钟条，升序；缺的直接缺失。

        Raises:
            ValueError: 窗口还没走完：拿半个窗口去算等于偷看结果。
            MarketDbError: 库现在读不到。
        """
        stop_ms = t_ms + window_h * HOUR_MS
        if stop_ms > self._end_ms:
            raise ValueError(f"窗口还没走完: t={t_ms} window_h={window_h} end_ms={self._end_ms}")
        days = range(t_ms // DAY_MS, (stop_ms - 1) // DAY_MS + 1)
        return tuple(
            bar for index in days for bar in self.day(index)
            if bar.open_ms >= t_ms and bar.close_ms <= stop_ms
        )  # fmt: skip

    def first_open(self, ts_ms: int) -> float | None:
        """`ts_ms` 起第一根 1 分钟条的开盘价；一根 15 分钟条的长度内没有就是 None。

        断流更久才恢复的价格已经不是触发时的价格了。

        Raises:
            MarketDbError: 库现在读不到。
        """
        if ts_ms not in self._opens:
            end_ms = min(ts_ms + _BAR_MS, self._end_ms)
            rows = read_bars(self._market, PRICE_VENUE, _MARKET, self._symbol, ts_ms, end_ms)
            self._opens[ts_ms] = rows[0].open if rows else None
        return self._opens[ts_ms]


@dataclass(frozen=True, slots=True)
class MarketState:
    """本轮开始时行情库的状态。

    Attributes:
        end_ms: 数据到哪一个整分钟为止；库读不到或没有这条序列为 None。
        fresh: 读得到，而且没有落后。
        settled: 已经连续正常了一段时间，这时还缺的数据才算真的缺。
    """

    end_ms: int | None
    fresh: bool = False
    settled: bool = False


class MarketWatch:
    """跨轮看着行情库：缺失、落后、恢复各记一次日志，并给出能不能下「放弃」的结论。

    行情服务停机几天后重启，最新一根先到、历史随后才补齐；刚恢复就放弃会白白丢掉那段样本。
    整台机器休眠几天也一样，而且两个进程都不知道自己停过：两次查看隔得太久就当作刚恢复。
    """

    def __init__(self, market: MarketReader, symbol: str, *, max_lag_ms: int, hold_ms: int) -> None:
        self._market = market
        self._symbol = symbol
        self._max_lag_ms = max(max_lag_ms, _MIN_LAG_MS)
        self._hold_ms = hold_ms
        self._fresh_since_ms: int | None = None
        self._looked_ms: int | None = None
        self._down = False

    def look(self, now_ms: int) -> MarketState:
        """查一次最新一根；从不抛异常。"""
        self._note_pause(now_ms)
        try:
            latest = self._market.latest_bar_ms(PRICE_VENUE, _MARKET, self._symbol)
        except MarketDbError as exc:
            self.failed(now_ms, str(exc))
            return MarketState(None)
        if latest is None:
            self.failed(now_ms, "行情库没有配置、打不开，或还没有币安永续的 1 分钟条")
            return MarketState(None)
        end_ms = floor_to(min(now_ms, latest + MINUTE_MS), MINUTE_MS)
        lag_ms = now_ms - end_ms
        if lag_ms > self._max_lag_ms:
            self.failed(now_ms, f"最新一根币安永续 1 分钟条落后 {lag_ms // MINUTE_MS} 分钟")
            return MarketState(end_ms)
        if self._fresh_since_ms is None:
            self._fresh_since_ms = now_ms
        settled = now_ms - self._fresh_since_ms >= self._hold_ms
        return MarketState(end_ms, fresh=True, settled=settled)

    def _note_pause(self, now_ms: int) -> None:
        """两次查看隔了不止一个观察期：中间没有人看着，不能算「连续正常」。"""
        before_ms, self._looked_ms = self._looked_ms, now_ms
        if before_ms is None or now_ms - before_ms <= self._hold_ms:
            return
        self._fresh_since_ms = None
        _log.info("outcomes_watch_paused", now_ms=now_ms, gap_ms=now_ms - before_ms,
                  hold_ms=self._hold_ms, decision="observe_again")  # fmt: skip

    def passed(self, now_ms: int) -> None:
        """这一轮要读的都读到了：之前不可用的话，到这时才算恢复。"""
        if self._down:
            _log.info("outcomes_market_recovered", now_ms=now_ms, hold_ms=self._hold_ms)
        self._down = False

    def failed(self, now_ms: int, reason: str) -> None:
        """这一轮的行情不可用（含读到一半失败）：观察期重新算起；状态没变就不再记日志。"""
        self._fresh_since_ms = None
        if not self._down:
            _log.warning("outcomes_market_unavailable", now_ms=now_ms, reason=reason[:_ERROR_CHARS])
        self._down = True
