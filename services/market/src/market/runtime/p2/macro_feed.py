"""宏观哨兵的取数：日历事件由主循环给，公布后那一段与往前各天同时段的行情从库里读；
日度数据（链上已实现亏损、稳定币总市值）由 `macro_daily` 读。

只在计算线程里用。规则是纯函数、不记事，所以「没有数据」「还缺几根条」「错过了」这几句日志都在
这里说，每种情况只说一次。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final, Literal

from common.logging import get_logger
from contract.macro import MacroEvent
from market.domain import Bar1m
from market.ports import Store
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import DAY_MS, MINUTE_MS
from market.runtime.p2.macro_daily import DailyFeed
from market.sentinel.macro_facts import MacroFacts, ReleaseBars
from market.sentinel.rules._macro import Release, group_releases
from market.sentinel.types import EngineCfg, RuleCfg
from market.storage import StorageError

__all__ = ["MacroFeed"]

_log = get_logger(__name__)
_REACTION: Final = "macro_reaction"
_Phase = Literal["waiting", "ready", "over"]


class MacroFeed:
    """记着上一轮有没有日历、每个公布时刻等到了哪一步——只用来决定这一轮要不要记日志。"""

    def __init__(
        self, store: Store, rules: StructureRules, symbol: str, cfg: EngineCfg | None
    ) -> None:
        """
        Args:
            cfg: 宏观哨兵规则；None 表示这条流水线不跑宏观规则。
        """
        self._store = store
        self._primary = rules.primary
        self._symbol = symbol
        self._cfg = cfg
        self._daily = DailyFeed(store, symbol, cfg)
        self._has_calendar: bool | None = None
        self._phases: dict[int, _Phase] = {}

    def facts(self, events: Sequence[MacroEvent] | None, now_ms: int) -> MacroFacts | None:
        """本轮的宏观输入；日历与日度数据一样都没有时为 None，规则因此跳过。

        没有日历（P4 没启用、还没出过带日程的宏观块）时，看日历的两条自然没有事件可报，
        看日度数据的两条照常。
        """
        if self._cfg is None:
            return None
        self._note_calendar(events or None, now_ms)
        loss, caps = self._daily.loss(now_ms), self._daily.caps(now_ms)
        if not events and not loss and not caps:
            return None
        found = tuple(events or ())
        return MacroFacts(found, self._releases(found, now_ms), loss, caps)

    # ------------------------------------------------------------ 公布后的行情
    def _releases(self, events: Sequence[MacroEvent], now_ms: int) -> tuple[ReleaseBars, ...]:
        rule = None if self._cfg is None else self._cfg.rules.get(_REACTION)
        if rule is None or not rule.enabled:
            return ()
        settle_ms, late_ms = (
            round(rule.param(name) * MINUTE_MS) for name in ("settle_min", "max_late_min")
        )
        groups = group_releases(events)
        self._phases = {
            group.ts_ms: self._phases[group.ts_ms]
            for group in groups
            if group.ts_ms in self._phases
        }
        found: list[ReleaseBars] = []
        for group in groups:
            age_ms = now_ms - group.ts_ms
            if age_ms > late_ms:
                self._note_over(group, now_ms)
            elif age_ms >= settle_ms and (bars := self._read(group, rule, now_ms)) is not None:
                found.append(bars)
        return tuple(found)

    def _read(self, release: Release, rule: RuleCfg, now_ms: int) -> ReleaseBars | None:
        """读不出就这一轮没有（记日志），下一轮再读；不影响公布前的提醒。"""
        want = round(rule.param("settle_min"))
        try:
            after = self._bars(release.ts_ms, want, now_ms)
            days = range(1, int(rule.param("base_days")) + 1)
            base = tuple(self._bars(release.ts_ms - day * DAY_MS, want, now_ms) for day in days)
        except StorageError:
            _log.exception("macro_release_read_failed", release_ms=release.ts_ms, now_ms=now_ms)
            return None
        self._note_bars(release, len(after), want, now_ms)
        return ReleaseBars(release.ts_ms, after, base)

    def _bars(self, start_ms: int, count: int, now_ms: int) -> tuple[Bar1m, ...]:
        venue, market = self._primary.venue, self._primary.market
        end_ms = start_ms + count * MINUTE_MS
        rows = self._store.bars_1m(venue, market, self._symbol, start_ms, end_ms)
        return tuple(bar for bar in rows if bar.open_ms + MINUTE_MS <= now_ms)

    # ------------------------------------------------------------ 日志：每种情况只说一次
    def _note_calendar(self, events: Sequence[MacroEvent] | None, now_ms: int) -> None:
        present = events is not None
        if self._has_calendar == present:
            return
        self._has_calendar = present
        if events is None:
            _log.info(
                "macro_sentinels_idle",
                now_ms=now_ms,
                reason="没有经济日历：P4 没启用，或还没出过带日程的宏观块",
            )
            return
        ahead = [event for event in events if event.importance == "high" and event.ts_ms > now_ms]
        _log.info(
            "macro_sentinels_ready",
            now_ms=now_ms,
            events=len(events),
            next_high=ahead[0].id if ahead else None,
            next_high_ms=ahead[0].ts_ms if ahead else None,
        )

    def _note_bars(self, release: Release, have: int, want: int, now_ms: int) -> None:
        phase: _Phase = "ready" if have == want else "waiting"
        if self._phases.get(release.ts_ms) == phase:
            return
        self._phases[release.ts_ms] = phase
        _log.info(
            "macro_reaction_bars_ready" if phase == "ready" else "macro_reaction_waiting",
            release_ms=release.ts_ms,
            now_ms=now_ms,
            have=have,
            want=want,
        )

    def _note_over(self, release: Release, now_ms: int) -> None:
        """过了可报的时间。行情早就齐了的是正常结束，不用说；其余说明为什么没有总结。"""
        phase = self._phases.get(release.ts_ms)
        self._phases[release.ts_ms] = "over"
        if phase in ("ready", "over"):
            return
        late_min = (now_ms - release.ts_ms) // MINUTE_MS
        fields = {"release_ms": release.ts_ms, "now_ms": now_ms, "late_min": late_min}
        if phase == "waiting":
            _log.warning("macro_reaction_skipped", reason="bars_missing", **fields)
        else:  # 进程启动时已经过去很久：以前那次运行可能早就总结过
            _log.info("macro_reaction_skipped", reason="too_late", **fields)
