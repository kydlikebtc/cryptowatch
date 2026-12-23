"""资金流族 `F_` 的因子函数（P4 规格 3.3）。

共同口径：
- 主动净买量 = `Bar.buy_base − Bar.sell_base`，BTC；窗口右端恒为 t，按小时格取数
  （`windows.hour_slots`），格子缺条、缺买卖量或 `coverage` 低于 `min_coverage` 都算缺；
- 窗口内有值的格占比就是 `RawResult.coverage`，低于 `min_coverage` → `low_coverage`；
  采用的窗口只对现存的格求和，**不按比例放大**；
- 当前窗口里必需的任何一路输入一根条都没有 → `no_data`；
- z 值一律用总体标准差；离散度为 0 → `zero_dispersion`，不返回 0。

窗口、覆盖度与 z 的实现在 `_hour_grid`，与 `vol` 共用。
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from typing import Final

from quant.asof import AsOf
from quant.factors._hour_grid import (
    Probe,
    Values,
    Window,
    buy_volume,
    check_window,
    close_price,
    log_return,
    net_flow,
    open_price,
    pick_values,
    positive_int,
    read_grid_point,
    rolling_sums,
    sell_volume,
    tf_slots,
    timeframe,
    volume,
    zscore,
)
from quant.factors.declare import factor
from quant.factors.params import Params
from quant.factors.spec import RawResult
from quant.factors.windows import hour_slots
from quant.rules import RulesError
from quant.series import MINUTE_MS, TF_MS, Bar

__all__ = [
    "flow_booster",
    "flow_cb_premium",
    "flow_cvd_price_gap",
    "flow_net_sum",
    "flow_net_z",
    "flow_spot_share",
    "flow_taker_ratio",
]

_DAY_H: Final = 24
_PCT: Final = 100.0


def _versus_baseline(
    probe: Probe, params: Params, current: Window, series: Sequence[Values]
) -> tuple[float, ...] | RawResult:
    """各条滚动序列当前值（最后一项）相对各自基线（其余项）的 z，顺序同 `series`。

    多条序列共用同一批基线窗口：只有每条都有值的窗口才进基线。
    """
    rows = [tuple(v for v in row if v is not None) for row in zip(*series, strict=True)]
    *before, latest = rows
    if len(latest) < len(series):  # 窗口覆盖度够，但缺了必需的首格
        return probe.unusable(current, "low_coverage", latest=len(latest), series=len(series))
    base = [row for row in before if len(row) == len(series)]
    need = positive_int(params, "min_base_days") * _DAY_H
    if len(base) < need:
        return probe.unusable(current, "short_baseline", windows=len(base), need=need)
    scores = [zscore(now, past) for now, past in zip(latest, zip(*base, strict=True), strict=True)]
    if any(z is None for z in scores):
        return probe.unusable(current, "zero_dispersion", windows=len(base))
    return tuple(z for z in scores if z is not None)


def _baseline_slots(
    reader: AsOf, t_ms: int, params: Params, window_h: int
) -> tuple[Bar | None, ...]:
    """当前窗口与基线共用的 `base_days + 1` 天小时格（取数范围同 P2 助推因子）。"""
    hours = (positive_int(params, "base_days") + 1) * _DAY_H
    if window_h >= hours:
        raise RulesError(f"window_h 必须小于取数范围 {hours} 小时: {window_h}")
    return hour_slots(reader, params.text("venue"), params.text("market"), t_ms, hours)


@factor("flow_booster")
def flow_booster(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`F_zperp_24h` / `F_zperp_7d` / `F_spot_perp24`：原样读 P2 助推因子在 t 这一格的输出，z 值。

    取可得时刻恰好等于 t 的点（`windows.grid_point`）；那一格没写就是缺，不拿旧值顶替。
    `coverage` 给 1.0。

    params: `metric` 序列名（`p2.booster.*`）。
    """
    return read_grid_point(Probe("flow_booster", t_ms), reader, params.text("metric"))


