"""规则 `stablecoin_shift`：稳定币总市值近几日变化较大（P6 规格 2.1）。"""

from __future__ import annotations

from typing import Final

from market.sentinel.macro_facts import DailyValue
from market.sentinel.rules._daily import age_ms, day_text
from market.sentinel.rules._shared import DAY_MS, HOUR_MS, dir_slug
from market.sentinel.texts import fmt_pct, fmt_usd_m
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["stablecoin_shift"]

RULE_ID: Final = "stablecoin_shift"
_PCT: Final = 100.0
_DIGITS: Final = 6
"""比较前先舍入：1.5% 整的变化不该因为浮点尾数落到门槛另一侧。"""


def _candidate(
    last: DailyValue, before: DailyValue, pct: float, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    grew = pct > 0
    days = f"{rule_cfg.param('change_days'):.0f} 日"
    amount = f"{'+' if grew else '-'}{fmt_usd_m(abs(last.value - before.value))}"
    day, change = day_text(last.day_ms), fmt_pct(pct)
    return Candidate(
        rule_id=RULE_ID,
        dir=0,
        severity=rule_cfg.severity,
        title=f"稳定币总市值近 {days}{'增加' if grew else '减少'}",
        lines=(
            f"截至 {day}总市值 {fmt_usd_m(last.value)}，{days}变化 {change}（{amount}）",
            "反映链上美元供给的增减，不等于资金已经进出交易所",
            f"日度数据，只用已经过完的 UTC 日；同一方向 {days}内不重复提示",
            "数据来源：DefiLlama",
        ),
        kv=(
            ("数据日期", day),
            ("总市值", fmt_usd_m(last.value)),
            (f"{days}变化", change),
            (f"{days}变化额", amount),
            ("来源", "DefiLlama"),
        ),
        dedup_key=f"{RULE_ID}:{dir_slug(1 if grew else -1)}",
        price=snapshot.price,
    )


def stablecoin_shift(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """最新一个定稿日相对 `change_days` 天前的变化，绝对值 ≥ `abs_pct`% 时出一条。

    - 数据源给的最后一点是当天、还在变：一天结束后再过 `publish_delay_h` 小时才算定稿。
    - 定稿日结束超过 `max_age_days` 天视为数据过期，不出。
    - 参考点必须恰好是 `change_days` 天前那一天；缺了就不判，不拿相邻的日子顶替。
    - `dir` 恒为 0：供给增减不等于价格方向；增加与减少靠去重键分开，各自 7 天内只出一条。
    dedup_key：`stablecoin_shift:{up|down}`。
    """
    if snapshot.macro is None:
        return []
    delay_ms = rule_cfg.param("publish_delay_h") * HOUR_MS
    final = [p for p in snapshot.macro.stablecoin_caps if age_ms(p, snapshot.ts_ms) >= delay_ms]
    if not final or age_ms(final[-1], snapshot.ts_ms) > rule_cfg.param("max_age_days") * DAY_MS:
        return []
    last = final[-1]
    wanted_ms = last.day_ms - round(rule_cfg.param("change_days") * DAY_MS)
    before = next((p for p in final if p.day_ms == wanted_ms), None)
    if before is None or before.value <= 0:
        return []
    pct = round((last.value / before.value - 1) * _PCT, _DIGITS)
    if abs(pct) < rule_cfg.param("abs_pct"):
        return []
    return [_candidate(last, before, pct, snapshot, rule_cfg)]
