"""规则 `price_spike`：15 分钟急涨急跌（P2 规格 4.3）。"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Final

from market.domain_p2 import BarAgg
from market.sentinel.rules._shared import MINUTE_MS, dir_slug, sign
from market.sentinel.rules._windows import BarWindow, same_slot_windows, trailing_window
from market.sentinel.texts import ACCUMULATING, fmt_mult, fmt_pct, fmt_usd
from market.sentinel.types import SERIES_PERP_1H, SERIES_PERP_15M, Candidate, RuleCfg, Snapshot

__all__ = ["price_spike"]

RULE_ID = "price_spike"
ATR_PERIOD: Final = 14
"""规格口径：1H ATR14（Wilder）。哨兵规则的阈值键在地基阶段已定稿，周期不单列成键。"""
ATR_TAIL_BARS: Final = 10 * ATR_PERIOD + 1
"""ATR 只用窗口起点之前最近这么多根 1H 条现算：Wilder 平滑 9 个周期后种子的影响已不足万分之一，
结果因此不随运行时给的历史长短而变（线上与回放同一口径），求值开销也有上界。"""
_PCT: Final = 100.0


def _wilder_atr(bars: Sequence[BarAgg], period: int) -> float | None:
    """Wilder ATR：前 `period` 个 TR 取均值，之后平滑；不足 `period + 1` 根为 None。

    与 `market.calc.kpi.wilder_atr` 同一算法（那个函数的入参是 `BarHtf`）。
    """
    if len(bars) < period + 1:
        return None
    ranges = [
        max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close))
        for prev, cur in pairwise(bars)
    ]
    atr = sum(ranges[:period]) / period
    for true_range in ranges[period:]:
        atr = (atr * (period - 1) + true_range) / period
    return atr


def _atr_before(bars: Sequence[BarAgg], before_ms: int) -> float | None:
    """`before_ms` 之前已收盘的 1H 条算出的 ATR——急动所在的那一小时不参与自己的触发线。"""
    end = len(bars)
    while end > 0 and bars[end - 1].close_ms > before_ms:
        end -= 1
    return _wilder_atr(bars[max(0, end - ATR_TAIL_BARS) : end], ATR_PERIOD)


def _volume_ratio(
    bars: Sequence[BarAgg], window: BarWindow, days: float, min_days: float
) -> float | None:
    """窗口成交量 ÷ 近 `days` 日同一时段的均量；有数据的天数不足 `min_days` 或均量为 0 为 None。"""
    slots = same_slot_windows(bars, window, int(days))
    if len(slots) < min_days:
        return None
    mean = sum(sum(bar.vol_base for bar in chunk) for chunk in slots) / len(slots)
    if mean <= 0:
        return None
    return sum(bar.vol_base for bar in window) / mean


def _ratio_text(ratio: float | None) -> str:
    return ACCUMULATING if ratio is None else fmt_mult(ratio)


def _candidate(
    window: BarWindow, atr: float, ratios: tuple[float | None, float | None],
    snapshot: Snapshot, rule_cfg: RuleCfg,
) -> Candidate:  # fmt: skip
    start_px, end_px = window[0].open, window[-1].close
    change_pct = (end_px / start_px - 1) * _PCT
    multiple = abs(end_px - start_px) / atr
    direction = sign(end_px - start_px)
    minutes = f"{rule_cfg.param('window_min'):.0f} 分钟"
    short_days, long_days = (
        f"{rule_cfg.param('base_short_days'):.0f}",
        f"{rule_cfg.param('base_long_days'):.0f}",
    )
    short, long = _ratio_text(ratios[0]), _ratio_text(ratios[1])
    return Candidate(
        rule_id=RULE_ID,
        dir=direction,
        severity=rule_cfg.severity,
        title=f"{minutes}{'急涨' if direction > 0 else '急跌'}",
        lines=(
            f"{minutes}涨跌 {fmt_pct(change_pct)}（{fmt_usd(start_px)} → {fmt_usd(end_px)}），"
            f"相当于 1H ATR 的 {fmt_mult(multiple)}",
            f"成交量为近 {short_days} 日同时段均量的 {short}、近 {long_days} 日的 {long}",
        ),
        kv=(
            ("窗口", minutes),
            ("涨跌幅", fmt_pct(change_pct)),
            ("起止价", f"{fmt_usd(start_px)} → {fmt_usd(end_px)}"),
            ("1H ATR", fmt_usd(atr)),
            ("ATR 倍数", fmt_mult(multiple)),
            ("触发线", f"{fmt_mult(rule_cfg.param('atr_mult'), 1)} ATR"),
            (f"量能 / {short_days} 日同时段", short),
            (f"量能 / {long_days} 日同时段", long),
        ),
        dedup_key=f"{RULE_ID}:{dir_slug(direction)}:{window[-1].open_ms}",
        price=snapshot.price,
    )


def price_spike(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """15 分钟急涨急跌：最近一根已收盘 15m 条（`bars[SERIES_PERP_15M]`）的涨跌幅绝对值
    ≥ `atr_mult` × 1H ATR14（由 `bars[SERIES_PERP_1H]` 现算，折成百分比）。

    窗口 = 最近 `window_min` 分钟（须是 15 分钟的整数倍，缺条不判），涨跌按窗口首开到尾收；
    ATR 只用窗口起点之前已收盘的 1H 条。该条收盘已满 15 分钟而新条没来（数据断档）时不再报。
    附量能对比：该条成交量 ÷ 近 7 日 / 30 日**同一时段**（同一 UTC 时刻的 15m 条）均量；
    基线不足 `min_base_days` 天的那一项写「积累中」。不依赖上一轮快照。
    dedup_key：`price_spike:{up|down}:{该 15m 条 open_ms}`（`dedup_s` 须不小于窗口长度）。
    """
    quarter = snapshot.bars.get(SERIES_PERP_15M, ())
    window_ms = round(rule_cfg.param("window_min") * MINUTE_MS)
    window = trailing_window(quarter, window_ms, snapshot.ts_ms)
    if window is None or window[0].open <= 0:
        return []
    atr = _atr_before(snapshot.bars.get(SERIES_PERP_1H, ()), window[0].open_ms)
    move = abs(window[-1].close - window[0].open)
    if atr is None or atr <= 0 or move < rule_cfg.param("atr_mult") * atr:
        return []
    min_days = rule_cfg.param("min_base_days")
    ratios = (
        _volume_ratio(quarter, window, rule_cfg.param("base_short_days"), min_days),
        _volume_ratio(quarter, window, rule_cfg.param("base_long_days"), min_days),
    )
    return [_candidate(window, atr, ratios, snapshot, rule_cfg)]
