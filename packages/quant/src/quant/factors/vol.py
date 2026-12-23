"""波动与量能族 `V_` 的因子函数（P4 规格 3.3）。

共同口径：
- 已实现波动 = 1h 对数收益的均方根（均值按 0 计）× √(年化小时数) × 100，年化 %；
  两个相邻小时格都有条才算一个收益；
- ATR 用 `windows.atr_at`（Wilder，固定预热根数），现价用 `windows.price_at`；
- 覆盖度规则同 `flow` 模块。
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Final

from quant.asof import AsOf
from quant.factors._hour_grid import (
    Probe,
    Values,
    Window,
    check_window,
    close_price,
    log_return,
    pick_values,
    positive_int,
    read_grid_point,
    timeframe,
    volume,
)
from quant.factors.declare import factor
from quant.factors.params import Params
from quant.factors.spec import RawResult, Reason
from quant.factors.windows import atr_at, hour_slots, price_at
from quant.rules import RulesError
from quant.series import DAY_MS, HOUR_MS

__all__ = [
    "vol_atr_pct",
    "vol_booster",
    "vol_liq_burst",
    "vol_range_compress",
    "vol_rv_ratio",
    "vol_volume_rel",
]

_DAY_H: Final = 24
_HOUR_MIN: Final = 60
_PCT: Final = 100.0
_LIQ_SIDES: Final = ("liq_long_usd", "liq_short_usd")


def _atr(reader: AsOf, t_ms: int, params: Params) -> float | Reason:
    return atr_at(
        reader,
        params.text("venue"),
        params.text("market"),
        timeframe(params, "atr_tf"),
        t_ms,
        period=positive_int(params, "atr_period"),
        warmup_bars=positive_int(params, "atr_warmup_bars"),
    )


@factor("vol_booster")
def vol_booster(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`V_mkt24h`：原样读 P2 助推因子在 t 这一格的输出（三所 24h 成交量 ÷ 30 日均值），倍数。

    params: `metric` 序列名（`p2.booster.V_mkt24h`）。
    """
    return read_grid_point(Probe("vol_booster", t_ms), reader, params.text("metric"))


