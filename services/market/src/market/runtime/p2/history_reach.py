"""历史回放的如实交代：哪些规则在哪些区间求不了值，哪些规则虽有数据、却攒得不够长而不可能触发。

「一条都没触发」有两种意思：没有发生，或者看不见。汇总里要能分得开。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final

from market.domain import Venue
from market.runtime.p2.frames import DAY_MS, MINUTE_MS
from market.runtime.p2.rule_windows import LIQ_RULE, MAXPAIN_RULE
from market.sentinel.types import EngineCfg, Snapshot

__all__ = ["Gaps", "Reach"]

_BASIS_RULE: Final = "basis_extreme"
_DAY_MINUTES: Final = DAY_MS // MINUTE_MS


@dataclass(slots=True)
class Gaps:
    """逐步记下因缺数据种类而没求值的规则，连续的步合成一个区间。"""

    steps: Counter[str] = field(default_factory=Counter)
    _ranges: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    _last_ms: int | None = None

    def note(self, t_ms: int, skipped: Iterable[str]) -> None:
        """记一步；`t_ms` 须递增。"""
        for rule_id in skipped:
            self.steps[rule_id] += 1
            ranges = self._ranges.setdefault(rule_id, [])
            if ranges and ranges[-1][1] == self._last_ms:
                ranges[-1] = (ranges[-1][0], t_ms)
            else:
                ranges.append((t_ms, t_ms))
        self._last_ms = t_ms

    def ranges(self, rule_id: str) -> list[list[int]]:
        """这条规则没求值的各个区间 `[第一步, 最后一步]`，升序。"""
        return [list(span) for span in self._ranges.get(rule_id, ())]


def _complete_minutes(snapshot: Snapshot, window_min: float, base_days: float) -> int:
    """当前窗口之前的基线里，走得最全的那个场所有多少完整的分钟。"""
    end_ms = snapshot.ts_ms // MINUTE_MS * MINUTE_MS - round(window_min * MINUTE_MS)
    start_ms = end_ms - round(base_days * DAY_MS)
    counts: Counter[Venue] = Counter(
        bucket.venue
        for bucket in snapshot.liq
        if bucket.complete and start_ms <= bucket.open_ms < end_ms
    )
    return max(counts.values(), default=0)


@dataclass(slots=True)
class Reach:
    """三类历史输入「有数据」与「够得着触发条件」各见过没有；够得着一次就不再数。"""

    cfg: EngineCfg
    _seen: set[str] = field(default_factory=set)
    _able: set[str] = field(default_factory=set)
    _liq_minutes: int = 0

    def _note_liq(self, snapshot: Snapshot) -> None:
        rule = self.cfg.rules.get(LIQ_RULE)
        if rule is None or LIQ_RULE in self._able:
            return
        minutes = _complete_minutes(snapshot, rule.param("window_min"), rule.param("base_days"))
        self._liq_minutes = max(self._liq_minutes, minutes)
        if minutes >= rule.param("min_base_days") * _DAY_MINUTES:
            self._able.add(LIQ_RULE)

    def note(self, snapshot: Snapshot) -> None:
        """看一步的快照。"""
        if "liq" in snapshot.available:
            self._seen.add(LIQ_RULE)
            self._note_liq(snapshot)
        if snapshot.derivatives is not None:
            self._seen.add(_BASIS_RULE)
            if snapshot.derivatives.basis.z30 is not None:
                self._able.add(_BASIS_RULE)
        if snapshot.options is not None:
            self._seen.add(MAXPAIN_RULE)
            if snapshot.expiry_stats_prev:
                self._able.add(MAXPAIN_RULE)

    def _reason(self, rule_id: str) -> str:
        params = self.cfg.rules[rule_id].params
        if rule_id == LIQ_RULE:
            return (
                f"强平历史里完整的分钟最多只有 {self._liq_minutes / _DAY_MINUTES:.1f} 天，"
                f"基线至少要 {params['min_base_days']:.0f} 天"
            )
        if rule_id == _BASIS_RULE:
            return "标记价与现货的历史凑不满近 30 日的统计，算不出基差的 z 值"
        hours, slack = params["lookback_h"], params["tolerance_min"]
        return f"有期权记录的那些时刻，都找不到 {hours:.0f} 小时前（±{slack:.0f} 分钟）的对照"

    def starved(self) -> dict[str, str]:
        """有数据、但整段回放里从没够得着触发条件的规则 → 原因。"""
        rules = sorted((self._seen - self._able) & set(self.cfg.rules))
        return {rule_id: self._reason(rule_id) for rule_id in rules}
