"""正式格上的标签、行情状态（日线在 MA55 之上 / 之下）与样本够不够覆盖牛熊的说明。"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from common.logging import get_logger
from quant.labels import Label, forward_label
from quant.series import DAY_MS, HOUR_MS, OFFICIAL_STEP_MS, Bar, bucket_open
from research.study._rules import StudyRules
from research.study._sealed import SealedData

__all__ = ["GridSample", "above_moving_average", "grid_labels", "load_grid", "market_note",
           "warmup_ms"]  # fmt: skip

_log = get_logger(__name__)
_WARMUP_DAYS: Final = 2
"""日线多读两天：首格前一天的收盘与桶对齐各占一天。"""


def grid_labels(
    bars_15m: Sequence[Bar], grid: Iterable[int], window_h: int, min_coverage: float
) -> dict[int, Label]:
    """逐格算标签；算不出来的格（缺末根、覆盖不足）不在结果里，个数记日志。"""
    found: dict[int, Label] = {}
    missing: dict[str, int] = {}
    for t_ms in grid:
        label = forward_label(bars_15m, t_ms, window_h, min_coverage=min_coverage)
        if isinstance(label, Label):
            found[t_ms] = label
        else:
            missing[label] = missing.get(label, 0) + 1
    _log.info("grid_labels_built", window_h=window_h, labels=len(found), missing=missing)
    return found


def _is_unbroken(days: Sequence[Bar]) -> bool:
    return all(earlier.close_ms == later.open_ms for earlier, later in pairwise(days))


def above_moving_average(days: Sequence[Bar], grid: Iterable[int], period: int) -> dict[int, bool]:
    """每格「当时已收盘的最近一根日线，收盘价是否在其 `period` 日均线之上」。

    只用收盘时刻 ≤ 该格的日线。最近一根不是刚收完的那天、或均线窗口里缺天的格算未知，不在结果里。

    Args:
        days: 日线，升序；从首格之前至少 `period` 天开始。
    """
    closes_ms = [bar.close_ms for bar in days]
    state: dict[int, bool] = {}
    for t_ms in grid:
        stop = bisect_right(closes_ms, t_ms)
        window = days[max(0, stop - period) : stop]
        fresh = bool(window) and window[-1].close_ms == bucket_open(t_ms, "1d")
        if len(window) == period and fresh and _is_unbroken(window):
            state[t_ms] = window[-1].close > math.fsum(bar.close for bar in window) / period
    return state


def warmup_ms(period: int) -> int:
    """算均线要在首格之前多读多久。"""
    return (period + _WARMUP_DAYS) * DAY_MS


@dataclass(frozen=True, slots=True)
class GridSample:
    """一段正式格上的标签与行情状态。

    Attributes:
        bars: 算标签用的 15m 条，升序，盖住最长窗口。
        labels: 窗口 → 格 → 标签。
        above: 格 → 日线是否在均线之上；未知的格不在里面。
    """

    bars: Sequence[Bar]
    labels: Mapping[int, Mapping[int, Label]]
    above: Mapping[int, bool]


def load_grid(
    data: SealedData, rules: StudyRules, windows_h: Iterable[int], from_ms: int, to_ms: int
) -> GridSample:
    """读 K 线并算出 `[from_ms, to_ms]` 每个正式格的标签与行情状态。

    Raises:
        StudyError: 没开封而标签要用到留出集内的行情。
    """
    windows, market = tuple(windows_h), rules.label
    grid = range(from_ms, to_ms + 1, OFFICIAL_STEP_MS)
    until = to_ms + max(windows) * HOUR_MS
    bars = data.bars(market.venue, market.market, "15m", from_ms, until)
    warm_from = from_ms - warmup_ms(rules.regime_ma_days)
    days = data.bars(market.venue, market.market, "1d", warm_from, to_ms)
    labels = {h: grid_labels(bars, grid, h, market.min_coverage) for h in windows}
    return GridSample(bars, labels, above_moving_average(days, grid, rules.regime_ma_days))


def market_note(
    from_ms: int, to_ms: int, above: Mapping[int, bool], rules: StudyRules
) -> str | None:
    """样本不足以代表完整牛熊时的一句说明；够长、两种行情都不缺时为 None。"""
    days = round((to_ms - from_ms) / DAY_MS)
    parts: list[str] = []
    if days < rules.full_cycle_days:
        parts.append(f"样本只有 {days} 天，不足以覆盖完整牛熊（按 {rules.full_cycle_days} 天计）")
    if not above:
        parts.append("行情状态无法判断（日线不足以算均线）")
    else:
        up = 100 * sum(above.values()) / len(above)
        side, share = ("之上", up) if up >= 50 else ("之下", 100 - up)
        if share > rules.one_sided_share_pct:
            parts.append(f"{share:.0f}% 的时间日线在 MA{rules.regime_ma_days} {side}，行情偏单边")
    return "；".join(parts) + "。结论不一定适用于其他行情。" if parts else None
