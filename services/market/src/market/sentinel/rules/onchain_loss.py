"""规则 `onchain_loss`：某个数据日的链上已实现亏损处于近一段时间的高位（P6 规格 2.1）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from market.sentinel.macro_facts import DailyValue
from market.sentinel.rules._daily import age_ms, day_text
from market.sentinel.rules._shared import DAY_MS, fmt_age
from market.sentinel.texts import fmt_mult, fmt_usd_m
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["ATTRIBUTION", "onchain_loss"]

RULE_ID: Final = "onchain_loss"
ATTRIBUTION: Final = "链上数据：Bitview (bitview.space)，CC BY 4.0"
"""许可要求的署名；与宏观卡用的是同一句（测试对照 `macro_v2.json`）。"""
_PCT: Final = 100.0


def _pctile(value: float, base: Sequence[float]) -> float:
    """`value` 在 `base`（不含它自己）里的分位，0–100；并列取中间。"""
    below = sum(other < value for other in base)
    equal = sum(other == value for other in base)
    return (below + equal / 2) / len(base) * _PCT


def _base_before(points: Sequence[DailyValue], day_ms: int, days: float) -> list[float]:
    """数据日**之前** `days` 天的值；缺的日子就是少一个值，不补。"""
    start_ms = day_ms - round(days * DAY_MS)
    return [point.value for point in points if start_ms <= point.day_ms < day_ms]


def _candidate(
    point: DailyValue, pctile: float, multiple: float, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    days = f"{rule_cfg.param('base_days'):.0f} 天"
    day, amount, times = day_text(point.day_ms), fmt_usd_m(point.value), fmt_mult(multiple)
    age = fmt_age(age_ms(point, snapshot.ts_ms))
    return Candidate(
        rule_id=RULE_ID,
        dir=0,
        severity=rule_cfg.severity,
        title=f"链上已实现亏损处于近 {days}高位",
        lines=(
            f"{day}全天已实现亏损 {amount}，为此前 {days}日均的 {times}，分位 {pctile:.0f}%",
            "按每枚币上次移动时的价格估算，含转账与换手，不等于交易所的成交",
            f"日度数据，有发布延迟：这一天已结束 {age}，不是此刻正在发生的事",
            ATTRIBUTION,
        ),
        kv=(
            ("数据日期", day),
            ("已实现亏损", amount),
            (f"{days}日均的倍数", times),
            (f"{days}分位", f"{pctile:.0f}%"),
            ("来源", "Bitview"),
        ),
        dedup_key=f"{RULE_ID}:{point.day_ms}",
        price=snapshot.price,
    )


def onchain_loss(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """数据日的已实现亏损 ≥ `min_usd`、且在它之前 `base_days` 天里的分位 ≥ `pctile` 时出一条。

    - 只看已经过完、且结束不超过 `max_age_days` 天的数据日，每个数据日至多一条；断网后一次补来
      几天时逐日判断，不因为后一天平静就漏掉前一天。
    - 基线不含当日自己；天数不足 `min_base_days` 不判。
    - 不分方向（`dir` 恒为 0）：亏损大可以出现在下跌途中，也可以出现在末尾，这里不替人下判断。
    dedup_key：`onchain_loss:{数据日}`。
    """
    if snapshot.macro is None:
        return []
    points = snapshot.macro.onchain_loss
    max_age_ms = rule_cfg.param("max_age_days") * DAY_MS
    out: list[Candidate] = []
    for point in points:
        if not 0 <= age_ms(point, snapshot.ts_ms) <= max_age_ms:
            continue
        base = _base_before(points, point.day_ms, rule_cfg.param("base_days"))
        if len(base) < rule_cfg.param("min_base_days") or (mean := sum(base) / len(base)) <= 0:
            continue
        pctile = _pctile(point.value, base)
        if point.value >= rule_cfg.param("min_usd") and pctile >= rule_cfg.param("pctile"):
            out.append(_candidate(point, pctile, point.value / mean, snapshot, rule_cfg))
    return out
