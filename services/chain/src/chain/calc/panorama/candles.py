"""主场所 K 线：1 分钟条按视图的列聚合；已走完的列与正在走的那一列分开给。"""

from __future__ import annotations

import math
from itertools import groupby
from typing import Final

from chain.calc.panorama.grid import MINUTE_MS, Grid
from chain.calc.panorama.series import Series
from chain.domain import MktBar1m
from common.logging import get_logger
from contract.panorama import Candle

__all__ = ["build_candles", "build_live_candle"]

_log = get_logger(__name__)

# 成交量求和后去掉浮点残差；交易所的数量精度远粗于它，不损失信息。
_VOL_DECIMALS: Final = 8


def _fold(open_ms: int, bars: list[MktBar1m]) -> Candle:
    return (
        open_ms,
        bars[0].open,
        max(b.high for b in bars),
        min(b.low for b in bars),
        bars[-1].close,
        round(math.fsum(b.vol_base for b in bars), _VOL_DECIMALS),
    )


def build_candles(series: Series, grid: Grid) -> tuple[Candle, ...]:
    """每列一根：开取第一根、收取最后一根、高低取极值、量求和。没有条的列直接缺失。"""
    out: list[Candle] = []
    partial = 0
    for col, group in groupby(series.settled(grid), key=lambda b: grid.col(b.open_ms)):
        bars = list(group)
        partial += len(bars) * MINUTE_MS < grid.col_ms
        out.append(_fold(grid.start_ms + col * grid.col_ms, bars))
    if partial or len(out) < grid.cols:
        _log.debug("panorama_candles_incomplete", view=grid.id, series=series.key,
                   missing=grid.cols - len(out), partial=partial)  # fmt: skip
    return tuple(out)


def build_live_candle(series: Series, grid: Grid, now_ms: int, max_lag_ms: int) -> Candle | None:
    """右边界那一列（还没收盘）的 K 线，由其中已收盘的分钟条合成；`open_ms` 恒为网格右边界。

    以下情况为 None：列宽就是 1 分钟（没有更细的条可合）；这一列还没有分钟条收盘；序列的最后一根
    落后 `now_ms` 超过 `max_lag_ms`——行情断了，旧数据不能当成「当前」。
    """
    if grid.col_ms <= MINUTE_MS:
        return None
    bars = series.between(grid.end_ms, grid.end_ms + grid.col_ms)
    if not bars:
        return None
    if now_ms - series.closed_ms > max_lag_ms:
        _log.info("panorama_live_candle_stale", view=grid.id, series=series.key,
                  closed_ms=series.closed_ms, now_ms=now_ms, max_lag_ms=max_lag_ms)  # fmt: skip
        return None
    return _fold(grid.end_ms, list(bars))
