"""期权族 `O_` 的因子函数（P4 规格 3.3）。

`opt.*` 序列由记录器每 300 秒写一次，没有任何历史可回补（C 级）：上线头几周大多是 `short_baseline`，
这是预期行为。最新一个点早于 `max_age_min` → `stale_input`。
"""

from __future__ import annotations

import math
import statistics
from itertools import pairwise, starmap

from quant.asof import AsOf
from quant.factors._hour_grid import (
    Probe,
    check_window,
    close_price,
    log_return,
    pick_values,
    positive_int,
    read_grid_point,
)
from quant.factors._two_ends import (
    PCT,
    duration_ms,
    latest_result,
    metric_ends,
    price_and_atr,
    reading_at,
)
from quant.factors.declare import factor
from quant.factors.params import Params
from quant.factors.spec import RawResult
from quant.factors.windows import hour_slots
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS

__all__ = [
    "dvol_change",
    "flip_dist_atr",
    "gex_norm",
    "option_booster",
    "option_point",
    "rv_iv_ratio",
]


@factor("option_booster")
def option_booster(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`O_dvol_pct`：原样读 P2 助推因子在 t 这一格的输出（DVOL 近 1 年分位），0–100。

    params: `metric` 序列名（`p2.booster.O_dvol_pct`）。
    """
    return read_grid_point(Probe("option_booster", t_ms), reader, params.text("metric"))


@factor("option_point")
def option_point(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`O_maxpain_pull` / `O_skew_25d_7d` / `O_pc_ratio_oi`：某条期权派生量的最新值，单位同该序列。

    `O_maxpain_pull` 在 168 小时内没有交割时记录器不写点，这里自然得到 `stale_input` / `no_data`。

    params: `metric`、`max_age_min`。
    """
    max_age_ms = duration_ms(params, "max_age_min", MINUTE_MS)
    return latest_result(Probe("option_point", t_ms), reader, params.text("metric"), max_age_ms)


@factor("dvol_change")
def dvol_change(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`O_dvol_chg_24h`：DVOL 相对 `change_h` 小时前的变化，指数点（不是百分比）。

    两端都取该时刻之前 `max_age_min` 内的最新点。

    params: `metric`（dvol）、`change_h`、`max_age_min`。
    """
    span_ms = duration_ms(params, "change_h", HOUR_MS)
    max_age_ms = duration_ms(params, "max_age_min", MINUTE_MS)
    probe = Probe("dvol_change", t_ms)
    ends = metric_ends(probe, reader, params.text("metric"), span_ms, max_age_ms)
    if isinstance(ends, RawResult):
        return ends
    return RawResult.ok(ends.now.value - ends.past.value, coverage=1.0,
                        as_of_ms=ends.now.avail_ms)  # fmt: skip


@factor("rv_iv_ratio")
def rv_iv_ratio(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`O_rv_iv`：近 `rv_h` 小时已实现波动 ÷ 当前 DVOL，比值（< 1 表示隐含波动更贵）。

    已实现波动 = 1h 对数收益的均方根（均值按 0 计）× √`annual_hours` × 100，年化 %，与 DVOL 同单位。

    params: `venue`、`market`、`rv_h`、`annual_hours`、`metric`（dvol）、`max_age_min`、
    `min_coverage`。
    """
    probe = Probe("rv_iv_ratio", t_ms)
    hours, min_coverage = positive_int(params, "rv_h"), params.num("min_coverage")
    # 多取一格：rv_h 个收益需要 rv_h + 1 个收盘价。
    slots = hour_slots(reader, params.text("venue"), params.text("market"), t_ms, hours + 1)
    returns = tuple(starmap(log_return, pairwise(pick_values(slots, min_coverage, close_price))))
    window = check_window(probe, [slots[1:]], returns, min_coverage)
    if isinstance(window, RawResult):
        return window
    metric = params.text("metric")
    implied = reading_at(reader, metric, t_ms, duration_ms(params, "max_age_min", MINUTE_MS))
    if isinstance(implied, str):
        return probe.missing(implied, metric=metric)
    if implied.value <= 0:
        return probe.unusable(window, "zero_dispersion", metric=metric)
    variance = math.fsum(r * r for r in window.present) / len(window.present)
    realized = math.sqrt(variance * params.num("annual_hours")) * PCT
    return RawResult.ok(realized / implied.value, coverage=window.coverage,
                        as_of_ms=max(window.as_of_ms, implied.avail_ms))  # fmt: skip


@factor("flip_dist_atr")
def flip_dist_atr(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`O_flip_dist_atr`：（现价 − Gamma 翻转价）÷ ATR，ATR 倍数（正为在翻转价上方）。

    params: `metric`（opt.gamma_flip）、`max_age_min`、`venue`、`market`、`atr_tf`、`atr_period`、
    `atr_warmup_bars`。
    """
    probe = Probe("flip_dist_atr", t_ms)
    metric = params.text("metric")
    flip = reading_at(reader, metric, t_ms, duration_ms(params, "max_age_min", MINUTE_MS))
    if isinstance(flip, str):
        return probe.missing(flip, metric=metric)
    priced = price_and_atr(probe, reader, params)
    if isinstance(priced, RawResult):
        return priced
    price, atr = priced
    return RawResult.ok((price - flip.value) / atr, coverage=1.0, as_of_ms=t_ms)


@factor("gex_norm")
def gex_norm(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`O_gex_norm`：当前净 GEX ÷ 近 `base_days` 天 |GEX| 的中位数，带符号的倍数。

    基线按小时抽样：`(t − base_days, t]` 内每个整点之前一小时里的最后一个点，不受记录密度影响。
    有点的小时少于 `min_base_days × 24` → `short_baseline`；中位数为 0 → `zero_dispersion`。

    params: `metric`（opt.gex_usd）、`max_age_min`、`base_days`、`min_base_days`。
    """
    probe = Probe("gex_norm", t_ms)
    metric = params.text("metric")
    now = reading_at(reader, metric, t_ms, duration_ms(params, "max_age_min", MINUTE_MS))
    if isinstance(now, str):
        return probe.missing(now, metric=metric)
    window_ms = duration_ms(params, "base_days", DAY_MS)
    start_ms = t_ms - window_ms
    # 点按可得时刻升序：同一小时里后来的覆盖先来的，留下的就是该小时最后一个点。
    hourly = {
        (p.avail_ms - start_ms - 1) // HOUR_MS: abs(p.value)
        for p in reader.points(metric, start_ms, t_ms) if p.value is not None
    }  # fmt: skip
    coverage = len(hourly) * HOUR_MS / window_ms
    if len(hourly) * HOUR_MS < duration_ms(params, "min_base_days", DAY_MS):
        return probe.missing("short_baseline", coverage=coverage, as_of_ms=now.avail_ms,
                             hours=len(hourly))  # fmt: skip
    typical = statistics.median(hourly.values())
    if typical <= 0:
        return probe.missing("zero_dispersion", coverage=coverage, as_of_ms=now.avail_ms)
    return RawResult.ok(now.value / typical, coverage=coverage, as_of_ms=now.avail_ms)
