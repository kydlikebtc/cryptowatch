"""箱体 / 破位 / 波段测试共用的造数工具：手工 K 线、预热好的状态、确定性的伪随机行情。

手工序列的约定：每根 K 线的真实波幅都是 100（高低差 100，且前收落在本根高低之间），
所以 ATR14 恒等于 100，箱宽阈值（1.0–3.5 × ATR）就是 100–350 美元，边界可以精确取到。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Literal

from market.calc._bars import atr_init, atr_step
from market.calc.states import AtrState, ClosedBox, RangeState
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Timeframe
from market.rules.structure_model import StructureRules

T0 = 1_797_638_400_000  # 2026-12-18 00:00 UTC，同时是 1H / 4H / 1D 的边界
H = 3_600_000
ATR = 100.0
WARM_BARS = 15  # 预热状态视作已经处理过的根数（下标 0–14）


def open_ms(index: int, tf: Timeframe = "4h") -> int:
    """第 `index` 根的开盘时刻。"""
    return T0 + index * TIMEFRAME_MS[tf]


def close_ms(index: int, tf: Timeframe = "4h") -> int:
    """第 `index` 根的收盘时刻。"""
    return open_ms(index + 1, tf)


def mk(
    index: int,
    low: float,
    close: float,
    *,
    high: float | None = None,
    vol: float = 100.0,
    tf: Timeframe = "4h",
    net: float | None = 0.0,
) -> BarAgg:
    """第 `index` 根：`[low, high]`（缺省 high = low + 100）、收盘 `close`、成交量 `vol`。

    `net` 是主动净买量（买 − 卖）；传 None 表示这根没有买卖量。
    """
    top = low + ATR if high is None else high
    buy = None if net is None else (vol + net) / 2
    sell = None if net is None else (vol - net) / 2
    minutes = TIMEFRAME_MS[tf] // 60_000
    return BarAgg(
        "binance", "perp", "BTC", tf, open_ms(index, tf), low, top, low, close, vol, buy, sell,
        minutes,
    )  # fmt: skip


def seq(
    start: int, rows: Sequence[tuple[float, float]], *, tf: Timeframe = "4h", vol: float = 100.0
) -> list[BarAgg]:
    """从下标 `start` 起的一串 K 线，`rows` 每项是 (low, close)，高 = low + 100。"""
    return [mk(start + i, low, close, tf=tf, vol=vol) for i, (low, close) in enumerate(rows)]


def warm_range_state(
    prev_close: float,
    *,
    tf: Literal["4h", "1h"] = "4h",
    closed: tuple[ClosedBox, ...] = (),
) -> RangeState:
    """已处理完下标 0–14、ATR14 恰为 100 的箱体状态（之后喂下标 15 起的 K 线）。"""
    atr = AtrState(14, 14, prev_close, 14 * ATR, ATR)
    return RangeState(tf, open_ms(WARM_BARS - 1, tf), atr, None, closed, prev_close)


BOX_LOW = 10_000.0
BOX_HIGH = 10_200.0
BOX_ROWS: tuple[tuple[float, float], ...] = (
    (10_000.0, 10_100.0), (10_100.0, 10_100.0), (10_000.0, 10_100.0),
    (10_100.0, 10_100.0), (10_000.0, 10_100.0), (10_100.0, 10_150.0),
)  # fmt: skip
"""六根 4H：合起来恰好是 [10,000, 10,200] 的箱体（宽 200 = 2 × ATR，容差 50），最后收在 10,150。"""
FIRST_BOX = WARM_BARS  # 箱体第一根的下标
FORMED_AT = WARM_BARS + 5  # 箱体成立那根的下标


def box_bars(tf: Timeframe = "4h") -> list[BarAgg]:
    """下标 15–20 的六根箱体 K 线（前收须为 10,050 一类落在第一根高低之间的价）。"""
    return seq(FIRST_BOX, BOX_ROWS, tf=tf)


def closed_box(
    index: int, bars_long: int, *, high: float = BOX_HIGH, low: float = BOX_LOW,
    exit_dir: Literal[1, -1] = 1, tf: Timeframe = "4h", vol: float = 100.0,
) -> ClosedBox:  # fmt: skip
    """一个从下标 `index` 起、持续 `bars_long` 根（含破位那根）的已结束箱体。"""
    last = index + bars_long - 1
    edge = high if exit_dir == 1 else low
    return ClosedBox(
        open_ms(index, tf), close_ms(index + 5, tf), close_ms(last, tf), high, low, ATR, exit_dir,
        open_ms(last, tf), edge + exit_dir * (high - low), vol,
    )  # fmt: skip


def lcg(seed: int) -> Iterator[float]:
    """确定性的伪随机数（0–1），测试用：不依赖 random 模块，结果逐次运行相同。"""
    state = seed
    while True:
        state = (1_103_515_245 * state + 12_345) % 2_147_483_648
        yield state / 2_147_483_648


def synthetic_bars(count: int, seed: int, *, tf: Timeframe = "4h") -> list[BarAgg]:
    """震荡与单边交替的伪随机行情：足以让箱体多次成立、被破位、破位后或延伸或失败。"""
    rnd = lcg(seed)
    price = 50_000.0
    drift = 0.0
    out: list[BarAgg] = []
    for index in range(count):
        if index % 24 == 0:
            regime = next(rnd)
            drift = 0.0 if regime < 0.55 else (260.0 if regime < 0.78 else -260.0)
        move = drift + (next(rnd) - 0.5) * 240.0
        opened = price
        price = max(1_000.0, price + move)
        wick_up = next(rnd) * 90.0
        wick_dn = next(rnd) * 90.0
        high = max(opened, price) + wick_up
        low = min(opened, price) - wick_dn
        vol = 80.0 + next(rnd) * 60.0 + abs(move) * 0.9
        net = (next(rnd) - 0.5) * vol
        out.append(
            BarAgg(
                "binance",
                "perp",
                "BTC",
                tf,
                open_ms(index, tf),
                opened,
                high,
                low,
                price,
                vol,
                (vol + net) / 2,
                (vol - net) / 2,
                TIMEFRAME_MS[tf] // 60_000,
            )
        )
    return out


SERIES_SEED = 36
"""这个种子下 420 根 4H 里箱体十余次成立与破位，破位后的命中、失败、缩量 / 放量各档都出现过
（各测试文件开头有断言盯着这一点，换种子或改生成器时会立刻发现用例变空）。"""


def synthetic_series(count: int = 420, *, tf: Timeframe = "4h") -> list[BarAgg]:
    """性质测试共用的伪随机行情。"""
    return synthetic_bars(count, SERIES_SEED, tf=tf)


def reference_atr(bars: Sequence[BarAgg], period: int = 14) -> float | None:
    """逐根喂完 `bars` 之后的 ATR（对照用）。"""
    state = atr_init(period)
    for bar in bars:
        state = atr_step(state, bar)
    return state.value


def with_range_tf(
    rules: StructureRules, tf: Literal["4h", "1h"], **changes: float | None
) -> StructureRules:
    """改掉某个周期的箱体阈值后的规则副本。"""
    frames = dict(rules.range.timeframes)
    frames[tf] = frames[tf].model_copy(update=changes)
    return rules.model_copy(update={"range": rules.range.model_copy(update={"timeframes": frames})})


def with_section(rules: StructureRules, section: str, **changes: object) -> StructureRules:
    """改掉某一节（range / breakout / wave）若干字段后的规则副本。"""
    return rules.model_copy(update={section: getattr(rules, section).model_copy(update=changes)})
