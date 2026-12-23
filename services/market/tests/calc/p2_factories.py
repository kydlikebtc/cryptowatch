"""P2 测试共用的小工厂：聚合条、各状态类型各一个「填满字段」的实例。"""

from __future__ import annotations

from market.calc.states import (
    AtrState,
    Box,
    BreakoutState,
    BreakoutTrack,
    ClosedBox,
    DivergenceState,
    Pivot,
    RangeState,
    TrapState,
    WaveSeg,
    WaveState,
    ZigzagState,
)
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Divergence, Timeframe, Trap

T0 = 1_797_638_400_000  # 2026-12-18 00:00 UTC，同时是 4H / 1D 的边界
H = 3_600_000


def bar(index: int, close: float = 100.0, timeframe: Timeframe = "4h") -> BarAgg:
    """第 `index` 根聚合条：开高低收围着 `close`，带买卖量。"""
    length = TIMEFRAME_MS[timeframe]
    return BarAgg(
        "binance", "perp", "BTC", timeframe, T0 + index * length,
        close - 1, close + 2, close - 2, close, 10.0, 6.0, 4.0, length // 60_000,
    )  # fmt: skip


def divergence() -> Divergence:
    return Divergence(
        f"bearish:{T0 + 5 * H}", "bearish", -1, T0, 97_000.0, 120.0, T0 + 5 * H, 97_400.0, 80.0,
        T0 + 6 * H, None, "tentative", T0 + 6 * H, T0 + 12 * H,
    )  # fmt: skip


def trap() -> Trap:
    return Trap(
        f"binance:long:{T0}", "binance", "long", T0, T0 + 4 * H, 96_800.0, 97_300.0, 1_850.0,
        1_200.0, 420.0, None, None, "tentative", T0 + 8 * H, "open", T0 + 76 * H,
    )  # fmt: skip


def full_states() -> tuple[object, ...]:
    """六种顶层状态各一个，嵌套字段、可空字段都有值与 None 两种情况。"""
    atr = AtrState(14, 14, 97_000.0, 0.0, 512.5)
    box = Box(T0, T0 + 24 * H, 98_600.0, 95_800.0, 1_100.0)
    closed = ClosedBox(
        T0 - 80 * H, T0 - 56 * H, T0 - 4 * H, 96_000.0, 94_000.0, 900.0, 1, T0 - 8 * H,
        96_600.0, 321.5,
    )  # fmt: skip
    track = BreakoutTrack(
        "1h", T0, 97_150.0, 96_650.0, 1, 97_275.0, 97_525.0, 97_725.0, T0 + 30 * H, 97_310.0,
        1.82, "warm", 97_480.0, tp1_hit_ms=None, failed_ms=T0 + 33 * H,
    )  # fmt: skip
    seg = WaveSeg("mature", 0, T0, 97_000.0)
    done = WaveSeg("forming", 0, T0 - 40 * H, 96_000.0, T0, 97_000.0)
    pivot = Pivot("high", 99_200.0, T0 - 30 * H, T0 - 20 * H, None, None)
    pivot2 = Pivot("low", 95_100.0, T0 - 12 * H, T0 - 4 * H, -4.13, 3.2)
    return (
        RangeState("4h", T0 + 52 * H, atr, box, (closed,), 97_400.0),
        BreakoutState("1h", T0 + 34 * H, track, (track,)),
        WaveState(T0 + 52 * H, seg, (done,)),
        ZigzagState("small", "4h", T0, atr, 1, 97_900.0, T0 - 4 * H, 97_400.0, (pivot, pivot2)),
        DivergenceState("1h", T0 + 6 * H, -35.5, (divergence(),), ()),
        TrapState("binance", T0 + 8 * H, (trap(),), ()),
    )
