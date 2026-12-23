"""结构族 `S_` 的因子函数（P4 规格 3.3）。

`p2.*` 序列来自 P2 结构引擎（线上 `structure_feed`、长历史长回放），这里只当普通序列读，
**不重写第二份箱体 / 破位 / 拐点逻辑**。整点序列一律用 `windows.grid_point`，缺格就是缺。
"""

from __future__ import annotations

import math

from quant.asof import AsOf
from quant.factors._hour_grid import Probe, positive_int, read_grid_point, timeframe
from quant.factors._naked import covered_share, naked_pocs, recent_periods
from quant.factors._profile import build_profile, poc_bin, value_area
from quant.factors._two_ends import (
    PCT,
    duration_ms,
    price_and_atr,
    price_ends,
    price_reading,
)
from quant.factors.declare import factor
from quant.factors.params import Params
from quant.factors.spec import RawResult
from quant.factors.windows import grid_point
from quant.series import HOUR_MS, TF_MS, bucket_open

__all__ = [
    "ma_distance",
    "momentum_atr",
    "naked_poc_pull",
    "structure_category",
    "structure_point",
    "value_area_pos",
]


@factor("ma_distance")
def ma_distance(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`S_ma55_dist`：现价相对日线均线的偏离，%；口径同 `market.ma55_dist_pct`。

    均线 = t 之前最近 `period` 根**已收盘**日线收盘价的简单均值（UTC 日线，不含当天未收盘的那根）；
    根数不足或中间有缺口 → `low_coverage`；缺最后一根已收盘日线 → `stale_input`。

    params: `venue`、`market`、`tf`、`period`。
    """
    probe = Probe("ma_distance", t_ms)
    venue, market = params.text("venue"), params.text("market")
    tf, period = timeframe(params, "tf"), positive_int(params, "period")
    end_ms = bucket_open(t_ms, tf)
    bars = reader.bars(venue, market, tf, end_ms - period * TF_MS[tf], end_ms)
    if not bars or bars[-1].close_ms != end_ms:
        return probe.missing("stale_input" if bars else "no_data", tf=tf)
    if len(bars) < period:
        return probe.missing("low_coverage", coverage=len(bars) / period, as_of_ms=end_ms, tf=tf)
    price = price_reading(reader, venue, market, t_ms)
    if isinstance(price, str):
        return probe.missing(price, series=f"{venue}:{market}")
    average = math.fsum(bar.close for bar in bars) / period
    if average <= 0:
        return probe.missing("zero_dispersion", coverage=1.0, as_of_ms=t_ms)
    return RawResult.ok((price.value / average - 1) * PCT, coverage=1.0, as_of_ms=t_ms)


@factor("momentum_atr")
def momentum_atr(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`S_mom_24h` / `S_mom_7d`：波动调整后的动量，近似 z 值刻度。

    `ln(现价 ÷ window_h 小时前的价格) ÷（ATR ÷ 现价 × √(window_h ÷ ATR 周期小时数)）`：
    24h 用 1H ATR 即 √24，7 日用 4H ATR 即 √42。两端价格都用 `windows.price_at`。

    params: `venue`、`market`、`window_h`、`atr_tf`、`atr_period`、`atr_warmup_bars`。
    """
    probe = Probe("momentum_atr", t_ms)
    span_ms = duration_ms(params, "window_h", HOUR_MS)
    ends = price_ends(probe, reader, params.text("venue"), params.text("market"), span_ms)
    if isinstance(ends, RawResult):
        return ends
    priced = price_and_atr(probe, reader, params)
    if isinstance(priced, RawResult):
        return priced
    price, atr = priced
    expected = atr / price * math.sqrt(span_ms / TF_MS[timeframe(params, "atr_tf")])
    return RawResult.ok(math.log(price / ends.past.value) / expected, coverage=1.0, as_of_ms=t_ms)


@factor("value_area_pos")
def value_area_pos(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`S_va_pos`：现价相对**上一个完整 UTC 周**价值区的位置：`above` / `inside` / `below`。

    成交量分布用 `tf` 周期的条近似：每根条的成交量在 [low, high] 上均匀摊到 `bin_usd` 宽的格子；
    价值区 = 从 POC 向两侧扩到占总量 `value_area_pct`%。页面的 structure 块用 1 分钟条，
    所以两者数值会有小差异（`parity="proxy"`）。该周的条覆盖度低于 `min_coverage` → `low_coverage`。
    现价等于边界算 `inside`。

    params: `venue`、`market`、`tf`、`bin_usd`、`value_area_pct`、`min_coverage`。
    """
    probe = Probe("value_area_pos", t_ms)
    venue, market = params.text("venue"), params.text("market")
    price = price_reading(reader, venue, market, t_ms)
    if isinstance(price, str):
        return probe.missing(price, series=f"{venue}:{market}")
    tf, bin_usd = timeframe(params, "tf"), params.num("bin_usd")
    (week,) = recent_periods(t_ms, "1w", 1, bin_usd)
    bars = reader.bars(venue, market, tf, week.start_ms, week.end_ms)
    coverage = covered_share(bars, week.start_ms, week.end_ms, tf)
    if coverage < params.num("min_coverage"):
        return probe.missing("low_coverage", coverage=coverage, as_of_ms=t_ms, bars=len(bars))
    hist = build_profile(bars, bin_usd)
    if not hist:
        return probe.missing("zero_dispersion", coverage=coverage, as_of_ms=t_ms, bars=len(bars))
    low, high = value_area(hist, poc_bin(hist), params.num("value_area_pct"))
    where = "inside"
    if price.value > (high + 1) * bin_usd:
        where = "above"
    elif price.value < low * bin_usd:
        where = "below"
    return RawResult.category(where, coverage=coverage, as_of_ms=t_ms)


@factor("naked_poc_pull")
def naked_poc_pull(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`S_naked_poc_pull`：最近的裸 POC 对现价的吸引，[-1, 1]（正为在上方）。

    `d = (POC − 现价) ÷ ATR`，`raw = sign(d) × max(0, 1 − |d| ÷ reach_atr)`。
    候选：回看 `lookback_days` 个完整 UTC 日与 `lookback_weeks` 个完整 UTC 周各自的 POC
    （分布算法同 `value_area_pos`，格宽分别为 `day_bin_usd` / `week_bin_usd`），成形之后价格
    （其后所有条的 [low, high]）没有再碰到过的才算「裸」；取 |d| 最小的一个。
    「碰到」按价格档算：`[low, high]` 与 `[POC, POC + 格宽)` 相交（同页面的 structure 块）。
    **一个裸 POC 都没有** → 吸引为 0 是真实读数，返回 `raw=0.0`；覆盖度不足 → `low_coverage`：
    整个回看窗口（最早一个周期起到 t）要达到 `min_coverage`，否则「没有裸 POC」可能只是没数据；
    窗口够而某个周期自身不够的，那个周期不当候选。

    params: `venue`、`market`、`tf`、`lookback_days`、`lookback_weeks`、`day_bin_usd`、
    `week_bin_usd`、`reach_atr`、`min_coverage`、`atr_tf`、`atr_period`、`atr_warmup_bars`。
    """
    probe = Probe("naked_poc_pull", t_ms)
    priced = price_and_atr(probe, reader, params)
    if isinstance(priced, RawResult):
        return priced
    price, atr = priced
    tf, min_coverage = timeframe(params, "tf"), params.num("min_coverage")
    periods = (
        *recent_periods(t_ms, "1d", params.integer("lookback_days"), params.num("day_bin_usd")),
        *recent_periods(t_ms, "1w", params.integer("lookback_weeks"), params.num("week_bin_usd")),
    )
    start_ms = min((period.start_ms for period in periods), default=t_ms - TF_MS[tf])
    bars = reader.bars(params.text("venue"), params.text("market"), tf, start_ms, t_ms)
    coverage = covered_share(bars, start_ms, t_ms, tf)
    if coverage < min_coverage:
        return probe.missing("low_coverage", coverage=coverage, as_of_ms=t_ms, bars=len(bars))
    distances = [(poc - price) / atr for poc in naked_pocs(bars, periods, tf, min_coverage)]
    nearest = min(distances, key=abs, default=math.inf)
    pull = max(0.0, 1 - abs(nearest) / params.num("reach_atr"))
    return RawResult.ok(math.copysign(pull, nearest) if pull else 0.0, coverage=coverage,
                        as_of_ms=t_ms)  # fmt: skip


@factor("structure_point")
def structure_point(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`S_range_pos_4h` / `S_box_age_rel` / `S_pivot_leg` / `S_div_active`：`p2.*` 数值在 t 的值。

    没有箱体时 P2 不写 `p2.range4h.pos_pct` / `age_rel`，结果是 `no_data` / `stale_input`，不是 0。

    params: `metric`。
    """
    return read_grid_point(Probe("structure_point", t_ms), reader, params.text("metric"))


@factor("structure_category")
def structure_category(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`S_breakout_state` / `S_wave_phase`：某条 `p2.*` 类别序列在 t 的取值（`Point.text`）。

    取值集合见 `metrics.BREAKOUT_STATES` / `metrics.WAVE_PHASES`，与规则文件的 `categories` 一致。

    params: `metric`。
    """
    probe, metric = Probe("structure_category", t_ms), params.text("metric")
    point = grid_point(reader, metric, t_ms)
    if isinstance(point, str) or point.text is None:
        return probe.missing(point if isinstance(point, str) else "no_data", metric=metric)
    return RawResult.category(point.text, coverage=1.0, as_of_ms=point.avail_ms)
