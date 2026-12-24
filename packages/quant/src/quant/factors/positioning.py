"""持仓与杠杆族 `P_` 的因子函数（P4 规格 3.3）。

共同口径：
- OI 类因子只用 `oi_venue` 一所（默认 bybit），线上与长历史同口径；OI 一律是**单边口径**的 BTC；
- 「某时刻的 OI」= 可得时刻在 `(时刻 − tol_min, 时刻]` 内的最新点，超出容差算缺（不往后找）；
- 费率一律是 8 小时等效费率，%。线上是当前预测费率、长历史是已结算费率（`parity="proxy"`）。
- 链上与批次持仓的读数每个整点一个，30 天里一个点都没有时原因是 `not_connected`：这几条序列只有一个
  来源，从来没有过数据就是没接上，和「接上了、这一刻算不出」不是一回事。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Final

from quant.asof import AsOf
from quant.factors._basis import basis_at, basis_stats
from quant.factors._funding import oi_weights, rates_at, venue_names, weighted_rate
from quant.factors._hour_grid import (
    Probe,
    check_window,
    net_flow,
    pick_values,
    positive_int,
    read_grid_point,
)
from quant.factors._two_ends import (
    PCT,
    Ends,
    Reading,
    duration_ms,
    latest_result,
    metric_ends,
    past_missing,
    price_reading,
    reading_at,
    worst_reason,
)
from quant.factors.declare import factor
from quant.factors.params import Params
from quant.factors.spec import RawResult, Reason
from quant.factors.windows import hour_slots, latest_point
from quant.series import HOUR_MS, MINUTE_MS, Bar

__all__ = [
    "basis_change",
    "basis_z",
    "chain_level",
    "chain_net_change",
    "chain_skew",
    "funding_dispersion",
    "funding_weighted",
    "funding_weighted_change",
    "liq_imbalance",
    "lots_skew",
    "ls_ratio",
    "ls_ratio_div",
    "oi_change",
    "oi_px_quadrant",
    "oi_to_volume",
    "trap_net_share",
]

_QUADRANTS: Final[Mapping[tuple[int, int], str]] = MappingProxyType(
    {
        (1, 1): "open_long",
        (-1, -1): "close_long",
        (-1, 1): "open_short",
        (1, -1): "close_short",
    }
)
"""（价格方向, OI 方向）→ 归因，与 P1 的逐小时归因同一张表。"""


def _newest(*groups: Mapping[str, Reading] | None) -> int:
    """用到的读数里最新一项的可得时刻。"""
    return max(item.avail_ms for group in groups if group for item in group.values())


def _oi_ends(probe: Probe, reader: AsOf, params: Params, span_ms: int) -> Ends | RawResult:
    metric = f"oi_base:{params.text('oi_venue')}"
    return metric_ends(probe, reader, metric, span_ms, duration_ms(params, "tol_min", MINUTE_MS))


def _sign(value: float) -> int:
    return (value > 0) - (value < 0)


def _quadrant(d_oi: float, d_px: float, cvd: float) -> str:
    """价格没动、或 CVD 与价格方向相反 → `unknown`；CVD 恰好为 0 不算相反（同 P1）。"""
    px_dir = _sign(d_px)
    if px_dir == 0 or _sign(cvd) == -px_dir:
        return "unknown"
    return _QUADRANTS[(px_dir, _sign(d_oi))]


def _turnover(bar: Bar) -> float:
    return bar.vol_base * bar.close


def _by_minute(reader: AsOf, metric: str, t_ms: int, window_ms: int) -> dict[int, float]:
    """分钟末 → 强平额，美元。"""
    points = reader.points(metric, t_ms - window_ms, t_ms)
    return {p.avail_ms: p.value for p in points if p.value is not None}


def _liq_reason(reader: AsOf, venues: Sequence[str], t_ms: int, window_ms: int) -> Reason:
    """窗口里一个点都没有：分清是采集断了（以前有过）还是从来没有。"""
    names = [f"liq_{side}_usd:{venue}" for venue in venues for side in ("long", "short")]
    found = [latest_point(reader, name, t_ms, window_ms) for name in names]
    return worst_reason(item for item in found if isinstance(item, str))


def _connected(result: RawResult) -> RawResult:
    """链上读数专用：一个点都没有过，说明来源没接上，不是「暂时没数据」。"""
    return RawResult.missing("not_connected") if result.reason == "no_data" else result


def _chain_gap(found: Iterable[Reading | Reason]) -> Reason:
    """几条链上读数凑不齐时的原因；只要有一条来过数，来源就是接上了的，不能说成没接入。"""
    seen = tuple(found)
    gaps = [item for item in seen if isinstance(item, str)]
    reason = worst_reason(gaps)
    return "not_connected" if reason == "no_data" and len(gaps) == len(seen) else reason


@factor("basis_z")
def basis_z(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_basis_z30`：当前基差相对近 `base_days` 天的 z，z 值；口径同 `derivatives.basis.z30`。

    - 当前基差 = 收盘在 t 的 15m 条：`（perp_market 收盘 ÷ spot_market 收盘 − 1）× 100`；
    - 基线 = `history_metric` 在 `(t − base_days, t]` 内的全部点，均值与**总体**标准差；
    - `coverage` = 有点的小时格数 ÷ 应有小时格数（线上每 5 分钟一个点、长历史每 15 分钟一个，
      按小时格数算覆盖度就与抽样密度无关），低于 `min_coverage` → `low_coverage`；
    - 标准差为 0 → `zero_dispersion`。
    交叉测试：同一组价格下与 P1 的 `basis_info(...).z30` 之差 < 1e-6。

    params: `venue`、`perp_market`（mark）、`spot_market`（spot）、`history_metric`、`base_days`、
    `min_coverage`。
    """
    probe = Probe("basis_z", t_ms)
    current = basis_at(reader, params, t_ms)
    if isinstance(current, str):
        return probe.missing(current)
    stats = basis_stats(probe, reader, params)
    if isinstance(stats, RawResult):
        return stats
    return RawResult.ok((current - stats.mean) / stats.std, coverage=stats.coverage, as_of_ms=t_ms)


