"""长回放的「没有就说没有」：哪些规则没求值、为什么，哪些内容与线上不同。

哨兵引擎只按数据**种类**跳过规则（没有强平、期权……），列不出「种类具备但永远凑不齐」的情形：
长历史里带买卖量的场所没有 OI、有 OI 的场所 K 线不带买卖量，套单一笔也识别不出来，而引擎每一步都
照常跑那两条规则。不单独写明，事件数为 0 就会被读成「这段历史里没有套单」。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final

from market.domain import Venue
from market.domain_p2 import TIMEFRAME_MS
from market.p4._longframes import LongSeries
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import DAY_MS
from market.sentinel.registry import Registry
from market.sentinel.types import DataKind
from quant.exchange import RuleGap
from quant.factors.metrics import METRICS
from quant.series import HOUR_MS

__all__ = ["KindTally", "limits_of", "rule_gaps", "trap_blockers"]

_KIND_TEXT: Final[Mapping[DataKind, str]] = {
    "structure": "结构状态还没算出来",
    "traps": "套单状态还没算出来",
    "bars": "主序列 15m / 1h / 4h K 线不全",
    "liq": "强平没有长历史",
    "basis": "基差统计不在长回放里重建",
    "spot_flow": "现货 K 线不全",
    "options": "期权没有长历史",
    "health": "采集健康只有线上才有",
    "macro": "经济日历与日度宏观数据没有长历史",
}
_NO_PROFILE: Final = (
    "没有 1 分钟条，箱内成交量分布为 null（poc / vah / val，以及上下文里的价值区位置）"
)


@dataclass(slots=True)
class KindTally:
    """逐步累计每条规则因缺哪些数据种类而没有求值。"""

    registry: Registry
    steps: int = 0
    missing: Counter[tuple[str, DataKind]] = field(default_factory=Counter)
    skipped: Counter[str] = field(default_factory=Counter)

    def add(self, available: frozenset[DataKind]) -> None:
        """记一步。"""
        self.steps += 1
        for spec in self.registry.specs:
            lacking = spec.needs - available
            if lacking:
                self.skipped[spec.rule_id] += 1
                self.missing.update((spec.rule_id, kind) for kind in lacking)

    def reason(self, rule_id: str) -> str:
        """缺的数据种类，按缺的步数从多到少。"""
        kinds = sorted(
            ((count, kind) for (rule, kind), count in self.missing.items() if rule == rule_id),
            key=lambda item: (-item[0], item[1]),
        )
        return "；".join(_KIND_TEXT[kind] for _, kind in kinds)


def trap_blockers(series: LongSeries, rules: StructureRules) -> dict[Venue, str]:
    """各场所识别不出套单的原因；能识别的场所不在里面。

    一笔套单同时要两样：该场所 4H K 线的主动买卖量（定多空）与 OI 增量样本（定门槛）。
    """
    cfg = rules.traps
    need_ms = cfg.oi_min_samples * TIMEFRAME_MS[cfg.timeframe]
    out: dict[Venue, str] = {}
    for venue in cfg.venues:
        bars = series.bars.get((venue, "perp", cfg.timeframe), ())
        snaps = series.oi.get(venue, ())
        reasons = []
        if not bars:
            reasons.append("没有 K 线")
        elif all(bar.net_base is None for bar in bars):
            reasons.append("K 线不带主动买卖量")
        if not snaps:
            reasons.append("没有 OI 历史")
        elif snaps[-1].ts_ms - snaps[0].ts_ms < need_ms:
            reasons.append(f"OI 历史不足 {need_ms / DAY_MS:.0f} 天")
        if reasons:
            out[venue] = "、".join(reasons)
    return out


def rule_gaps(
    tally: KindTally, series: LongSeries, rules: StructureRules
) -> tuple[tuple[RuleGap, ...], tuple[RuleGap, ...]]:
    """（整段都不可能触发的规则, 只在一部分步里缺数据的规则），按注册顺序。"""
    blockers = trap_blockers(series, rules)
    hopeless = set(blockers) == set(rules.traps.venues)
    always: list[RuleGap] = []
    partly: list[RuleGap] = []
    for spec in tally.registry.specs:
        skipped = tally.skipped[spec.rule_id]
        if skipped and skipped == tally.steps:
            always.append(RuleGap(rule_id=spec.rule_id, reason=tally.reason(spec.rule_id)))
        elif "traps" in spec.needs and hopeless:
            detail = "；".join(f"{venue} {reason}" for venue, reason in blockers.items())
            always.append(RuleGap(rule_id=spec.rule_id, reason=f"识别不出任何套单：{detail}"))
        elif skipped:
            text = f"{skipped} / {tally.steps} 步没有求值：{tally.reason(spec.rule_id)}"
            partly.append(RuleGap(rule_id=spec.rule_id, reason=text))
    return tuple(always), tuple(partly)


def _priceless(series: LongSeries, rules: StructureRules) -> Iterable[str]:
    """现价来自 15m 条：它比 1h 条晚开始的话，早段没有现价。"""
    primary = rules.primary
    quarters = series.bars[primary.venue, primary.market, "15m"]
    hours = series.bars.get((primary.venue, primary.market, "1h"), quarters)
    if quarters[0].open_ms - hours[0].open_ms >= HOUR_MS:
        since = datetime.fromtimestamp(quarters[0].open_ms / 1000, UTC)
        yield (
            f"主序列的 15m K 线从 {since:%Y-%m-%dT%H:%MZ} 才开始（1h 更早）："
            "之前的事件没有现价，依赖现价的序列也没有产出"
        )


def limits_of(
    series: LongSeries, rules: StructureRules, produced: Collection[str]
) -> tuple[str, ...]:
    """与线上不同、恒为 null 或没有产出的内容，逐条写明。"""
    out = [_NO_PROFILE, *_priceless(series, rules)]
    blockers = trap_blockers(series, rules)
    if blockers:
        names = "；".join(f"{venue} {reason}" for venue, reason in blockers.items())
        out.append(f"套单只在数据齐全的场所上识别，缺：{names}")
    expected: Iterable[str] = (spec.name for spec in METRICS if spec.name.startswith("p2."))
    absent = sorted(set(expected) - set(produced))
    if absent:
        out.append(f"整段没有产出的序列：{', '.join(absent)}")
    return tuple(out)
