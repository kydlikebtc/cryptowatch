"""规则 `macro_reaction`：重要宏观事件公布后的行情总结（P5 规格 2.5）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from market.domain import Bar1m
from market.sentinel.macro_facts import ReleaseBars
from market.sentinel.rules._atr import atr_before
from market.sentinel.rules._macro import (
    Release,
    doubt_reasons,
    group_releases,
    labels,
    schedule_label,
    table_checked_ms,
)
from market.sentinel.rules._shared import DAY_MS, MINUTE_MS, sign
from market.sentinel.texts import ACCUMULATING, fmt_mult, fmt_pct, fmt_usd
from market.sentinel.types import SERIES_PERP_1H, Candidate, RuleCfg, Snapshot
from market.timetext import fmt_utc

__all__ = ["macro_reaction"]

RULE_ID: Final = "macro_reaction"
_PCT: Final = 100.0
_PCT_DIGITS: Final = 2
"""涨跌幅显示的小数位；显示为 0.00% 的就是「持平」，标题与数字不许互相矛盾。"""
_WORDS: Final = {1: "上涨", -1: "下跌", 0: "持平"}


def _whole(bars: Sequence[Bar1m], start_ms: int, count: int) -> bool:
    """`start_ms` 起恰好连续 `count` 根；缺一根都不算数。"""
    return len(bars) == count and all(
        bar.open_ms == start_ms + i * MINUTE_MS for i, bar in enumerate(bars)
    )


def _volume_ratio(bars: ReleaseBars, min_days: float) -> float | None:
    """公布后这一段的成交量 ÷ 往前各天同一时段的均量；完整的天数不足 `min_days` 为 None。"""
    count = len(bars.after)
    volumes = [
        sum(bar.vol_base for bar in day)
        for day in bars.base
        if day and _whole(day, day[0].open_ms, count) and _same_slot(day, bars.ts_ms)
    ]
    if len(volumes) < min_days or (mean := sum(volumes) / len(volumes)) <= 0:
        return None
    return sum(bar.vol_base for bar in bars.after) / mean


def _same_slot(day: Sequence[Bar1m], ts_ms: int) -> bool:
    return day[0].open_ms < ts_ms and (ts_ms - day[0].open_ms) % DAY_MS == 0


def _schedule_line(release: Release) -> str:
    doubt = doubt_reasons(release)
    if doubt is not None:
        return f"{doubt}，不能确认当时真的公布了数据"
    if table_checked_ms(release) is not None:
        return f"按官方年度日程 {fmt_utc(release.ts_ms)} 起算，不含公布的实际数值"
    return f"按官方日程 {fmt_utc(release.ts_ms)} 起算，不含公布的实际数值"


def _candidate(
    release: Release, bars: ReleaseBars, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    start_px, end_px = bars.after[0].open, bars.after[-1].close
    change_pct = round((end_px / start_px - 1) * _PCT, _PCT_DIGITS) + 0.0  # + 0.0：去掉「-0.00%」
    direction = sign(change_pct)
    minutes = f"{len(bars.after)} 分钟"
    change = fmt_pct(change_pct)
    span = f"{fmt_usd(start_px)} → {fmt_usd(end_px)}"
    atr = atr_before(snapshot.bars.get(SERIES_PERP_1H, ()), release.ts_ms)
    multiple = fmt_mult(abs(end_px - start_px) / atr) if atr else None
    days, min_days = f"{rule_cfg.param('base_days'):.0f}", rule_cfg.param("min_base_days")
    ratio = _volume_ratio(bars, min_days)
    others = labels(release.others).strip()
    known = doubt_reasons(release) is None
    return Candidate(
        rule_id=RULE_ID,
        dir=direction,
        severity=rule_cfg.severity,
        title=f"{labels(release.high)}{'公布' if known else '预定时刻'}后 {minutes}"
        f"{_WORDS[direction]}",
        lines=(
            f"{minutes}涨跌 {change}（{span}），"
            + (f"相当于 1H ATR 的 {multiple}" if multiple else f"1H ATR {ACCUMULATING}"),
            f"成交量为近 {days} 日同时段均量的 {fmt_mult(ratio)}"
            if ratio is not None
            else f"成交量对比{ACCUMULATING}（同时段完整的样本不足 {min_days:.0f} 天）",
            _schedule_line(release),
        ),
        kv=(
            ("公布时刻", fmt_utc(release.ts_ms)),
            ("日程", schedule_label(release)),
            ("窗口", minutes),
            ("涨跌幅", change),
            ("起止价", span),
            ("1H ATR", fmt_usd(atr) if atr else ACCUMULATING),
            ("ATR 倍数", multiple or ACCUMULATING),
            (f"量能 / {days} 日同时段", ACCUMULATING if ratio is None else fmt_mult(ratio)),
            *((("同时公布", others),) if others else ()),
        ),
        dedup_key=f"{RULE_ID}:{release.ts_ms}",
        price=snapshot.price,
    )


def macro_reaction(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """高重要度事件公布满 `settle_min` 分钟后，总结这一段的涨跌与成交量，每次公布一条。

    - 只用公布时刻起 `settle_min` 根**已收盘**的 1 分钟条；缺任何一根就先不报，等补上；
      超过 `max_late_min` 分钟仍不齐、或进程错过了这么久，就不补发。
    - 涨跌按第一根开盘到最后一根收盘；ATR 只用公布前已收盘的 1H 条；
      成交量对比往前 `base_days` 天同一时段，完整的天数不足 `min_base_days` 写「积累中」。
    - 没有公布的实际数值，不写也不猜。日程未校验 / 暂定时，标题不说「公布后」。
    dedup_key：`macro_reaction:{公布时刻}`（价格窗口相同就是同一份总结，与事件名单无关）。
    """
    if snapshot.macro is None:
        return []
    settle, late = round(rule_cfg.param("settle_min")), rule_cfg.param("max_late_min")
    out: list[Candidate] = []
    for release in group_releases(snapshot.macro.events):
        age_ms = snapshot.ts_ms - release.ts_ms
        if not settle * MINUTE_MS <= age_ms <= late * MINUTE_MS:
            continue
        bars = snapshot.macro.bars_of(release.ts_ms)
        if bars is None or not _whole(bars.after, release.ts_ms, settle) or bars.after[0].open <= 0:
            continue
        out.append(_candidate(release, bars, snapshot, rule_cfg))
    return out