@factor("vol_atr_pct")
def vol_atr_pct(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`V_atr_pct_4h`：ATR ÷ 现价 × 100，%。

    params: `venue`、`market`、`atr_tf`、`atr_period`、`atr_warmup_bars`。
    """
    probe, atr = Probe("vol_atr_pct", t_ms), _atr(reader, t_ms, params)
    price = price_at(reader, params.text("venue"), params.text("market"), t_ms)
    if isinstance(price, str):
        return probe.missing(price, part="price")
    if isinstance(atr, str):
        return probe.missing(atr, part="atr")
    if price <= 0:
        return probe.missing("zero_dispersion", as_of_ms=t_ms, price=price)
    return RawResult.ok(atr / price * _PCT, coverage=1.0, as_of_ms=t_ms)


def _root_mean_square(values: Sequence[float]) -> float:
    return math.sqrt(math.fsum(v * v for v in values) / len(values))


@factor("vol_rv_ratio")
def vol_rv_ratio(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`V_rv_ratio`：近 `short_h` 小时已实现波动 ÷ 近 `long_h` 小时已实现波动，倍数（1 为持平）。

    两个窗口都要达到 `min_coverage`，`coverage` 取较小的一个；长窗波动为 0 → `zero_dispersion`。
    年化系数在比值里约掉，不参与计算。

    params: `venue`、`market`、`short_h`、`long_h`、`min_coverage`。
    """
    probe = Probe("vol_rv_ratio", t_ms)
    short_h, long_h = positive_int(params, "short_h"), positive_int(params, "long_h")
    if short_h > long_h:
        raise RulesError(f"short_h 不能大于 long_h: {short_h} > {long_h}")
    min_coverage = params.num("min_coverage")
    # 多取一格：窗口里第一个小时的收益要用它之前那一格的收盘。
    slots = hour_slots(reader, params.text("venue"), params.text("market"), t_ms, long_h + 1)
    closes = pick_values(slots, min_coverage, close_price)
    returns: Values = tuple(map(log_return, closes[:-1], closes[1:]))
    long = check_window(probe, (slots[1:],), returns, min_coverage)
    short = check_window(probe, (slots[-short_h:],), returns[-short_h:], min_coverage)
    if isinstance(short, RawResult) or isinstance(long, RawResult):
        gaps = [window for window in (short, long) if isinstance(window, RawResult)]
        return min(gaps, key=lambda gap: gap.coverage or 0.0)
    long_rv = _root_mean_square(long.present)
    narrow = min((short, long), key=lambda window: window.coverage)
    if long_rv <= 0:
        return probe.unusable(narrow, "zero_dispersion")
    return RawResult.ok(_root_mean_square(short.present) / long_rv, coverage=narrow.coverage,
                        as_of_ms=short.as_of_ms)  # fmt: skip


@factor("vol_volume_rel")
def vol_volume_rel(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`V_vol_rel_4h`：近 `window_h` 小时的每小时均量 ÷ 此前 `base_days` 天的每小时均量，倍数。

    基线不含当前窗口；基线里有值的格少于 `min_base_days × 24` → `short_baseline`。
    格子齐全时等于「近 4h 成交量 ÷ 30 日同长窗口均量」。

    params: `venue`、`market`、`window_h`、`base_days`、`min_base_days`、`min_coverage`。
    """
    probe, min_coverage = Probe("vol_volume_rel", t_ms), params.num("min_coverage")
    window_h = positive_int(params, "window_h")
    hours = positive_int(params, "base_days") * _DAY_H + window_h
    slots = hour_slots(reader, params.text("venue"), params.text("market"), t_ms, hours)
    volumes = pick_values(slots, min_coverage, volume)
    recent = check_window(probe, (slots[-window_h:],), volumes[-window_h:], min_coverage)
    if isinstance(recent, RawResult):
        return recent
    base = [v for v in volumes[:-window_h] if v is not None]
    need = positive_int(params, "min_base_days") * _DAY_H
    if len(base) < need:
        return probe.unusable(recent, "short_baseline", hours=len(base), need=need)
    base_mean = statistics.fmean(base)
    if base_mean <= 0:
        return probe.unusable(recent, "zero_dispersion", hours=len(base))
    return recent.ok(statistics.fmean(recent.present) / base_mean)


@factor("vol_range_compress")
def vol_range_compress(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`V_range_compress`：近 `window_h` 小时（最高 − 最低）÷ ATR，ATR 倍数（越小越压缩）。

    params: `venue`、`market`、`window_h`、`min_coverage`、`atr_tf`、`atr_period`、
    `atr_warmup_bars`。
    """
    probe, min_coverage = Probe("vol_range_compress", t_ms), params.num("min_coverage")
    slots = hour_slots(reader, params.text("venue"), params.text("market"), t_ms,
                       positive_int(params, "window_h"))  # fmt: skip
    highs = check_window(
        probe, (slots,), pick_values(slots, min_coverage, lambda bar: bar.high), min_coverage
    )
    if isinstance(highs, RawResult):
        return highs
    lows = [v for v in pick_values(slots, min_coverage, lambda bar: bar.low) if v is not None]
    atr = _atr(reader, t_ms, params)
    if isinstance(atr, str):
        return probe.unusable(highs, atr, part="atr")
    if atr <= 0:
        return probe.unusable(highs, "zero_dispersion", atr=atr)
    return highs.ok((max(highs.present) - min(lows)) / atr)


def _liq_series(
    reader: AsOf, venues: Sequence[str], start_ms: int, t_ms: int
) -> tuple[Mapping[int, float], ...]:
    """每条强平序列（各所 × 多空）在窗口内的点：分钟末时刻 → 美元。"""
    return tuple(
        {
            point.avail_ms: point.value
            for point in reader.points(f"{side}:{venue}", start_ms, t_ms)
            if point.value is not None
        }
        for venue in venues
        for side in _LIQ_SIDES
    )


def _totals(series: Sequence[Mapping[int, float]], at: Sequence[int]) -> tuple[float, ...]:
    """给定各分钟（全部序列都有点）的多空、各所合计，美元。"""
    return tuple(math.fsum(side[minute] for side in series) for minute in at)


@factor("vol_liq_burst")
def vol_liq_burst(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`V_liq_burst`：近 `window_h` 小时强平额（多空、各所合计）÷ 此前 `base_days` 天小时均值。

    输入是 `liq_long_usd:<venue>` / `liq_short_usd:<venue>` 的 1 分钟点（只含采集完整的分钟，
    真实的 0 也有点）。某一分钟要 `venues` 全部有点才算有值；均值按有值分钟折算成每小时，
    避免停机分钟把均值拉低。基线有值分钟少于 `min_base_days` 天 → `short_baseline`；均值为 0 →
    `zero_dispersion`。各所推送是抽样快照，数值是下限估计。
    分子也折成每小时（÷ `window_h`），只对有值的分钟求和、不放大，所以平常时读数约为 1。

    params: `venues`、`window_h`、`base_days`、`min_base_days`、`min_coverage`。
    """
    probe, window_h = Probe("vol_liq_burst", t_ms), positive_int(params, "window_h")
    split_ms = t_ms - window_h * HOUR_MS
    start_ms = split_ms - positive_int(params, "base_days") * DAY_MS
    series = _liq_series(reader, params.texts("venues"), start_ms, t_ms)
    shared = sorted(set(series[0]).intersection(*series[1:]))
    recent = [at for at in shared if at > split_ms]
    base = [at for at in shared if at <= split_ms]
    expected = window_h * _HOUR_MIN
    coverage = len(recent) / expected
    if not recent or len(recent) < params.num("min_coverage") * expected:
        seen = [[at for at in side if at > split_ms] for side in series]
        return probe.missing(
            "low_coverage" if all(seen) else "no_data",
            coverage=coverage,
            as_of_ms=max((at for side in seen for at in side), default=None),
            minutes=[len(side) for side in seen],
            expected=expected,
        )
    window = Window(_totals(series, recent), coverage, recent[-1])
    need = positive_int(params, "min_base_days") * _DAY_H * _HOUR_MIN
    if len(base) < need:
        return probe.unusable(window, "short_baseline", minutes=len(base), need=need)
    hourly_mean = statistics.fmean(_totals(series, base)) * _HOUR_MIN
    if hourly_mean <= 0:
        return probe.unusable(window, "zero_dispersion", minutes=len(base))
    return window.ok(math.fsum(window.present) / window_h / hourly_mean)
