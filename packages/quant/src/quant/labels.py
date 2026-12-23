"""前向收益标签（P4 规格 4.3）。

**含未来信息**：只许研究、事后表现回填与它们的测试使用，`quant.factors` 不许 import 本模块。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Final, Literal

from common.logging import get_logger
from quant.series import HOUR_MS, TF_MS, Bar

__all__ = ["DirectedReturn", "Label", "LabelMiss", "directed", "forward_label"]

_log = get_logger(__name__)

LabelMiss = Literal["no_entry", "low_coverage", "missing_last"]
"""出不了标签的原因：入场后一根条都没有 / 可用条数不足 / 缺窗口最后一根。"""

_BAR_MS: Final = TF_MS["15m"]


@dataclass(frozen=True, slots=True)
class Label:
    """一个决策时刻、一个窗口的前向结果（做多视角，百分数）。

    Attributes:
        t_ms: 决策时刻。
        window_h: 窗口小时数。
        entry_px: 入场价，美元。
        ret_pct: 末根收盘 ÷ 入场价 − 1，%。
        mfe_pct: 窗口最高 ÷ 入场价 − 1，%。
        mae_pct: 窗口最低 ÷ 入场价 − 1，%（通常 ≤ 0）。
        used / expected: 用到的 15m 条数 / 应有条数。
    """

    t_ms: int
    window_h: int
    entry_px: float
    ret_pct: float
    mfe_pct: float
    mae_pct: float
    used: int
    expected: int


@dataclass(frozen=True, slots=True)
class DirectedReturn:
    """顺着事件方向看的收益，%：`ret_pct > 0` 才算赢；`mfe_pct` 最大有利、`mae_pct` 最大不利。"""

    ret_pct: float
    mfe_pct: float
    mae_pct: float


def _bounds(t_ms: int, window_h: int) -> tuple[int, int]:
    """窗口内 15m 条的边界：第一根的开盘（t 向上取整）与最后一根的收盘（t + 窗口向下取整）。"""
    first_open = -(-t_ms // _BAR_MS) * _BAR_MS
    last_close = (t_ms + window_h * HOUR_MS) // _BAR_MS * _BAR_MS
    return first_open, last_close


def _usable(bars: Sequence[Bar], first_open: int, last_close: int) -> Sequence[Bar]:
    """完整落在边界内的条。用二分截取，调用方可以放心传整段历史。"""
    start = bisect_left(bars, first_open, key=lambda bar: bar.open_ms)
    stop = bisect_right(bars, last_close, key=lambda bar: bar.close_ms)
    picked = bars[start:stop]
    if any(later.open_ms < earlier.close_ms for earlier, later in pairwise(picked)):
        raise ValueError("K 线必须升序且互不重叠")
    if any(bar.close_ms - bar.open_ms != _BAR_MS for bar in picked):
        raise ValueError("只接受 15m K 线")
    return picked


def _miss(
    bars: Sequence[Bar], last_close: int, expected: int, min_coverage: float
) -> LabelMiss | None:
    """这些条够不够出标签；够返回 None。"""
    if not bars:
        return "no_entry"
    if len(bars) / expected < min_coverage:
        return "low_coverage"
    return None if bars[-1].close_ms == last_close else "missing_last"


def forward_label(
    bars_15m: Sequence[Bar],
    t_ms: int,
    window_h: int,
    *,
    min_coverage: float,
    entry_px: float | None = None,
) -> Label | LabelMiss:
    """t 之后 `window_h` 小时的收益与最大有利 / 不利幅度。

    - 可用条：开盘 ≥ t 且收盘 ≤ t + 窗口（含 t 的那根 15m 条不用——它开在 t 之前）；
    - `expected` = 这个窗口能放下的 15m 条数（t 不在 15m 边界上时比 `window_h × 4` 少一根）；
    - `used ÷ expected < min_coverage` → `low_coverage`；缺窗口里应有的最后一根 → `missing_last`。

    Args:
        bars_15m: 覆盖窗口的 15m 条，升序；多给无妨，本函数自己截取。
        t_ms: 决策 / 触发时刻。
        window_h: 窗口小时数，> 0。
        min_coverage: 覆盖度下限，0–1（来自规则文件）。
        entry_px: 指定入场价（事件触发价）；None 时用第一根可用条的开盘价。

    Returns:
        标签；窗口里一根可用条都没有 → `no_entry`，其余原因见上。

    Raises:
        ValueError: 窗口或入场价不为正、`min_coverage` 不在 [0, 1]、窗口内的条不是升序的 15m 条。
    """
    if window_h <= 0:
        raise ValueError(f"window_h 必须为正: {window_h}")
    if not 0 <= min_coverage <= 1:
        raise ValueError(f"min_coverage 是 0–1 的小数: {min_coverage}")
    first_open, last_close = _bounds(t_ms, window_h)
    bars = _usable(bars_15m, first_open, last_close)
    expected = (last_close - first_open) // _BAR_MS
    miss = _miss(bars, last_close, expected, min_coverage)
    if miss is not None:
        _log.debug("label_missing", t_ms=t_ms, window_h=window_h, reason=miss, used=len(bars),
                   expected=expected)  # fmt: skip
        return miss
    entry = bars[0].open if entry_px is None else entry_px
    if not entry > 0:
        raise ValueError(f"入场价必须为正: {entry}")
    ret, mfe, mae = (
        (price / entry - 1) * 100
        for price in (bars[-1].close, max(b.high for b in bars), min(b.low for b in bars))
    )
    return Label(t_ms, window_h, entry, ret, mfe, mae, used=len(bars), expected=expected)


def directed(label: Label, direction: Literal[1, -1]) -> DirectedReturn:
    """换成事件方向的口径：`direction = -1` 时 `ret = −ret`、`mfe = −mae`、`mae = −mfe`。

    Raises:
        ValueError: `direction` 不是 1 或 -1（无方向事件没有顺向口径，不许当成某一边算）。
    """
    if direction == 1:
        return DirectedReturn(label.ret_pct, label.mfe_pct, label.mae_pct)
    if direction == -1:
        # 用 0.0 减而不是取负号，免得持平时得到 −0.0。
        return DirectedReturn(0.0 - label.ret_pct, 0.0 - label.mae_pct, 0.0 - label.mfe_pct)
    raise ValueError(f"方向必须是 1 或 -1: {direction}")
