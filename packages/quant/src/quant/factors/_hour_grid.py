"""`flow` 与 `vol` 共用的内部工具：小时格取值、窗口覆盖度、滚动和与 z 值（P4 规格 3.3）。

口径只写在这一处：

- 窗口右端恒为 t，按小时格取数。某一格没有条、条的 `coverage` 低于 `min_coverage`、或需要的量
  缺失（无买卖量、价格不为正）都算缺格；
- 当前窗口里有值的格占比就是 `RawResult.coverage`。低于 `min_coverage` → `low_coverage`；
  窗口里有一路必需的输入一根条都没有 → `no_data`（哪怕更早有数据）；
- 达标的窗口只对现存的格计算，不按比例放大；
- 滚动和、z 值与 P2 助推因子逐步相同（前缀和、总体标准差），两边才能对到 1e-9。

取不到值时统一走 `Probe.missing`：`RawResult` 只带原因代码，具体差多少（有几格、需要几格）
写进 debug 日志，排查时不用重算。
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from quant.asof import AsOf
from quant.factors.params import Params
from quant.factors.spec import RawResult, Reason
from quant.factors.windows import grid_point
from quant.rules import RulesError
from quant.series import TF_MS, Bar, Tf

__all__ = [
    "Probe",
    "Values",
    "Window",
    "buy_volume",
    "check_window",
    "close_price",
    "log_return",
    "net_flow",
    "open_price",
    "pick_values",
    "positive_int",
    "read_grid_point",
    "rolling_sums",
    "sell_volume",
    "tf_slots",
    "timeframe",
    "volume",
    "zscore",
]

_log = get_logger(__name__)

_FLAT_REL: Final = 1e-12
"""标准差不到样本量级的这个比例就是常数序列：前缀和的舍入误差会让它的标准差不恰好为 0。"""

Slots = Sequence[Bar | None]
Values = tuple[float | None, ...]


@dataclass(frozen=True, slots=True)
class Window:
    """覆盖度达标的当前窗口。

    Attributes:
        present: 有值的格的取值，按时刻升序，至少一项。
        coverage: 有值的格占比，0–1。
        as_of_ms: 最新一个有值的格的收盘时刻。
    """

    present: tuple[float, ...]
    coverage: float
    as_of_ms: int

    def ok(self, raw: float) -> RawResult:
        """用这个窗口算出了读数。"""
        return RawResult.ok(raw, coverage=self.coverage, as_of_ms=self.as_of_ms)


@dataclass(frozen=True, slots=True)
class Probe:
    """一次取值的上下文：哪个函数、哪一格。只用来带着现场信息报告「取不到」。"""

    fn: str
    t_ms: int

    def missing(
        self,
        reason: Reason,
        *,
        coverage: float | None = None,
        as_of_ms: int | None = None,
        **detail: object,
    ) -> RawResult:
        """记一条 debug 日志并返回「取不到」的结果；`detail` 只进日志。"""
        _log.debug("factor_raw_missing", fn=self.fn, ts_ms=self.t_ms, reason=reason,
                   coverage=coverage, as_of_ms=as_of_ms, **detail)  # fmt: skip
        return RawResult.missing(reason, coverage=coverage, as_of_ms=as_of_ms)

    def unusable(self, window: Window, reason: Reason, **detail: object) -> RawResult:
        """当前窗口达标，但后面的步骤（基线、离散度、分母）算不出数。"""
        return self.missing(reason, coverage=window.coverage, as_of_ms=window.as_of_ms, **detail)


def positive_int(params: Params, key: str) -> int:
    """正整数参数（窗口、基线天数）。

    Raises:
        RulesError: 缺失、不是整数，或不大于 0——窗口为 0 时切片会悄悄变成整段序列。
    """
    value = params.integer(key)
    if value <= 0:
        raise RulesError(f"因子参数 {key!r} 必须大于 0，实际是 {value}")
    return value


def timeframe(params: Params, key: str) -> Tf:
    """K 线周期参数。

    Raises:
        RulesError: 不是支持的周期。
    """
    text = params.text(key)
    for tf in TF_MS:
        if tf == text:
            return tf
    raise RulesError(f"因子参数 {key!r} 不是支持的周期: {text!r}，可选 {list(TF_MS)}")


def tf_slots(
    reader: AsOf, venue: str, market: str, tf: Tf, t_ms: int, count: int
) -> tuple[Bar | None, ...]:
    """t 之前 `count` 个 `tf` 周期格的条，升序，最后一格收盘在 t；没有条的格为 None。

    `windows.hour_slots` 的任意周期版。
    """
    length = TF_MS[tf]
    start_ms = t_ms - count * length
    slots: list[Bar | None] = [None] * count
    for bar in reader.bars(venue, market, tf, start_ms, t_ms):
        slots[(bar.close_ms - start_ms - 1) // length] = bar
    return tuple(slots)


def read_grid_point(probe: Probe, reader: AsOf, metric: str) -> RawResult:
    """原样读一条 `p2.*` 数值序列在 t 这一格的点：那一格没写就是缺，不拿旧值顶替。"""
    point = grid_point(reader, metric, probe.t_ms)
    if isinstance(point, str):
        return probe.missing(point, metric=metric)
    if point.value is None:
        return probe.missing("no_data", metric=metric, text=point.text)
    return RawResult.ok(point.value, coverage=1.0, as_of_ms=point.avail_ms)


def net_flow(bar: Bar) -> float | None:
    """主动净买量，BTC。"""
    return bar.net_base


def buy_volume(bar: Bar) -> float | None:
    """主动买量，BTC。"""
    return bar.buy_base


def sell_volume(bar: Bar) -> float | None:
    """主动卖量，BTC。"""
    return bar.sell_base


def volume(bar: Bar) -> float:
    """成交量，BTC。"""
    return bar.vol_base


def open_price(bar: Bar) -> float | None:
    """开盘价，美元；不为正的价格是坏数据，当作缺失（不能取对数、不能做分母）。"""
    return bar.open if bar.open > 0 else None


def close_price(bar: Bar) -> float | None:
    """收盘价，美元；同样不接受不为正的价格。"""
    return bar.close if bar.close > 0 else None


def pick_values(slots: Slots, min_coverage: float, pick: Callable[[Bar], float | None]) -> Values:
    """逐格取值；缺条、覆盖度不足或 `pick` 给不出值的格为 None。"""
    return tuple(None if bar is None or bar.coverage < min_coverage else pick(bar) for bar in slots)


def check_window(
    probe: Probe, inputs: Sequence[Slots], values: Values, min_coverage: float
) -> Window | RawResult:
    """当前窗口的覆盖度检查。

    Args:
        probe: 取值上下文。
        inputs: 这个窗口必需的各路输入（一路或多路）的格，与 `values` 逐格对应。
        values: 由各路输入算出的逐格取值，任何一路缺格都应为 None。
        min_coverage: 有值的格占比下限。

    Returns:
        达标的窗口；或 `no_data`（有一路在窗口里一根条都没有）/ `low_coverage`（每路都有条，
        但有值的格不够）。
    """
    valued = [i for i, value in enumerate(values) if value is not None]
    coverage = len(valued) / len(values)
    if valued and len(valued) >= min_coverage * len(values):
        as_of_ms = max(bar.close_ms for slots in inputs if (bar := slots[valued[-1]]) is not None)
        return Window(tuple(v for v in values if v is not None), coverage, as_of_ms)
    seen = [[bar.close_ms for bar in slots if bar is not None] for slots in inputs]
    return probe.missing("low_coverage" if all(seen) else "no_data", coverage=coverage,
                         as_of_ms=max((at for side in seen for at in side), default=None),
                         slots=len(values), valued=len(valued),
                         bars=[len(side) for side in seen])  # fmt: skip


def rolling_sums(values: Values, window: int, min_coverage: float) -> Values:
    """以第 `window … len(values)` 格收尾的各滚动窗口之和；有值的格不足覆盖度的窗口为 None。

    最后一项就是当前窗口，其余是基线。
    """
    totals, counts = [0.0], [0]
    for value in values:
        totals.append(totals[-1] + (value or 0.0))
        counts.append(counts[-1] + (value is not None))
    need = min_coverage * window
    return tuple(
        totals[end] - totals[end - window] if counts[end] - counts[end - window] >= need else None
        for end in range(window, len(values) + 1)
    )


def zscore(current: float, base: Sequence[float]) -> float | None:
    """`(current − 基线均值) ÷ 基线总体标准差`；基线是常数序列时为 None。"""
    std = statistics.pstdev(base)
    if std <= _FLAT_REL * max(map(abs, base)):
        return None
    return (current - statistics.fmean(base)) / std


def log_return(start: float | None, end: float | None) -> float | None:
    """`ln(end ÷ start)`；任一端缺失为 None。"""
    return None if start is None or end is None else math.log(end / start)
