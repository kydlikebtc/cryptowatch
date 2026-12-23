"""KPI 条计算器（规格 3.1）：ATR、MA55、Coinbase 溢价、痛点磁吸 → `MarketBlock`。"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise

from pydantic import ValidationError

from common.logging import get_logger
from contract import DataHealth, Ma55Bias, MarketBlock, MaxpainPull, OptionsBlock, OptionsKpi
from market.calc._lookup import PCT, pct_change
from market.calc.types import MarketInputs
from market.domain import BarHtf, SourceHealth
from market.rules.model import KpiRules, MarketRules

__all__ = ["build_market_block", "maxpain_pull", "wilder_atr"]

_log = get_logger(__name__)


def _true_ranges(bars: Sequence[BarHtf]) -> list[float]:
    """从第二根起每根的真实波幅：max(高−低, |高−前收|, |低−前收|)。"""
    return [
        max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close))
        for prev, cur in pairwise(bars)
    ]


def wilder_atr(bars: Sequence[BarHtf], period: int) -> float | None:
    """Wilder ATR：先取前 `period` 个 TR 的均值，之后 `ATR = (ATR×(period−1) + TR) ÷ period`。

    Args:
        bars: 已收盘 K 线，升序。
        period: 周期（规则 `kpi.atr_period`）。

    Returns:
        最后一根 K 线处的 ATR，美元；`bars` 少于 `period + 1` 根时为 None。

    Raises:
        ValueError: `period` 不是正数。
    """
    if period < 1:
        raise ValueError(f"period 必须为正整数: {period}")
    if len(bars) < period + 1:
        return None
    ranges = _true_ranges(bars)
    atr = sum(ranges[:period]) / period
    for true_range in ranges[period:]:
        atr = (atr * (period - 1) + true_range) / period
    return atr


def maxpain_pull(
    price: float | None, atr_4h: float | None, options: OptionsBlock | None, rules: KpiRules
) -> MaxpainPull | None:
    """痛点磁吸 = `dist_atr × decay_w × oi_share`。

    取 `rem_h ≤ rules.maxpain_window_h` 且有 `max_pain` 的交割日里 `oi_btc` 最大的一个
    （并列取最近的交割日）；
    `dist_atr = (mp_px − price) ÷ atr_4h`，`decay_w = clamp(1 − rem_h ÷ maxpain_window_h, 0, 1)`。
    任一输入缺失、`atr_4h ≤ 0` 或没有符合条件的交割日时为 None；算出的值超出契约范围
    （规则把窗口配得比契约允许的 168h 还宽）时记告警并返回 None。
    """
    if price is None or atr_4h is None or atr_4h <= 0 or options is None:
        return None
    window_h = rules.maxpain_window_h
    eligible = [
        (expiry, expiry.max_pain)
        for expiry in options.expiries
        if expiry.rem_h <= window_h and expiry.max_pain is not None
    ]
    if not eligible:
        return None
    # expiries 按日期升序，max 在并列时保留最先出现的一个，即最近的交割日。
    chosen, mp_px = max(eligible, key=lambda pair: pair[0].oi_btc)
    dist_atr = (mp_px - price) / atr_4h
    decay_w = min(max(1.0 - chosen.rem_h / window_h, 0.0), 1.0)
    try:
        return MaxpainPull(
            pull=dist_atr * decay_w * chosen.oi_share,
            mp_px=mp_px,
            rem_h=chosen.rem_h,
            expiry=chosen.expiry,
            oi_share=chosen.oi_share,
            dist_atr=dist_atr,
            decay_w=decay_w,
        )
    except ValidationError as exc:
        _log.warning("maxpain_pull_out_of_contract", expiry=chosen.expiry, rem_h=chosen.rem_h,
                     window_h=window_h, error_count=exc.error_count())  # fmt: skip
        return None


def _moving_average(bars: Sequence[BarHtf], period: int) -> float | None:
    """最近 `period` 根收盘价的均值；根数不足为 None。"""
    if len(bars) < period:
        return None
    return sum(bar.close for bar in bars[-period:]) / period


def _options_kpi(options: OptionsBlock | None) -> OptionsKpi:
    if options is None:
        return OptionsKpi(dvol=None, skew_25d_7d=None, pc_ratio_oi=None, gex_m=None,
                          gamma_flip=None)  # fmt: skip
    return OptionsKpi(
        dvol=options.dvol,
        skew_25d_7d=options.skew_25d_7d,
        pc_ratio_oi=options.pc_ratio_oi,
        gex_m=options.gex_total_m,
        gamma_flip=options.gamma_flip,
    )


def _data_health(health: Sequence[SourceHealth]) -> tuple[DataHealth, ...]:
    return tuple(
        DataHealth(
            source=h.source,
            ok=h.ok,
            last_ok_ms=h.last_ok_ms,
            latency_ms=h.latency_ms,
            error=h.error,
        )
        for h in health
    )


def _premium(
    spot_coinbase: float | None, spot_binance: float | None
) -> tuple[float | None, float | None]:
    """Coinbase 溢价的 (美元, 百分数)；缺任一价格或币安价 ≤ 0 时两项都为 None。"""
    if spot_coinbase is None or spot_binance is None or spot_binance <= 0:
        return None, None
    usd = spot_coinbase - spot_binance
    return usd, usd / spot_binance * PCT


def build_market_block(inputs: MarketInputs, rules: MarketRules) -> MarketBlock:
    """组装 market 块。

    - `change_24h_pct = (price ÷ price_24h_ago − 1) × 100`。
    - `atr_1h` / `atr_4h` = `wilder_atr(bars_1h / bars_4h, kpi.atr_period)`。
    - `ma55_daily` = 最近 `kpi.ma_period` 根日线收盘价均值；`ma55_bias`：price ≥ 均线为 long_only。
    - `cb_premium_usd = spot_coinbase − spot_binance`，`cb_premium_pct` 相对币安现货价。
    - `options_kpi` 取自 `inputs.options`（None 时五项全 null）；`maxpain_pull` 见同名函数。
    - `data_health` 由 `inputs.health` 逐项转换，顺序不变。
    """
    kpi = rules.kpi
    price = inputs.price
    atr_1h = wilder_atr(inputs.bars_1h, kpi.atr_period)
    atr_4h = wilder_atr(inputs.bars_4h, kpi.atr_period)
    ma = _moving_average(inputs.bars_1d, kpi.ma_period)
    ma_dist = pct_change(price, ma) if price is not None and ma is not None else None
    bias: Ma55Bias | None = None
    if price is not None and ma is not None:
        bias = "long_only" if price >= ma else "short_only"
    change = None
    if price is not None and inputs.price_24h_ago is not None:
        change = pct_change(price, inputs.price_24h_ago)
    premium_usd, premium_pct = _premium(inputs.spot_coinbase, inputs.spot_binance)
    _log.debug("market_block_built", symbol=inputs.symbol, has_price=price is not None,
               bars_1h=len(inputs.bars_1h), bars_4h=len(inputs.bars_4h),
               bars_1d=len(inputs.bars_1d), has_options=inputs.options is not None)  # fmt: skip
    return MarketBlock(
        symbol=inputs.symbol,
        price=price,
        change_24h_pct=change,
        atr_1h=atr_1h,
        atr_4h=atr_4h,
        ma55_daily=ma,
        ma55_dist_pct=ma_dist,
        ma55_bias=bias,
        cb_premium_usd=premium_usd,
        cb_premium_pct=premium_pct,
        options_kpi=_options_kpi(inputs.options),
        maxpain_pull=maxpain_pull(price, atr_4h, inputs.options, kpi),
        data_health=_data_health(inputs.health),
    )
