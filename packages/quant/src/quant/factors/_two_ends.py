"""持仓 / 期权 / 结构 / 外部四族共用的内部工具：取一个数值点、配对「现在 / 之前」两端。

口径只写在这一处：

- 某时刻的读数 = 可得时刻在 `(时刻 − 允许年龄, 时刻]` 内的最新点，**只往前找，不往后找**；
- 最新一端取不到 → 原样给出它的原因（`stale_input` / `no_data`；价格还有 `low_coverage`）；
- 只缺较早的一端 → `low_coverage`，`coverage` 记 0.5（两端只有一端）；
- 不为正的价格是坏数据，当作缺失（与 `_hour_grid` 一致）。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from quant.asof import AsOf
from quant.factors._hour_grid import Probe, positive_int, timeframe
from quant.factors.params import Params
from quant.factors.spec import RawResult, Reason
from quant.factors.windows import atr_at, latest_point, price_at
from quant.rules import RulesError

__all__ = [
    "PCT",
    "Ends",
    "Reading",
    "duration_ms",
    "latest_result",
    "metric_ends",
    "past_missing",
    "positive",
    "price_and_atr",
    "price_ends",
    "price_reading",
    "reading_at",
    "worst_reason",
]

PCT: Final = 100.0
_ONE_OF_TWO: Final = 0.5


@dataclass(frozen=True, slots=True)
class Reading:
    """一个数值读数和它的可得时刻。"""

    value: float
    avail_ms: int


@dataclass(frozen=True, slots=True)
class Ends:
    """同一条序列在 t（`now`）与 t − 跨度（`past`）的读数。"""

    now: Reading
    past: Reading


def duration_ms(params: Params, key: str, unit_ms: int) -> int:
    """时长参数换成毫秒；`unit_ms` 是该参数的单位（分钟 / 小时 / 天）。

    Raises:
        RulesError: 缺失、不是数值，或不大于 0——时长为 0 时窗口恒为空，会被误读成缺数据。
    """
    value = params.num(key)
    if value <= 0:
        raise RulesError(f"因子参数 {key!r} 必须大于 0，实际是 {value}")
    return round(value * unit_ms)


def worst_reason(reasons: Iterable[Reason]) -> Reason:
    """几路可互相替代的输入都取不到时合并原因：有一路曾经有过数据就算过期，否则算无数据。"""
    return "stale_input" if "stale_input" in set(reasons) else "no_data"


def reading_at(reader: AsOf, metric: str, at_ms: int, max_age_ms: int) -> Reading | Reason:
    """某时刻能看到的最新数值；类别点混进数值序列按无数据处理。"""
    point = latest_point(reader, metric, at_ms, max_age_ms)
    if isinstance(point, str):
        return point
    return "no_data" if point.value is None else Reading(point.value, point.avail_ms)


def positive(found: Reading | Reason) -> Reading | Reason:
    """价格一类必须为正的读数：不为正就当作缺失。"""
    return found if isinstance(found, str) or found.value > 0 else "no_data"


def price_reading(reader: AsOf, venue: str, market: str, at_ms: int) -> Reading | Reason:
    """某时刻的价格（收盘恰好在该时刻、一分钟都不缺的 15m 条），美元。"""
    px = price_at(reader, venue, market, at_ms)
    return px if isinstance(px, str) else positive(Reading(px, at_ms))


def latest_result(probe: Probe, reader: AsOf, metric: str, max_age_ms: int) -> RawResult:
    """最新读数原样作为因子值。"""
    found = reading_at(reader, metric, probe.t_ms, max_age_ms)
    if isinstance(found, str):
        return probe.missing(found, metric=metric)
    return RawResult.ok(found.value, coverage=1.0, as_of_ms=found.avail_ms)


def past_missing(probe: Probe, as_of_ms: int, **detail: object) -> RawResult:
    """最新一端有、较早一端缺：比不出变化。`detail` 只进日志。"""
    return probe.missing("low_coverage", coverage=_ONE_OF_TWO, as_of_ms=as_of_ms, **detail)


def _pair(
    probe: Probe, now: Reading | Reason, past: Reading | Reason, series: str
) -> Ends | RawResult:
    if isinstance(now, str):
        return probe.missing(now, series=series)
    if isinstance(past, str):
        return past_missing(probe, now.avail_ms, series=series, past=past)
    return Ends(now, past)


def metric_ends(
    probe: Probe, reader: AsOf, metric: str, span_ms: int, max_age_ms: int
) -> Ends | RawResult:
    """点序列在 t 与 t − `span_ms` 的两端读数；取不齐时是带原因的 `RawResult`。"""
    now = reading_at(reader, metric, probe.t_ms, max_age_ms)
    past = reading_at(reader, metric, probe.t_ms - span_ms, max_age_ms)
    return _pair(probe, now, past, metric)


def price_ends(
    probe: Probe, reader: AsOf, venue: str, market: str, span_ms: int
) -> Ends | RawResult:
    """价格在 t 与 t − `span_ms` 的两端读数；取不齐时是带原因的 `RawResult`。"""
    now = price_reading(reader, venue, market, probe.t_ms)
    past = price_reading(reader, venue, market, probe.t_ms - span_ms)
    return _pair(probe, now, past, f"{venue}:{market}")


def price_and_atr(probe: Probe, reader: AsOf, params: Params) -> tuple[float, float] | RawResult:
    """（现价, ATR），美元；用参数 `venue`、`market`、`atr_tf`、`atr_period`、`atr_warmup_bars`。

    ATR 为 0（价格一动不动）算不出「多少倍 ATR」→ `zero_dispersion`。
    """
    venue, market, tf = params.text("venue"), params.text("market"), timeframe(params, "atr_tf")
    price = price_reading(reader, venue, market, probe.t_ms)
    if isinstance(price, str):
        return probe.missing(price, series=f"{venue}:{market}")
    atr = atr_at(reader, venue, market, tf, probe.t_ms, period=positive_int(params, "atr_period"),
                 warmup_bars=positive_int(params, "atr_warmup_bars"))  # fmt: skip
    if isinstance(atr, str):
        return probe.missing(atr, atr_tf=tf)
    if atr <= 0:
        return probe.missing("zero_dispersion", coverage=1.0, as_of_ms=probe.t_ms, atr_tf=tf)
    return price.value, atr
