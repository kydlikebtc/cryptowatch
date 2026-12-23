"""1 分钟条序列的准备：去掉未收盘与价格不合法的条，按「水位」截到写全的列。

**水位**：序列最后一根已收盘条的收盘时刻。行情库入库会滞后几秒到几分钟，视图最后一列的分钟条可能
还没写全；这样的列对该序列不算收盘，等下一轮再出，不拿半列冒充（口径同主终端的 K 线聚合）。
历史中间的缺口不同：那是真的缺数据，K 线照现存的条聚合，不补、不放大。

几条序列要相加时（主动净量）各看各的水位会出错：一条停更后，后面的列只剩另一条的净量，符号都可能反过来。
所以先用 `align_flows` 对齐到共同水位，停更太久的整条不参与。
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace

from chain.calc.panorama.grid import MINUTE_MS, Grid
from chain.calc.panorama.types import PanoramaInputs
from chain.domain import MktBar1m
from common.logging import get_logger

__all__ = ["Series", "align_flows", "load_series"]

_log = get_logger(__name__)


def _open_ms(bar: MktBar1m) -> int:
    return bar.open_ms


def _is_usable(bar: MktBar1m) -> bool:
    return 0 < bar.low <= bar.high and math.isfinite(bar.high)


@dataclass(frozen=True, slots=True)
class Series:
    """一条可用的 1 分钟序列。

    Attributes:
        key: 序列键，如 "binance.perp"。
        bars: 已收盘、高低价合法的条，按 `open_ms` 升序。
        closed_ms: 水位；没有任何条为 0。
    """

    key: str
    bars: tuple[MktBar1m, ...]
    closed_ms: int

    def between(self, start_ms: int, end_ms: int) -> tuple[MktBar1m, ...]:
        """开盘时刻在 `[start_ms, end_ms)` 内的条。"""
        left = bisect_left(self.bars, start_ms, key=_open_ms)
        return self.bars[left : bisect_left(self.bars, end_ms, lo=left, key=_open_ms)]

    def settled(self, grid: Grid) -> tuple[MktBar1m, ...]:
        """视图内、只含水位之前整列的条。"""
        until = min(self.closed_ms, grid.end_ms) - grid.start_ms
        return self.between(grid.start_ms, grid.start_ms + until // grid.col_ms * grid.col_ms)


def load_series(inputs: PanoramaInputs, key: str) -> Series:
    """从输入里取一条序列；缺键得到空序列。`now_ms` 之后才收盘的条一律忽略。"""
    closed = [b for b in inputs.bars.get(key, ()) if b.open_ms + MINUTE_MS <= inputs.now_ms]
    usable = tuple(b for b in closed if _is_usable(b))
    if not closed:
        _log.debug("panorama_series_missing", series=key, now_ms=inputs.now_ms)
        return Series(key, (), 0)
    if len(usable) < len(closed):
        _log.warning("panorama_bars_unusable", series=key, dropped=len(closed) - len(usable))
    return Series(key, usable, closed[-1].open_ms + MINUTE_MS)


def _flow_end_ms(series: Series) -> int:
    """最后一根带买卖量的条的收盘时刻；一根都没有为 0。"""
    for bar in reversed(series.bars):
        if bar.net_base is not None:
            return bar.open_ms + MINUTE_MS
    return 0


def align_flows(series: Sequence[Series], *, max_lag_ms: int) -> tuple[Series, ...]:
    """净量要相加的几条序列：对齐到共同水位，剔除没有买卖量的与停更的。

    水位按买卖量算（条照常进、买卖量断了也是停更）；比最新的那条落后超过 `max_lag_ms` 的整条剔除，
    其余的都截到它们之中最早的水位。
    """
    ends = {item.key: _flow_end_ms(item) for item in series}
    newest = max(ends.values(), default=0)
    kept = [s for s in series if ends[s.key] and newest - ends[s.key] <= max_lag_ms]
    dropped = {s.key: ends[s.key] for s in series if s.key not in {k.key for k in kept}}
    if dropped:
        _log.warning("panorama_flow_dropped", newest_ms=newest, dropped=dropped,
                     max_lag_ms=max_lag_ms)  # fmt: skip
    common = min((ends[item.key] for item in kept), default=0)
    return tuple(replace(item, closed_ms=min(item.closed_ms, common)) for item in kept)
