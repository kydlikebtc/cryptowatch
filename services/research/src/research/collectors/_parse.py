"""响应解析的小工具：结构或数值与文档不符一律抛 `BackfillError`，不返回半截数据。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from common.logging import get_logger
from quant.series import Bar
from research.collectors._window import Window
from research.collectors.base import Page
from research.errors import BackfillError

__all__ = ["bars_page", "make_bar", "need_float", "need_int", "need_list", "need_map"]

_log = get_logger(__name__)
_FULL: Final = 1.0


def need_float(value: object, what: str) -> float:
    """有限数值（多为数字字符串）。"""
    if not isinstance(value, bool) and isinstance(value, (str, int, float)):
        try:
            number = float(value)
        except ValueError:
            number = math.nan
        if math.isfinite(number):
            return number
    raise BackfillError(f"{what}: 期望数值，实际是 {value!r}")


def need_int(value: object, what: str) -> int:
    """整数时刻（整数或数字字符串）。"""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    raise BackfillError(f"{what}: 期望整数，实际是 {value!r}")


def need_list(value: object, what: str, *, min_len: int = 0) -> Sequence[Any]:
    """数组，且至少 `min_len` 项。"""
    if not isinstance(value, list) or len(value) < min_len:
        raise BackfillError(f"{what}: 期望至少 {min_len} 项的数组，实际是 {value!r:.200}")
    return value


def need_map(value: object, what: str) -> Mapping[str, Any]:
    """对象。"""
    if not isinstance(value, dict):
        raise BackfillError(f"{what}: 期望对象，实际是 {value!r:.200}")
    return value


def make_bar(
    open_ms: int, step_ms: int, ohlc: Sequence[object], vol: object, buy: object | None, what: str
) -> Bar | None:
    """一根历史 K 线；价格不为正或高低与开收矛盾时返回 None（当作缺，由调用方计数）。

    `buy` 为 None 表示来源不提供主动买卖量；卖 = 量 − 买，浮点误差造成的极小负数归零。

    Raises:
        BackfillError: 数值读不出来，或开盘时刻没有按周期对齐（说明响应的含义变了）。
    """
    if open_ms % step_ms:
        raise BackfillError(f"{what}: 开盘时刻没有按 {step_ms} 毫秒对齐: {open_ms}")
    o, h, low, c = (need_float(value, what) for value in ohlc)
    vol_base = need_float(vol, what)
    if low <= 0 or h < max(o, c) or low > min(o, c) or vol_base < 0:
        return None
    buy_base = None if buy is None else need_float(buy, what)
    sell_base = None if buy_base is None else max(0.0, vol_base - buy_base)
    return Bar(open_ms, open_ms + step_ms, o, h, low, c, vol_base, buy_base, sell_base, _FULL)


def bars_page(what: str, window: Window, parsed: Iterable[Bar | None]) -> Page:
    """只留窗口内的条，按时刻升序去重；窗口右端由 `closed_window` 保证全部已收盘。"""
    rows = list(parsed)
    kept = {bar.open_ms: bar for bar in rows if bar is not None and window.holds(bar.open_ms)}
    invalid = sum(1 for bar in rows if bar is None)
    if invalid:
        _log.warning("history_bars_invalid", series=what, dropped=invalid,
                     from_ms=window.start_ms, to_ms=window.end_ms)  # fmt: skip
    return Page(tuple(kept[key] for key in sorted(kept)), (), window.next_ms)
