"""`AsOf`：把任意读取器钳到某一时刻，越界即报错（P4 规格 2.2 / 4.6）。

因子、条件、评分的取数一律经过它。测试与回测用 `strict=True`：请求了 `asof_ms` 之后的数据就抛
`LookaheadError`，未来函数在单测里立刻暴露；`strict=False` 把窗口右端钳到 `asof_ms`。
"""

from __future__ import annotations

from common.logging import get_logger
from quant.series import Bar, Point, SeriesReader, Tf

__all__ = ["AsOf", "LookaheadError"]

_log = get_logger(__name__)


class LookaheadError(Exception):
    """试图读取（或读取器返回了）截止时刻之后才可得的数据。"""


class AsOf:
    """截止到 `asof_ms` 的读取器视图；自己也满足 `SeriesReader`，可以再套一层更早的 `AsOf`。

    无论哪种模式都会核对底层读取器的返回：最后一项的可得时刻晚于窗口右端说明读取器实现有错，
    直接抛 `LookaheadError`，不让未来数据悄悄流进因子。
    """

    __slots__ = ("_asof_ms", "_reader", "_strict", "symbol")

    symbol: str
    """标的，同底层读取器。"""

    def __init__(self, reader: SeriesReader, asof_ms: int, *, strict: bool) -> None:
        """包一层截止时刻。

        Args:
            reader: 底层读取器。
            asof_ms: 截止时刻（含）：只能看到可得时刻 ≤ 它的数据。
            strict: True 时越界抛 `LookaheadError`；False 时把窗口右端钳到 `asof_ms`。
        """
        if asof_ms < 0:
            raise ValueError(f"asof_ms 不能为负: {asof_ms}")
        self._reader = reader
        self._asof_ms = asof_ms
        self._strict = strict
        self.symbol = reader.symbol

    @property
    def asof_ms(self) -> int:
        """截止时刻，UTC 毫秒。"""
        return self._asof_ms

    @property
    def strict(self) -> bool:
        """是否越界即抛错。"""
        return self._strict

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        """同 `SeriesReader.bars`；`end_ms > asof_ms` 时按模式抛错或钳制。"""
        what = f"bars:{venue}:{market}:{tf}"
        end = self._clamp(end_ms, what)
        if start_ms >= end:
            return ()
        out = self._reader.bars(venue, market, tf, start_ms, end)
        if out:
            self._verify(out[-1].close_ms, end, what)
        return out

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        """同 `SeriesReader.points`；`end_ms > asof_ms` 时按模式抛错或钳制。"""
        what = f"points:{metric}"
        end = self._clamp(end_ms, what)
        if start_ms >= end:
            return ()
        out = self._reader.points(metric, start_ms, end)
        if out:
            self._verify(out[-1].avail_ms, end, what)
        return out

    def _clamp(self, end_ms: int, what: str) -> int:
        if end_ms <= self._asof_ms:
            return end_ms
        if self._strict:
            _log.error("lookahead_blocked", series=what, end_ms=end_ms, asof_ms=self._asof_ms)
            raise LookaheadError(f"{what} 请求到 {end_ms}，晚于截止时刻 {self._asof_ms}")
        return self._asof_ms

    def _verify(self, last_avail_ms: int, end_ms: int, what: str) -> None:
        if last_avail_ms > end_ms:
            _log.error("reader_leaked_future", series=what, last_avail_ms=last_avail_ms,
                       end_ms=end_ms)  # fmt: skip
            raise LookaheadError(
                f"{what} 的读取器返回了 {last_avail_ms} 才可得的数据，晚于窗口右端 {end_ms}"
            )
