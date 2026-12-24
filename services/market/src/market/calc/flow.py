"""同窗口净流计算器（P5 规格 1.3）：币安现货与币安 U 本位永续在同一段时间里的主动净买与成交量。

两边都只用币安，起止完全相同，正负与大小才能放在一起比。现货卡 `SpotRow` 的 24 小时净量以
「此刻」为右端，这里以两条序列都已收盘的最后一分钟为右端，两处可能差一两分钟的量。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import FLOW_WINDOWS_H, FlowWindow
from market.calc._lookup import HOUR_MS, MINUTE_MS
from market.calc.types import FlowInputs
from market.domain import Bar1m
from market.rules.model import SpotRules

__all__ = ["flow_windows"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _Side:
    """一侧在一个窗口里的主动净买与成交量；分钟覆盖不足时两项都为 None。"""

    net: float | None = None
    vol: float | None = None


_NO_SIDE: Final = _Side()


def _common_end_ms(inputs: FlowInputs) -> int | None:
    """两条序列都有的最后一分钟的收盘时刻；没有共同的分钟为 None。"""
    spot_minutes = {bar.open_ms for bar in inputs.spot_bars}
    common = (bar.open_ms for bar in inputs.perp_bars if bar.open_ms in spot_minutes)
    last_ms = max(common, default=None)
    return None if last_ms is None else last_ms + MINUTE_MS


def _side(bars: Sequence[Bar1m], end_ms: int, hours: int, rules: SpotRules) -> _Side:
    """汇总 `[end_ms − hours, end_ms)`；没有买卖量的分钟不计入，同一分钟重复的条只算一根。"""
    start_ms = end_ms - hours * HOUR_MS
    flows = {
        bar.open_ms: (bar.buy_base, bar.sell_base)
        for bar in bars
        if start_ms <= bar.open_ms < end_ms
        and bar.buy_base is not None
        and bar.sell_base is not None
    }
    if len(flows) / (hours * HOUR_MS // MINUTE_MS) < rules.min_window_coverage:
        return _NO_SIDE
    buy, sell = (sum(side) for side in zip(*flows.values(), strict=True))
    return _Side(buy - sell, buy + sell)


def _window(inputs: FlowInputs, end_ms: int | None, hours: int, rules: SpotRules) -> FlowWindow:
    spot = perp = _NO_SIDE
    if end_ms is not None:
        spot = _side(inputs.spot_bars, end_ms, hours, rules)
        perp = _side(inputs.perp_bars, end_ms, hours, rules)
    return FlowWindow(
        hours=hours,
        end_ms=None if spot.net is None and perp.net is None else end_ms,
        spot_net_btc=spot.net,
        spot_vol_btc=spot.vol,
        perp_net_btc=perp.net,
        perp_vol_btc=perp.vol,
    )


def flow_windows(
    inputs: FlowInputs, now_ms: int, rules: SpotRules, *, tolerance_ms: int
) -> tuple[FlowWindow, ...]:
    """恰好三行，`hours` 依次为 `contract.FLOW_WINDOWS_H`（1、4、24）。

    - 右端 `end_ms`：现货与永续都有的最后一分钟的收盘时刻，三行相同；窗口是
      `[end_ms − hours, end_ms)`，两侧起止完全相同。
    - 净量 = 主动买 − 主动卖，成交量 = 主动买 + 主动卖，币数量；缺的分钟不补也不放大。
    - 某一侧有买卖量的分钟占比低于 `rules.min_window_coverage` 时该侧两项为 null；
      两侧都算不出时 `end_ms` 也为 null。
    - 右端距 `now_ms` 超过 `tolerance_ms`（有一条序列停更）时三行全为 null：
      旧窗口不冒充「近 N 小时」。

    Raises:
        ValueError: `tolerance_ms` 为负。
    """
    if tolerance_ms < 0:
        raise ValueError(f"tolerance_ms 不能为负: {tolerance_ms}")
    end_ms = _common_end_ms(inputs)
    if end_ms is not None and now_ms - end_ms > tolerance_ms:
        _log.warning("flow_windows_stale", end_ms=end_ms, lag_ms=now_ms - end_ms,
                     tolerance_ms=tolerance_ms)  # fmt: skip
        end_ms = None
    rows = tuple(_window(inputs, end_ms, hours, rules) for hours in FLOW_WINDOWS_H)
    _log.debug(
        "flow_windows_built",
        end_ms=end_ms,
        spot_bars=len(inputs.spot_bars),
        perp_bars=len(inputs.perp_bars),
        spot_net=[row.spot_net_btc for row in rows],
        perp_net=[row.perp_net_btc for row in rows],
    )
    return rows
