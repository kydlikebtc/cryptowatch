"""规则 `price_spike`：15 分钟急涨急跌（P2 规格 4.3）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from market.domain_p2 import BarAgg
from market.sentinel.rules._atr import atr_before
from market.sentinel.rules._shared import MINUTE_MS, dir_slug, sign
from market.sentinel.rules._windows import BarWindow, same_slot_windows, trailing_window
from market.sentinel.texts import ACCUMULATING, fmt_mult, fmt_pct, fmt_usd
from market.sentinel.types import SERIES_PERP_1H, SERIES_PERP_15M, Candidate, RuleCfg, Snapshot

__all__ = ["price_spike"]

RULE_ID = "price_spike"
_PCT: Final = 100.0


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


def _volume_line(ratio: float | None, days: str, rule_cfg: RuleCfg) -> str | None:
    """这次急动有没有量能配合；没有量能数据时为 None（不加这一句，也不猜）。"""
    if ratio is None:
        return None
    if ratio >= rule_cfg.param("vol_hot"):
        words = "放量"
    elif ratio < rule_cfg.param("vol_thin"):
        words = "缩量，先观察"
    else:
        words = "量能与平时相近"
    return f"{words}（对比近 {days} 日同时段均量）"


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
    volume = _volume_line(ratios[1], long_days, rule_cfg)
    return Candidate(
        rule_id=RULE_ID,
        dir=direction,
        severity=rule_cfg.severity,
        title=f"{minutes}{'急涨' if direction > 0 else '急跌'}",
        lines=(
            f"{minutes}涨跌 {fmt_pct(change_pct)}（{fmt_usd(start_px)} → {fmt_usd(end_px)}），"
            f"相当于 1H ATR 的 {fmt_mult(multiple)}",
            f"成交量为近 {short_days} 日同时段均量的 {short}、近 {long_days} 日的 {long}",
            *((volume,) if volume is not None else ()),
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
    基线不足 `min_base_days` 天的那一项写「积累中」。30 日那一项算得出来时再加一句：≥ `vol_hot` 倍
    「放量」，< `vol_thin` 倍「缩量，先观察」，之间「量能与平时相近」。不依赖上一轮快照。
    dedup_key：`price_spike:{up|down}:{该 15m 条 open_ms}`（`dedup_s` 须不小于窗口长度）。
    """
    quarter = snapshot.bars.get(SERIES_PERP_15M, ())
    window_ms = round(rule_cfg.param("window_min") * MINUTE_MS)
    window = trailing_window(quarter, window_ms, snapshot.ts_ms)
    if window is None or window[0].open <= 0:
        return []
    atr = atr_before(snapshot.bars.get(SERIES_PERP_1H, ()), window[0].open_ms)
    move = abs(window[-1].close - window[0].open)
    if atr is None or atr <= 0 or move < rule_cfg.param("atr_mult") * atr:
        return []
    min_days = rule_cfg.param("min_base_days")
    ratios = (
        _volume_ratio(quarter, window, rule_cfg.param("base_short_days"), min_days),
        _volume_ratio(quarter, window, rule_cfg.param("base_long_days"), min_days),
    )
    return [_candidate(window, atr, ratios, snapshot, rule_cfg)]
