"""ZigZag 的逐根状态转移（`pivots` 的内核）。纯函数：不碰时钟、网络、库，不改入参。

规则（P2 规格 3.4，细节见 `pivots` 模块文档）：
- 已定向（`leg = ±1`）：先用这根的最高 / 最低刷新候选极值（严格更高 / 更低才换，持平保留更早那根），
  再按**收盘价**量回撤；回撤 ≥ N × ATR（ATR 含这根）即确认，同时换到反方向的新腿。
  同一根 K 线至多确认一个拐点。
- 换腿：新腿的候选极值只取**严格晚于已确认极值那根**的价格——极值根之后到触发根（含）各根的
  最低 / 最高里最极端的一根（持平取更早那根），这样相邻两枚拐点之间不会漏掉更极端的影线。
  触发根就是极值根时，K 线内高低的先后无从得知，只有收盘价一定发生在极值之后：新腿从这根的
  收盘价起算，不用它的反向影线（否则会确认出一枚时间倒置的拐点）。
- 未定向（`leg = 0`）：状态里没有候选极值，高低两头的极值由调用方从 K 线序列回看得到
  （`Extremes`）。哪一头先被收盘价反向走出 N × ATR 就确认哪一头；两头同时满足取时间更近的那个。
  极值落在序列第一根上时左侧没有数据，只定向、不记拐点。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from common.logging import get_logger
from contract import PivotKind
from market.calc._bars import atr_step
from market.calc.states import Pivot, ZigzagState
from market.domain_p2 import BarAgg

__all__ = ["Extremes", "advance", "extremes_of", "widen"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Extremes:
    """未定向阶段回看得到的高低极值（不进状态）。

    Attributes:
        hi_px / hi_ms: 迄今最高价与所在 K 线的开盘时刻（持平取更早那根）。
        lo_px / lo_ms: 迄今最低价与所在 K 线的开盘时刻。
        first_ms: 回看到的第一根 K 线的开盘时刻（极值落在它上面时不记拐点）。
    """

    hi_px: float
    hi_ms: int
    lo_px: float
    lo_ms: int
    first_ms: int


def widen(extremes: Extremes | None, bar: BarAgg) -> Extremes:
    """把一根 K 线并入高低极值。"""
    if extremes is None:
        return Extremes(bar.high, bar.open_ms, bar.low, bar.open_ms, bar.open_ms)
    out = extremes
    if bar.high > out.hi_px:
        out = replace(out, hi_px=bar.high, hi_ms=bar.open_ms)
    if bar.low < out.lo_px:
        out = replace(out, lo_px=bar.low, lo_ms=bar.open_ms)
    return out


def extremes_of(bars: Sequence[BarAgg]) -> Extremes | None:
    """一串 K 线的高低极值；空序列为 None。"""
    extremes: Extremes | None = None
    for bar in bars:
        extremes = widen(extremes, bar)
    return extremes


def _pivot(
    kind: PivotKind, price: float, extreme_ms: int, bar: BarAgg, state: ZigzagState, unit: float
) -> Pivot:
    prev = state.confirmed[-1] if state.confirmed else None
    if prev is None:
        return Pivot(kind, price, extreme_ms, bar.close_ms, None, None)
    swing_pct = (price - prev.price) / prev.price * 100
    return Pivot(kind, price, extreme_ms, bar.close_ms, swing_pct, abs(price - prev.price) / unit)


def _restart(
    trail: Sequence[BarAgg], after_ms: int, new_leg: Literal[1, -1], state: ZigzagState
) -> tuple[float, int]:
    """新腿的候选极值（价位，所在 K 线开盘时刻）：只取严格晚于已确认极值那根的价格。

    Args:
        trail: 到触发根为止（含）的 K 线，升序；从尾部往回走到 `after_ms` 为止。
        after_ms: 已确认极值所在 K 线的开盘时刻。
        new_leg: 新腿方向（1 = 上行腿，候选为最高；-1 = 下行腿，候选为最低）。
        state: 只用于日志。
    """
    trigger = trail[-1]
    best: tuple[float, int] | None = None
    index = len(trail) - 1
    while index >= 0 and trail[index].open_ms > after_ms:
        bar = trail[index]
        price = bar.high if new_leg == 1 else bar.low
        # 从后往前走：持平时让更早那根胜出
        if best is None or (price >= best[0] if new_leg == 1 else price <= best[0]):
            best = (price, bar.open_ms)
        index -= 1
    if best is None:
        # 触发根就是极值根：K 线内先后未知，只有收盘价一定在极值之后
        return trigger.close, trigger.open_ms
    if index < 0:
        _log.warning("zigzag_lookback_short", level=state.level, timeframe=state.timeframe,
                     extreme_ms=after_ms, first_bar_ms=trail[0].open_ms,
                     trigger_ms=trigger.open_ms, used_ms=best[1])  # fmt: skip
    return best


def _turn(
    state: ZigzagState,
    trail: Sequence[BarAgg],
    after_ms: int,
    new_leg: Literal[1, -1],
    pivot: Pivot | None,
    keep: int,
) -> ZigzagState:
    """换腿：新腿的候选极值取已确认极值之后（到触发根为止）最极端的价位。"""
    confirmed = state.confirmed if pivot is None else (*state.confirmed, pivot)[-keep:]
    ext_px, ext_ms = _restart(trail, after_ms, new_leg, state)
    return replace(state, leg=new_leg, ext_px=ext_px, ext_ms=ext_ms, confirmed=confirmed)


def _swing(
    state: ZigzagState, trail: Sequence[BarAgg], n_atr: float, unit: float | None, keep: int
) -> ZigzagState:
    """已定向：先用这根刷新候选极值，再看收盘价自它回撤是否 ≥ N × ATR；够了就确认并换腿。

    Raises:
        ValueError: 状态已定向却没有候选极值（坏状态，调用方应从零重建）。
    """
    if state.leg == 0 or state.ext_px is None or state.ext_ms is None:
        raise ValueError(
            f"拐点状态损坏（{state.level}: leg={state.leg} 却没有候选极值），需从零重建"
        )
    bar = trail[-1]
    ext_px, ext_ms = state.ext_px, state.ext_ms
    if (bar.high > ext_px) if state.leg == 1 else (bar.low < ext_px):
        ext_px, ext_ms = (bar.high if state.leg == 1 else bar.low), bar.open_ms
        state = replace(state, ext_px=ext_px, ext_ms=ext_ms)
    retrace = (ext_px - bar.close) * state.leg
    if unit is None or retrace < n_atr * unit:
        return state
    kind: PivotKind = "high" if state.leg == 1 else "low"
    pivot = _pivot(kind, ext_px, ext_ms, bar, state, unit)
    _log.info("pivot_confirmed", level=state.level, timeframe=state.timeframe, kind=kind,
              price=pivot.price, extreme_ms=pivot.extreme_ms, confirmed_ms=pivot.confirmed_ms,
              close=bar.close, retrace_atr=retrace / unit, need_atr=n_atr, atr=unit)  # fmt: skip
    return _turn(state, trail, ext_ms, -1 if state.leg == 1 else 1, pivot, keep)


def _pick(extremes: Extremes, close: float, need: float) -> PivotKind | None:
    """未定向：哪一头的极值被收盘价反向走出了阈值；两头都满足取更近的（同一根取回撤更大的）。"""
    fall, rise = extremes.hi_px - close, close - extremes.lo_px
    high_ok, low_ok = fall >= need, rise >= need
    if high_ok and low_ok:
        return "high" if (extremes.hi_ms, fall) >= (extremes.lo_ms, rise) else "low"
    if high_ok:
        return "high"
    return "low" if low_ok else None


def _orient(
    state: ZigzagState,
    trail: Sequence[BarAgg],
    n_atr: float,
    unit: float,
    extremes: Extremes,
    keep: int,
) -> ZigzagState:
    """未定向：出现第一次 ≥ N × ATR 的摆动时定向；极值不在序列第一根上才记为拐点。"""
    bar = trail[-1]
    kind = _pick(extremes, bar.close, n_atr * unit)
    if kind is None:
        return state
    price, at_ms = (
        (extremes.hi_px, extremes.hi_ms) if kind == "high" else (extremes.lo_px, extremes.lo_ms)
    )
    recorded = at_ms != extremes.first_ms
    pivot = _pivot(kind, price, at_ms, bar, state, unit) if recorded else None
    _log.info("zigzag_oriented", level=state.level, timeframe=state.timeframe, first_kind=kind,
              price=price, extreme_ms=at_ms, bar_ms=bar.open_ms, close=bar.close, atr=unit,
              need_atr=n_atr, recorded=recorded)  # fmt: skip
    return _turn(state, trail, at_ms, -1 if kind == "high" else 1, pivot, keep)


def advance(
    state: ZigzagState,
    trail: Sequence[BarAgg],
    n_atr: float,
    extremes: Extremes | None,
    keep: int,
) -> ZigzagState:
    """喂入下一根已收盘 K 线，返回新状态。

    Args:
        state: 上一状态（不被修改）。
        trail: 到这根为止（含）的 K 线，升序；最后一根就是要处理的那根
            （`open_ms > state.cursor_ms`），更早的只在换腿时回看。
        n_atr: 本级的确认倍数 N。
        extremes: 含这根在内的高低极值；只在 `state.leg == 0` 时使用，已定向可传 None。
        keep: 状态里最多保留的已确认拐点数。

    Raises:
        ValueError: `trail` 为空，或状态已定向却没有候选极值（坏状态，调用方应从零重建）。
    """
    if not trail:
        raise ValueError("ZigZag 推进需要至少一根 K 线")
    bar = trail[-1]
    atr = atr_step(state.atr, bar)
    moved = replace(state, cursor_ms=bar.open_ms, atr=atr, last_close=bar.close)
    unit = atr.value if atr.value is not None and atr.value > 0 else None
    if state.leg != 0:
        return _swing(moved, trail, n_atr, unit, keep)
    if unit is None or extremes is None:
        return moved
    return _orient(moved, trail, n_atr, unit, extremes, keep)