@factor("basis_change")
def basis_change(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_basis_chg_4h`：（t 的基差 − `change_h` 小时前的基差）÷ 近 `base_days` 天标准差，z 值刻度。

    两端都取收盘在该时刻的 15m 条；标准差同 `basis_z`。

    params: `basis_z` 的全部参数，加 `change_h`。
    """
    probe = Probe("basis_change", t_ms)
    current = basis_at(reader, params, t_ms)
    if isinstance(current, str):
        return probe.missing(current)
    past = basis_at(reader, params, t_ms - duration_ms(params, "change_h", HOUR_MS))
    if isinstance(past, str):
        return past_missing(probe, t_ms, past=past)
    stats = basis_stats(probe, reader, params)
    if isinstance(stats, RawResult):
        return stats
    return RawResult.ok((current - past) / stats.std, coverage=stats.coverage, as_of_ms=t_ms)


@factor("funding_weighted")
def funding_weighted(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_funding_8h`：各所 8 小时等效费率按 OI 加权平均，%。

    - 每所取 `funding_8h_pct:<venue>` 在 `(t − max_age_h, t]` 内的最新点；没有则该所缺席；
    - 权重 = `oi_base:<venue>` 的最新点（容差 `tol_min`）× `oi_side_factor[venue]`（折成单边口径的
      系数；序列已是单边口径，默认全为 1，留作配置）；对在场的场所重新归一；
    - 在场的场所里**任一所缺 OI**（长历史只有 Bybit 有 OI）→ 这一格改为在场场所等权平均；
    - `coverage` = 在场场所数 ÷ `venues` 总数，低于 `min_coverage` → `low_coverage`。

    params: `venues`、`oi_side_factor`、`max_age_h`、`tol_min`、`min_coverage`。
    """
    probe = Probe("funding_weighted", t_ms)
    rates, reason = rates_at(reader, params, t_ms)
    coverage = len(rates) / len(venue_names(params))
    if not rates:
        return probe.missing(reason, coverage=coverage)
    if coverage < params.num("min_coverage"):
        return probe.missing("low_coverage", coverage=coverage, as_of_ms=_newest(rates),
                             venues=sorted(rates))  # fmt: skip
    weights = oi_weights(reader, params, rates, t_ms)
    return RawResult.ok(weighted_rate(rates, weights), coverage=coverage,
                        as_of_ms=_newest(rates, weights))  # fmt: skip


@factor("funding_weighted_change")
def funding_weighted_change(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_funding_chg_24h`：`funding_weighted` 在 t 与 t − `change_h` 小时的差，百分点。

    两端必须用**同一组场所**与同一种加权方式（取两端都在场的场所），否则差值里混进的是换样本。

    params: `funding_weighted` 的全部参数，加 `change_h`。
    """
    probe = Probe("funding_weighted_change", t_ms)
    past_ms = t_ms - duration_ms(params, "change_h", HOUR_MS)
    rates, reason = rates_at(reader, params, t_ms)
    if not rates:
        return probe.missing(reason, coverage=0.0)
    earlier, _ = rates_at(reader, params, past_ms)
    now = {venue: rate for venue, rate in rates.items() if venue in earlier}
    past = {venue: earlier[venue] for venue in now}
    coverage = len(now) / len(venue_names(params))
    if not now or coverage < params.num("min_coverage"):
        return probe.missing("low_coverage", coverage=coverage, as_of_ms=_newest(rates),
                             now=sorted(rates), past=sorted(earlier))  # fmt: skip
    now_weights = oi_weights(reader, params, now, t_ms)
    past_weights = oi_weights(reader, params, past, past_ms)
    if now_weights is None or past_weights is None:  # 两端必须同一种加权
        now_weights = past_weights = None
    change = weighted_rate(now, now_weights) - weighted_rate(past, past_weights)
    return RawResult.ok(change, coverage=coverage, as_of_ms=_newest(now, now_weights))


@factor("funding_dispersion")
def funding_dispersion(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_funding_disp`：各所 8 小时等效费率的极差（最高 − 最低），百分点。

    在场场所少于 `min_venues` → `low_coverage`。

    params: `venues`、`max_age_h`、`min_venues`。
    """
    probe = Probe("funding_dispersion", t_ms)
    rates, reason = rates_at(reader, params, t_ms)
    coverage = len(rates) / len(venue_names(params))
    if not rates:
        return probe.missing(reason, coverage=coverage)
    if len(rates) < params.integer("min_venues"):
        return probe.missing("low_coverage", coverage=coverage, as_of_ms=_newest(rates),
                             venues=sorted(rates))  # fmt: skip
    values = [rate.value for rate in rates.values()]
    return RawResult.ok(max(values) - min(values), coverage=coverage, as_of_ms=_newest(rates))


@factor("oi_change")
def oi_change(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_oi_chg_4h` / `P_oi_chg_24h`：OI（BTC）相对 `change_h` 小时前的变化率，%。

    params: `oi_venue`、`change_h`、`tol_min`。
    """
    probe = Probe("oi_change", t_ms)
    ends = _oi_ends(probe, reader, params, duration_ms(params, "change_h", HOUR_MS))
    if isinstance(ends, RawResult):
        return ends
    if ends.past.value <= 0:
        return probe.missing("zero_dispersion", coverage=1.0, as_of_ms=ends.now.avail_ms)
    return RawResult.ok((ends.now.value / ends.past.value - 1) * PCT, coverage=1.0,
                        as_of_ms=ends.now.avail_ms)  # fmt: skip


@factor("oi_px_quadrant")
def oi_px_quadrant(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_oi_px_quadrant`：近 `window_h` 小时 价 × OI × CVD 的四象限，类别。

    判定规则同 P1 的逐小时归因（把 P1 的用例抄成夹具对拍，不 import market）：
    价↑OI↑ `open_long`、价↓OI↓ `close_long`、价↓OI↑ `open_short`、价↑OI↓ `close_short`；
    `|ΔOI| < flat_oi_base`、价格不变、或 CVD 方向与价格相反 → `unknown`（有效类别，不是缺数据）。
    ΔOI 恰好为 0 也是 `unknown`（P1 按 |ΔOI| 累加，那里这种小时的贡献本来就是 0）。
    价格方向 = 窗口末格收盘 − 首格开盘；CVD = 窗口内主动净买量之和（要求达到 `min_coverage`）。

    params: `oi_venue`、`px_venue`、`px_market`、`window_h`、`tol_min`、`flat_oi_base`、
    `min_coverage`。
    """
    probe = Probe("oi_px_quadrant", t_ms)
    hours, min_coverage = positive_int(params, "window_h"), params.num("min_coverage")
    slots = hour_slots(reader, params.text("px_venue"), params.text("px_market"), t_ms, hours)
    nets = pick_values(slots, min_coverage, net_flow)
    window = check_window(probe, [slots], nets, min_coverage)
    if isinstance(window, RawResult):
        return window
    first, last = slots[0], slots[-1]
    if first is None or last is None or nets[0] is None or nets[-1] is None:
        return probe.unusable(window, "low_coverage", detail="窗口首格或末格缺失，定不出价格方向")
    ends = _oi_ends(probe, reader, params, hours * HOUR_MS)
    if isinstance(ends, RawResult):
        return ends
    delta = ends.now.value - ends.past.value
    flat = delta == 0 or abs(delta) < params.num("flat_oi_base")
    kind = "unknown" if flat else _quadrant(delta, last.close - first.open, sum(window.present))
    return RawResult.category(kind, coverage=window.coverage,
                              as_of_ms=max(window.as_of_ms, ends.now.avail_ms))  # fmt: skip


@factor("oi_to_volume")
def oi_to_volume(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_oi_to_vol`：OI 美元（OI × 现价）÷ 近 `window_h` 小时成交额，倍数。

    成交额 = Σ 每小时成交量 × 该小时收盘价。

    只和自己的历史分位比，不是全市场水平值（分子分母来自不同场所）。成交额为 0 → `zero_dispersion`。

    params: `oi_venue`、`vol_venue`、`vol_market`、`window_h`、`tol_min`、`min_coverage`。
    """
    probe = Probe("oi_to_volume", t_ms)
    venue, market = params.text("vol_venue"), params.text("vol_market")
    hours, min_coverage = positive_int(params, "window_h"), params.num("min_coverage")
    slots = hour_slots(reader, venue, market, t_ms, hours)
    window = check_window(probe, [slots], pick_values(slots, min_coverage, _turnover), min_coverage)
    if isinstance(window, RawResult):
        return window
    price = price_reading(reader, venue, market, t_ms)
    if isinstance(price, str):
        return probe.missing(price, series=f"{venue}:{market}")
    metric = f"oi_base:{params.text('oi_venue')}"
    oi = reading_at(reader, metric, t_ms, duration_ms(params, "tol_min", MINUTE_MS))
    if isinstance(oi, str):
        return probe.missing(oi, metric=metric)
    turnover = math.fsum(window.present)
    if turnover <= 0:
        return probe.unusable(window, "zero_dispersion")
    return RawResult.ok(oi.value * price.value / turnover, coverage=window.coverage, as_of_ms=t_ms)


@factor("ls_ratio")
def ls_ratio(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_ls_top_pos` / `P_ls_global` / `P_ls_acct`：多空比的最新值，多 ÷ 空（1 为均衡）。

    params: `metric`、`max_age_min`。
    """
    max_age_ms = duration_ms(params, "max_age_min", MINUTE_MS)
    return latest_result(Probe("ls_ratio", t_ms), reader, params.text("metric"), max_age_ms)


@factor("ls_ratio_div")
def ls_ratio_div(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_ls_div`：大户持仓多空比 ÷ 全体账户多空比，倍数（> 1 表示大户比散户更偏多）。

    两个序列都要在 `max_age_min` 内；`as_of_ms` 取较新的一个。

    params: `num_metric`、`den_metric`、`max_age_min`。
    """
    probe = Probe("ls_ratio_div", t_ms)
    max_age_ms = duration_ms(params, "max_age_min", MINUTE_MS)
    num = reading_at(reader, params.text("num_metric"), t_ms, max_age_ms)
    den = reading_at(reader, params.text("den_metric"), t_ms, max_age_ms)
    if isinstance(num, str) or isinstance(den, str):
        return probe.missing(worst_reason(r for r in (num, den) if isinstance(r, str)))
    as_of_ms = max(num.avail_ms, den.avail_ms)
    if den.value <= 0:
        return probe.missing("zero_dispersion", coverage=1.0, as_of_ms=as_of_ms)
    return RawResult.ok(num.value / den.value, coverage=1.0, as_of_ms=as_of_ms)


@factor("liq_imbalance")
def liq_imbalance(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_liq_imb_1h`：近 `window_h` 小时（空头强平额 − 多头强平额）÷ 合计，[-1, 1]。

    正值表示空头被清得更多。某一分钟要 `venues` 全部有点才算有值，`coverage` 按分钟计。
    合计为 0（这一小时确实没有强平）→ `zero_dispersion`，不返回 0。

    params: `venues`、`window_h`、`min_coverage`。
    """
    probe = Probe("liq_imbalance", t_ms)
    window_ms = duration_ms(params, "window_h", HOUR_MS)
    venues = venue_names(params)
    longs = [_by_minute(reader, f"liq_long_usd:{v}", t_ms, window_ms) for v in venues]
    shorts = [_by_minute(reader, f"liq_short_usd:{v}", t_ms, window_ms) for v in venues]
    series = [*longs, *shorts]
    if not any(series):
        return probe.missing(_liq_reason(reader, venues, t_ms, window_ms), coverage=0.0)
    minutes = set.intersection(*(set(values) for values in series))
    coverage = len(minutes) * MINUTE_MS / window_ms
    as_of_ms = max(minutes, default=max(at for values in series for at in values))
    if coverage < params.num("min_coverage"):
        return probe.missing("low_coverage", coverage=coverage, as_of_ms=as_of_ms,
                             points=[len(values) for values in series])  # fmt: skip
    long_usd = math.fsum(values[at] for values in longs for at in minutes)
    short_usd = math.fsum(values[at] for values in shorts for at in minutes)
    total = long_usd + short_usd
    if total <= 0:
        return probe.missing("zero_dispersion", coverage=coverage, as_of_ms=as_of_ms)
    return RawResult.ok((short_usd - long_usd) / total, coverage=coverage, as_of_ms=as_of_ms)


@factor("trap_net_share")
def trap_net_share(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_trap_net`：原样读 `p2.trap.net_share` 在 t 这一格的值，小数（正为被套空单更多）。

    params: `metric`。
    """
    return read_grid_point(Probe("trap_net_share", t_ms), reader, params.text("metric"))


@factor("chain_level")
def chain_level(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_hl_magnet` / `P_hl_coverage`：链上小时读数的最新值，单位随序列（见序列清单）。

    params: `metric`、`max_age_min`。
    """
    max_age_ms = duration_ms(params, "max_age_min", MINUTE_MS)
    probe = Probe("chain_level", t_ms)
    return _connected(latest_result(probe, reader, params.text("metric"), max_age_ms))


@factor("chain_skew")
def chain_skew(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_hl_trap_skew`：（浮亏空头 − 浮亏多头）÷ 两者之和，[-1, 1]，正为被套的空头更多。

    两条序列都要在 `max_age_min` 内；两边都没有浮亏仓位 → `zero_dispersion`。

    params: `long_metric`、`short_metric`、`max_age_min`。
    """
    probe = Probe("chain_skew", t_ms)
    max_age_ms = duration_ms(params, "max_age_min", MINUTE_MS)
    longs = reading_at(reader, params.text("long_metric"), t_ms, max_age_ms)
    shorts = reading_at(reader, params.text("short_metric"), t_ms, max_age_ms)
    if isinstance(longs, str) or isinstance(shorts, str):
        return probe.missing(_chain_gap((longs, shorts)))
    as_of_ms, total = max(longs.avail_ms, shorts.avail_ms), longs.value + shorts.value
    if total <= 0:
        return probe.missing("zero_dispersion", coverage=1.0, as_of_ms=as_of_ms)
    return RawResult.ok((shorts.value - longs.value) / total, coverage=1.0, as_of_ms=as_of_ms)


@factor("chain_net_change")
def chain_net_change(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_hl_smart_chg` / `P_hl_whale_chg`：群体净持仓相对 `change_h` 小时前的变化，BTC。

    净持仓可正可负、会过零，所以用差值不用变化率。

    params: `metric`、`change_h`、`max_age_min`。
    """
    probe = Probe("chain_net_change", t_ms)
    span_ms = duration_ms(params, "change_h", HOUR_MS)
    max_age_ms = duration_ms(params, "max_age_min", MINUTE_MS)
    ends = metric_ends(probe, reader, params.text("metric"), span_ms, max_age_ms)
    if isinstance(ends, RawResult):
        return _connected(ends)
    return RawResult.ok(ends.now.value - ends.past.value, coverage=1.0, as_of_ms=ends.now.avail_ms)


@factor("lots_skew")
def lots_skew(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
    """`P_cex_lots_skew`：中心化交易所在场批次（多 − 空）÷（多 + 空），[-1, 1]。

    各所的多、空数量先分别相加再相除。一所要多空两条都在 `max_age_min` 内才算在场；
    `coverage` = 在场场所数 ÷ `venues` 总数，低于 `min_coverage` → `low_coverage`。
    在场的几所批次都已清空 → `zero_dispersion`。

    params: `venues`、`max_age_min`、`min_coverage`。
    """
    probe, venues = Probe("lots_skew", t_ms), venue_names(params)
    max_age_ms = duration_ms(params, "max_age_min", MINUTE_MS)
    sides: list[tuple[Reading, Reading]] = []
    seen: list[Reading | Reason] = []
    for venue in venues:
        longs = reading_at(reader, f"cex.lots_long_btc:{venue}", t_ms, max_age_ms)
        shorts = reading_at(reader, f"cex.lots_short_btc:{venue}", t_ms, max_age_ms)
        seen += (longs, shorts)
        if not isinstance(longs, str) and not isinstance(shorts, str):
            sides.append((longs, shorts))
    coverage = len(sides) / len(venues)
    if not sides:
        return probe.missing(_chain_gap(seen), coverage=coverage)
    as_of_ms = max(item.avail_ms for pair in sides for item in pair)
    if coverage < params.num("min_coverage"):
        return probe.missing("low_coverage", coverage=coverage, as_of_ms=as_of_ms)
    long_btc = math.fsum(longs.value for longs, _ in sides)
    short_btc = math.fsum(shorts.value for _, shorts in sides)
    if long_btc + short_btc <= 0:
        return probe.missing("zero_dispersion", coverage=coverage, as_of_ms=as_of_ms)
    skew = (long_btc - short_btc) / (long_btc + short_btc)
    return RawResult.ok(skew, coverage=coverage, as_of_ms=as_of_ms)
