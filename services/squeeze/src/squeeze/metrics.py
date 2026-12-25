"""派生指标：把采集器给的原始行情加工成评分输入（纯函数，不碰网络与时钟）。

口径（自定基线）：
- OI 变化：以 OI 历史最后一个采样点为「现在」，与 N 小时前最近的采样点比较；
  找不到相差 1 小时以内的参考点则为 None。
- 7 日回撤：现价相对峰值的跌幅，恒 ≤ 0。峰值 = 最近 7 根已收盘日线的最高价、
  最后一根日线收盘之后的已收盘 4h K 线最高价、现价，三者取大。
  并入 4h K 线是因为已收盘日线不含当日盘中高点，否则当日冲高回落的回撤会被算成 0；
  仍看不到的只剩「当前这根未收盘 4h K 线」内部的高点（最多滞后 4 小时）。
- 30 日最大 3 日涨幅：最近 30 根已收盘日线里，任意连续 3 根「首根开盘 → 末根收盘」涨幅的最大值。
- 4h 涨跌：现价相对 4 小时前价格。参考价优先用留存的真实价（见 `squeeze.past_prices`）；没有时取
  「覆盖 4 小时前那一刻」的已收盘 4h K 线，按该根的开盘 → 收盘线性插值估算（通常是最后一根；一轮扫描
  跨过 4h 整点时是倒数第二根）。K 线内部有急拉急跌时插值会差几个点——该值只用于展示，不参与评分。

输出一律四舍五入到展示精度，评分用的就是这些值：榜单上看到的数字能复算出分数。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from squeeze.domain import DeepRow, Kline, MarketRow, OiPoint

HOUR_MS: Final = 3_600_000
USD_PER_M: Final = 1_000_000.0
_KLINE_4H_MS: Final = 4 * HOUR_MS
_DAY_MS: Final = 24 * HOUR_MS
_OI_TOLERANCE_MS: Final = HOUR_MS  # OI 历史是 1h 粒度：参考点最多偏离一个采样间隔
_DD_DAYS: Final = 7
_GENE_DAYS: Final = 30
_GENE_SPAN: Final = 3
_PCT_DIGITS: Final = 2
_RATIO_DIGITS: Final = 4
_FUNDING_DIGITS: Final = 6


@dataclass(frozen=True, slots=True)
class Metrics:
    """一个合约的派生指标；None 表示输入缺失、算不出来。"""

    chg_4h_pct: float | None
    oi_m: float | None
    oi_vol_ratio: float | None
    doi_24h_pct: float | None
    doi_48h_pct: float | None
    funding_pct: float | None
    basis_pct: float | None
    ls_div: float | None
    dd_7d_pct: float | None
    max_3d_30d_pct: float | None


def _pct(now: float, ref: float) -> float:
    return round((now / ref - 1) * 100, _PCT_DIGITS)


def oi_change_pct(oi_hist: Sequence[OiPoint], hours: int) -> float | None:
    """OI 在过去 `hours` 小时的变化，百分数。"""
    if not oi_hist:
        return None
    latest = oi_hist[-1]
    target_ms = latest.ts_ms - hours * HOUR_MS
    ref = min(oi_hist, key=lambda p: abs(p.ts_ms - target_ms))
    if abs(ref.ts_ms - target_ms) > _OI_TOLERANCE_MS or ref.oi_usd <= 0:
        return None
    return _pct(latest.oi_usd, ref.oi_usd)


def basis_pct(mark_price: float | None, index_price: float | None) -> float | None:
    """基差 = 标记价 ÷ 指数价 − 1，百分数。"""
    if mark_price is None or index_price is None or index_price <= 0:
        return None
    return round((mark_price / index_price - 1) * 100, _RATIO_DIGITS)


def drawdown_7d_pct(
    price: float, klines_1d: Sequence[Kline], *, klines_4h: Sequence[Kline] = ()
) -> float | None:
    """近 7 日自高点回撤，百分数（≤ 0）；日线不足 7 根为 None。

    `klines_4h` 里开盘不早于最后一根日线收盘的那些，用来补上当日（未收盘日线）的盘中高点。
    """
    if len(klines_1d) < _DD_DAYS:
        return None
    today_open_ms = klines_1d[-1].open_ms + _DAY_MS
    intraday = (k.high for k in klines_4h if k.open_ms >= today_open_ms)
    peak = max(price, *(k.high for k in klines_1d[-_DD_DAYS:]), *intraday)
    return _pct(price, peak) if peak > 0 else None


def max_3d_gain_30d_pct(klines_1d: Sequence[Kline]) -> float | None:
    """近 30 日内最大的 3 日涨幅，百分数；日线不足 3 根为 None。"""
    recent = klines_1d[-_GENE_DAYS:]
    gains = [
        _pct(recent[i + _GENE_SPAN - 1].close, recent[i].open)
        for i in range(len(recent) - _GENE_SPAN + 1)
        if recent[i].open > 0
    ]
    return max(gains) if gains else None


def chg_4h_pct(
    price: float, klines_4h: Sequence[Kline], now_ms: int, *, past_price: float | None = None
) -> float | None:
    """现价相对 4 小时前的涨跌，百分数。

    有 `past_price`（4 小时前的真实价）就用它，否则按 K 线估算；也没有哪根已收盘 4h K 线覆盖
    「4 小时前」时为 None。
    """
    if past_price is not None and past_price > 0:
        return _pct(price, past_price)
    target_ms = now_ms - _KLINE_4H_MS
    covering = next(
        (k for k in reversed(klines_4h) if 0 <= target_ms - k.open_ms < _KLINE_4H_MS), None
    )
    if covering is None:
        return None
    offset_ms = target_ms - covering.open_ms
    ref = covering.open + (covering.close - covering.open) * offset_ms / _KLINE_4H_MS
    return _pct(price, ref) if ref > 0 else None


def _oi_usd(deep: DeepRow) -> float | None:
    if deep.oi_usd is not None:
        return deep.oi_usd
    return deep.oi_hist[-1].oi_usd if deep.oi_hist else None


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator, _RATIO_DIGITS)


def compute_metrics(
    market: MarketRow, deep: DeepRow, now_ms: int, *, past_price: float | None = None
) -> Metrics:
    """由粗筛行与深扫行算出全部派生指标；`past_price` 是 4 小时前的真实价，没有为 None。"""
    oi_usd = _oi_usd(deep)
    funding = market.funding_pct
    return Metrics(
        chg_4h_pct=chg_4h_pct(market.price, deep.klines_4h, now_ms, past_price=past_price),
        oi_m=None if oi_usd is None else round(oi_usd / USD_PER_M, _RATIO_DIGITS),
        oi_vol_ratio=_ratio(oi_usd, market.vol_24h_usd),
        doi_24h_pct=oi_change_pct(deep.oi_hist, 24),
        doi_48h_pct=oi_change_pct(deep.oi_hist, 48),
        funding_pct=None if funding is None else round(funding, _FUNDING_DIGITS),
        basis_pct=basis_pct(market.mark_price, market.index_price),
        ls_div=_ratio(deep.top_ls, deep.glb_ls),
        dd_7d_pct=drawdown_7d_pct(market.price, deep.klines_1d, klines_4h=deep.klines_4h),
        max_3d_30d_pct=max_3d_gain_30d_pct(deep.klines_1d),
    )