@factor("flow_net_z")
def flow_net_z(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`F_zspot_24h`：近 `window_h` 小时主动净买量相对基线滚动窗口的 z，z 值。

    算法与 P2 的 `F_zperp_24h` 逐步相同，只换成 `venue` / `market` 指定的序列：
    取 t 之前 `(base_days + 1) × 24` 个小时格；对每个能放下的收尾格算同长度窗口之和
    （有值格占比不足 `min_coverage` 的窗口作废）；当前窗口 = 收尾在 t 的那个，其余为基线；
    `z = (当前 − 基线均值) ÷ 基线总体标准差`。可用基线窗口少于 `min_base_days × 24` →
    `short_baseline`。交叉测试：`F_zspot_24h − F_zperp_24h` 与 P2 的 `F_spot_perp24` 之差 < 1e-9。

    params: `venue`、`market`、`window_h`、`base_days`、`min_base_days`、`min_coverage`。
    """
    probe = Probe("flow_net_z", t_ms)
    window, min_coverage = positive_int(params, "window_h"), params.num("min_coverage")
    slots = _baseline_slots(reader, t_ms, params, window)
    nets = pick_values(slots, min_coverage, net_flow)
    current = check_window(probe, (slots[-window:],), nets[-window:], min_coverage)
    if isinstance(current, RawResult):
        return current
    scores = _versus_baseline(probe, params, current, (rolling_sums(nets, window, min_coverage),))
    return scores if isinstance(scores, RawResult) else current.ok(scores[0])


@factor("flow_net_sum")
def flow_net_sum(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`F_zspot_4h`：近 `window_h` 小时主动净买量之和，BTC（正为净买入）。

    z 由标准化完成（robust_z，同钟点基线），这里只给原始量。

    params: `venue`、`market`、`window_h`、`min_coverage`。
    """
    slots = hour_slots(reader, params.text("venue"), params.text("market"), t_ms,
                       positive_int(params, "window_h"))  # fmt: skip
    min_coverage = params.num("min_coverage")
    nets = pick_values(slots, min_coverage, net_flow)
    window = check_window(Probe("flow_net_sum", t_ms), (slots,), nets, min_coverage)
    return window if isinstance(window, RawResult) else window.ok(math.fsum(window.present))


@factor("flow_taker_ratio")
def flow_taker_ratio(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`F_taker_ratio_4h`：近 `window_h` 小时 主动买量 ÷（主动买量 + 主动卖量），0–1 小数。

    分母为 0 → `zero_dispersion`。

    params: `venue`、`market`、`window_h`、`min_coverage`。
    """
    probe = Probe("flow_taker_ratio", t_ms)
    slots = hour_slots(reader, params.text("venue"), params.text("market"), t_ms,
                       positive_int(params, "window_h"))  # fmt: skip
    min_coverage = params.num("min_coverage")
    buys = pick_values(slots, min_coverage, buy_volume)
    window = check_window(probe, (slots,), buys, min_coverage)
    if isinstance(window, RawResult):
        return window
    # Bar 保证买卖量同时有值或同时缺失，所以两边取到的是同一批格。
    bought = math.fsum(window.present)
    sold = math.fsum(v for v in pick_values(slots, min_coverage, sell_volume) if v is not None)
    if bought + sold <= 0:
        return probe.unusable(window, "zero_dispersion")
    return window.ok(bought / (bought + sold))


@factor("flow_cb_premium")
def flow_cb_premium(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`F_cb_premium`：Coinbase 现货相对币安现货的溢价，%（正为 Coinbase 更贵）。

    把两所 `tf` 周期、收盘在 `(t − window_min, t]` 的条按收盘时刻对齐，逐对算
    `（venue 收盘 ÷ ref_venue 收盘 − 1）× 100`，取中位数。`coverage` = 对齐成功的对数 ÷ 应有对数；
    单边缺条不拿另一时刻的价顶替。

    params: `venue`（coinbase）、`ref_venue`（binance）、`tf`、`window_min`、`min_coverage`。
    """
    tf, window_min = timeframe(params, "tf"), positive_int(params, "window_min")
    expected, rest = divmod(window_min * MINUTE_MS, TF_MS[tf])
    if rest:
        raise RulesError(f"window_min 必须是 {tf} 的整数倍: {window_min}")
    min_coverage = params.num("min_coverage")
    own = tf_slots(reader, params.text("venue"), "spot", tf, t_ms, expected)
    ref = tf_slots(reader, params.text("ref_venue"), "spot", tf, t_ms, expected)
    premiums = tuple(
        None if mine is None or other is None else (mine / other - 1) * _PCT
        for mine, other in zip(
            pick_values(own, min_coverage, close_price),
            pick_values(ref, min_coverage, close_price),
            strict=True,
        )
    )
    window = check_window(Probe("flow_cb_premium", t_ms), (own, ref), premiums, min_coverage)
    if isinstance(window, RawResult):
        return window
    return window.ok(statistics.median(window.present))


@factor("flow_cvd_price_gap")
def flow_cvd_price_gap(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`F_cvd_px_gap`：z(近 24h 永续净买量) − z(近 24h 对数收益)，z 值之差。

    两个 z 用同一套滚动窗口与基线（口径同 `flow_net_z`）；24h 对数收益 =
    `ln(窗口末格收盘 ÷ 窗口首格开盘)`，首末格任一缺失则该窗口作废。
    正值表示买盘比价格走得更强（吸收 / 背离的方向由使用方解读）。
    当前窗口缺末格 → `stale_input`，缺首格 → `low_coverage`。

    params: `venue`、`market`、`window_h`、`base_days`、`min_base_days`、`min_coverage`。
    """
    probe = Probe("flow_cvd_price_gap", t_ms)
    window, min_coverage = positive_int(params, "window_h"), params.num("min_coverage")
    slots = _baseline_slots(reader, t_ms, params, window)
    nets = pick_values(slots, min_coverage, net_flow)
    current = check_window(probe, (slots[-window:],), nets[-window:], min_coverage)
    if isinstance(current, RawResult):
        return current
    opens = pick_values(slots, min_coverage, open_price)
    closes = pick_values(slots, min_coverage, close_price)
    if closes[-1] is None:
        return probe.unusable(current, "stale_input")
    returns = tuple(map(log_return, opens, closes[window - 1 :]))
    sums = rolling_sums(nets, window, min_coverage)
    scores = _versus_baseline(probe, params, current, (sums, returns))
    return scores if isinstance(scores, RawResult) else current.ok(scores[0] - scores[1])


@factor("flow_spot_share")
def flow_spot_share(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`F_spot_share_24h`：现货成交量 ÷（现货 + 永续），近 `window_h` 小时，0–1 小数。

    只累加现货与永续**都有条**的小时格，免得一边缺数据把占比带偏；`coverage` = 这样的格占比。

    params: `venue`、`window_h`、`min_coverage`。
    """
    probe, venue = Probe("flow_spot_share", t_ms), params.text("venue")
    hours, min_coverage = positive_int(params, "window_h"), params.num("min_coverage")
    spot = hour_slots(reader, venue, "spot", t_ms, hours)
    perp = hour_slots(reader, venue, "perp", t_ms, hours)
    pairs = tuple(
        zip(
            pick_values(spot, min_coverage, volume),
            pick_values(perp, min_coverage, volume),
            strict=True,
        )
    )
    spot_vols = tuple(mine if other is not None else None for mine, other in pairs)
    window = check_window(probe, (spot, perp), spot_vols, min_coverage)
    if isinstance(window, RawResult):
        return window
    spot_total = math.fsum(window.present)
    perp_total = math.fsum(o for mine, o in pairs if mine is not None and o is not None)
    if spot_total + perp_total <= 0:
        return probe.unusable(window, "zero_dispersion")
    return window.ok(spot_total / (spot_total + perp_total))
