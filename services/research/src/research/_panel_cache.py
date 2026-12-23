"""面板重算用的两件内存工具：按块预读的读取器、边算边长的标准化基线。

逐格直接查库太慢：一格有几十次区间读取，长的一次几千根条。两者都只影响快慢，不影响结果——
读取器的返回与底层逐项相同，基线只含更早的格。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from common.logging import get_logger
from quant.factors.panel import BaselineSource, PanelRow
from quant.factors.spec import BaselineSample, Origin
from quant.series import DAY_MS, Bar, Point, SeriesReader, Tf

__all__ = ["READ_AHEAD_MS", "BufferedReader", "RollingBaseline"]

_log = get_logger(__name__)
READ_AHEAD_MS: Final = 90 * DAY_MS
"""一次多读多远。只决定内存与查库次数的取舍，不影响任何数值。"""


@dataclass(frozen=True, slots=True)
class _Block[T]:
    """一条序列上可得时刻 ∈ (start_ms, end_ms] 的全部内容。"""

    start_ms: int
    end_ms: int
    items: tuple[T, ...]
    avail_ms: tuple[int, ...]

    def covers(self, start_ms: int, end_ms: int) -> bool:
        return self.start_ms <= start_ms and end_ms <= self.end_ms

    def cut(self, start_ms: int, end_ms: int) -> tuple[T, ...]:
        first = bisect_right(self.avail_ms, start_ms)
        return self.items[first : bisect_right(self.avail_ms, end_ms)]


class BufferedReader:
    """按块预读的 `SeriesReader`，给「时刻基本单调往后走」的批量计算用。

    每条序列只留一块：缺了就从所需的最早处重读，并往后多读一段。块里有晚于请求右端的数据，
    但返回前一定按请求的窗口切掉，外面照样要套 `AsOf(strict=True)`。
    """

    def __init__(self, inner: SeriesReader, *, ahead_ms: int = READ_AHEAD_MS) -> None:
        self._inner = inner
        self._ahead_ms = ahead_ms
        self._blocks: dict[Hashable, _Block[Any]] = {}
        self._spans: dict[Hashable, int] = {}
        self.loads = 0
        """读底层的次数，供日志与测试查看。"""

    @property
    def symbol(self) -> str:
        """标的，同底层读取器。"""
        return self._inner.symbol

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        """同 `SeriesReader.bars`。"""
        return self._read(
            ("bars", venue, market, tf),
            start_ms,
            end_ms,
            lambda lo, hi: self._inner.bars(venue, market, tf, lo, hi),
            lambda bar: bar.close_ms,
        )

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        """同 `SeriesReader.points`。"""
        return self._read(
            ("points", metric),
            start_ms,
            end_ms,
            lambda lo, hi: self._inner.points(metric, lo, hi),
            lambda point: point.avail_ms,
        )

    def _read[T](
        self,
        key: Hashable,
        start_ms: int,
        end_ms: int,
        fetch: Callable[[int, int], tuple[T, ...]],
        avail: Callable[[T], int],
    ) -> tuple[T, ...]:
        if start_ms >= end_ms:
            return ()
        span = max(self._spans.get(key, 0), end_ms - start_ms)
        self._spans[key] = span
        block: _Block[T] | None = self._blocks.get(key)
        if block is None or not block.covers(start_ms, end_ms):
            low, high = end_ms - span, end_ms + self._ahead_ms
            items = fetch(low, high)
            block = _Block(low, high, items, tuple(avail(item) for item in items))
            self._blocks[key] = block
            self.loads += 1
            _log.debug("panel_block_loaded", series=key, start_ms=low, end_ms=high,
                       rows=len(items))  # fmt: skip
        return block.cut(start_ms, end_ms)


@dataclass(frozen=True, slots=True)
class _Track:
    """一个因子已算出的非空原始值，按时刻升序，只追加。"""

    times: list[int]
    samples: list[BaselineSample]


class RollingBaseline:
    """已产出的格 + 更早的历史，满足 `quant.factors.panel.BaselineSource`。

    `history` 只负责 `from_ms` 之前的部分，之后一律用自己记下的，两边不会重复计数。
    """

    def __init__(self, history: BaselineSource, from_ms: int, *, origin: Origin = "seed") -> None:
        self._history = history
        self._from_ms = from_ms
        self._origin = origin
        self._tracks: defaultdict[tuple[str, int], _Track] = defaultdict(lambda: _Track([], []))
        self._last_ms = -1

    def add(self, row: PanelRow) -> None:
        """记下一格；必须按时刻升序。

        Raises:
            ValueError: 时刻没有往后走，或早于 `from_ms`。
        """
        if row.ts_ms <= self._last_ms or row.ts_ms < self._from_ms:
            raise ValueError(f"面板必须按时刻升序消费: {row.ts_ms} 在 {self._last_ms} 之后")
        self._last_ms = row.ts_ms
        for value in row.values:
            if value.raw is not None:
                track = self._tracks[value.factor_id, value.version]
                track.times.append(row.ts_ms)
                track.samples.append(BaselineSample(row.ts_ms, value.raw, self._origin))

    def samples(
        self, factor_id: str, version: int, start_ms: int, end_ms: int
    ) -> Sequence[BaselineSample]:
        """见协议：开区间 `(start_ms, end_ms)`。"""
        track = self._tracks[factor_id, version]
        own = track.samples[bisect_right(track.times, start_ms) : bisect_left(track.times, end_ms)]
        if start_ms >= self._from_ms - 1:
            return own
        before = self._history.samples(factor_id, version, start_ms, min(end_ms, self._from_ms))
        return [*before, *own]
