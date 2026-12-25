"""`chain_sentinel_stats` 块：登记链上哨兵的事件 → 到期回填 → 按规则聚合（P5 规格 1.5 / 第 3 节）。

计算全部用 `quant.outcomes` 的纯函数，与行情侧的 `sentinel_stats` 同一套规则、同一种基准，两张成绩单
才能放在一起看。全部同步，在线程里跑；所有写入都幂等，内存里的状态丢了只是多算一遍。

**入场价**一律取触发后第一根币安永续 1 分钟条的开盘价，不用事件自带的 `price`：链上事件带的是
Hyperliquid 标记价或某一块的现价，和用来算收益的币安永续差着几个基点，短窗口的胜率会被这个差价带偏。
自带的价格照样登记在册。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, replace
from typing import Any, Final

from chain.errors import MarketDbError
from chain.ports import ChainStore, MarketReader
from chain.ports_outcomes import OutcomeGiveup
from chain.runtime.outcome_bars import MarketState, MarketWatch, OutcomeBars
from chain.runtime.outcome_baseline import BaselineLabels
from chain.runtime.tuning import HOUR_MS, MINUTE_MS
from chain.sentinel import is_late
from common.logging import get_logger
from contract import SentinelEvent, SentinelStatsBlock
from quant.labels import Label
from quant.outcomes import (
    BaselineStat,
    Outcome,
    OutcomeEvent,
    OutcomeRules,
    StatsRow,
    aggregate,
    baseline_stats,
    due_ms,
    fill,
)

__all__ = ["OutcomesPart"]

_log = get_logger(__name__)
_SWEEP_OVERLAP_MS: Final = HOUR_MS
"""每轮登记往回多看多久：事件的时刻是那一轮快车道的开始，落库比它晚。"""
_PCT: Final = 100
_DIGITS: Final = 4
"""块里百分数保留的小数位，与行情侧一致。"""


def _copy(event: SentinelEvent) -> OutcomeEvent:
    return OutcomeEvent(
        event_id=event.id, rule_id=event.rule_id, rule_version=event.rule_version, cat=event.cat,
        dir=event.dir, severity=event.severity, ts_ms=event.ts_ms, price=event.price,
        source="live",
    )  # fmt: skip


def _rounded(fields: dict[str, Any]) -> dict[str, Any]:
    """浮点数保留 `_DIGITS` 位小数；整数、字符串、None 原样。"""
    return {k: round(v, _DIGITS) if isinstance(v, float) else v for k, v in fields.items()}


class OutcomesPart:
    """见模块说明。同一时刻只有一轮在跑，不加锁。"""

    def __init__(
        self,
        store: ChainStore,
        market: MarketReader,
        rules: OutcomeRules,
        *,
        symbol: str,
        sentinel_version: str,
        giveup_hold_ms: int,
        halted: Callable[[], bool] = lambda: False,
    ) -> None:
        """
        Args:
            sentinel_version: 现行的哨兵规则版本。旧版本的事件照样登记、回填，但不进块。
            giveup_hold_ms: 行情库连续正常多久之后，还缺数据的窗口才可以放弃。
            halted: 停机时返回 True：回填做到哪算哪，下次启动接着做。
        """
        self._store = store
        self._market = market
        self._rules = rules
        self._symbol = symbol
        self._version = sentinel_version
        self._halted = halted
        self._watch = MarketWatch(
            market, symbol, max_lag_ms=rules.settle_delay_min * MINUTE_MS, hold_ms=giveup_hold_ms
        )
        self._baseline = BaselineLabels(store, rules, halted=halted)
        self._swept_ms: int | None = None

    def build(self, now_ms: int) -> SentinelStatsBlock:
        """跑一轮：登记、回填、出块。行情库缺失或落后时照常出块，没到期的数据留到下一轮。

        Raises:
            chain.errors.StorageError: 读写本服务的库失败。
        """
        registered = self._register(now_ms)
        state = self._watch.look(now_ms)
        filled = self._backfill(state, now_ms)
        events = self._current(now_ms)
        baseline = baseline_stats(self._labels(events), now_ms, self._rules)
        rows = aggregate(events, self._store.outcomes(self._version), baseline, now_ms, self._rules)
        _log.info(
            "outcomes_round_done", now_ms=now_ms, registered=registered,
            market_end_ms=state.end_ms, settled=state.settled, filled=filled, live=len(events),
            rows=len(rows), baseline_n={f"{b.period}/{b.window_h}h": b.n for b in baseline},
        )  # fmt: skip
        return self._block(rows, baseline)

    # ------------------------------------------------------------ 登记
    def _register(self, now_ms: int) -> int:
        """把事件表里的新事件抄进登记表；进程的第一轮从头扫，补上停机前漏掉的与上线之前的。

        迟到的事件不登记：它的时刻是发现时刻，成交早已过去，拿之后的行情去评没有意义。
        """
        start_ms = 0 if self._swept_ms is None else self._swept_ms - _SWEEP_OVERLAP_MS
        found = self._store.sentinel_events(start_ms, now_ms + 1)
        scored = [event for event in found if event.cat not in self._rules.exclude_cats]
        wanted = [_copy(event) for event in scored if not is_late(event.dedup_key)]
        added = self._store.register_outcome_events(wanted) if wanted else 0
        if added:
            _log.info("outcome_events_registered", start_ms=start_ms, offered=len(found),
                      added=added, late=len(scored) - len(wanted))  # fmt: skip
        self._swept_ms = now_ms
        return added

    def _current(self, now_ms: int) -> tuple[OutcomeEvent, ...]:
        """现行规则版本里线上触发的事件，按触发时刻升序。"""
        stored = self._store.outcome_events(self._version)
        return tuple(e for e in stored if e.source == "live" and e.ts_ms <= now_ms)

    # ------------------------------------------------------------ 回填
    def _until_ms(self, end_ms: int, now_ms: int) -> Mapping[int, int]:
        """窗口小时数 → 触发时刻不晚于它的才轮得到：到了期，而且行情已经走完整个窗口。"""
        return {
            window_h: min(now_ms - due_ms(0, window_h, self._rules), end_ms - window_h * HOUR_MS)
            for window_h in self._rules.windows_h
        }

    def _backfill(self, state: MarketState, now_ms: int) -> dict[str, dict[str, int]]:
        """回填全部窗口并补算基准，返回每个窗口各种结果的个数；行情读不到就停在这里、下一轮再来。"""
        tallies: dict[str, dict[str, int]] = {}
        if state.end_ms is None:
            return tallies
        bars = OutcomeBars(self._market, self._symbol, state.end_ms,
                           min_coverage=self._rules.min_coverage_pct / _PCT)  # fmt: skip
        until = self._until_ms(state.end_ms, now_ms)
        try:
            for window_h, until_ms in until.items():
                tally = self._fill_window(bars, window_h, until_ms, now_ms, settled=state.settled)
                tallies[f"{window_h}h"] = dict(tally)
            events = self._current(now_ms)
            if events:
                self._baseline.extend(bars, events[0].ts_ms, until, now_ms, settled=state.settled)
        except MarketDbError as exc:
            self._watch.failed(now_ms, str(exc))
        else:
            if state.fresh:
                self._watch.passed(now_ms)
        return tallies

    def _fill_window(
        self, bars: OutcomeBars, window_h: int, until_ms: int, now_ms: int, *, settled: bool
    ) -> Counter[str]:
        """回填一个窗口里全部到期的事件。"""
        outcomes: list[Outcome] = []
        giveups: list[OutcomeGiveup] = []
        tally: Counter[str] = Counter()
        for event in self._store.pending_outcome_events(window_h, until_ms):
            if self._halted():
                break
            got = fill(
                replace(event, price=None), window_h, bars.window(event.ts_ms, window_h),
                now_ms, self._rules, first_open_after=bars.first_open(event.ts_ms),
            )  # fmt: skip
            if got.outcome is not None:
                outcomes.append(got.outcome)
            elif got.status == "give_up" and settled:
                giveups.append(OutcomeGiveup(event.event_id, window_h, str(got.reason), now_ms))
                _log.warning("outcome_give_up", event_id=event.event_id, rule_id=event.rule_id,
                             window_h=window_h, ts_ms=event.ts_ms, reason=got.reason)  # fmt: skip
            status = "retry" if got.status == "give_up" and not settled else got.status
            tally[status if got.reason is None else f"{status}:{got.reason}"] += 1
        self._store.insert_outcomes(outcomes)
        self._store.insert_outcome_giveups(giveups)
        return tally

    # ------------------------------------------------------------ 出块
    def _labels(self, events: Sequence[OutcomeEvent]) -> Mapping[int, tuple[Label, ...]]:
        """与现行版本的事件同期的基准标签；还没有事件就没有同期可言。"""
        return self._baseline.known(events[0].ts_ms) if events else {}

    def _block(
        self, rows: Sequence[StatsRow], baseline: Sequence[BaselineStat]
    ) -> SentinelStatsBlock:
        """拼块；行数超过上限时保留 n 大的。"""
        cap = self._rules.max_rows
        if len(rows) > cap:
            _log.warning("outcome_rows_truncated", rows=len(rows), kept=cap,
                         largest_dropped_n=rows[cap].n)  # fmt: skip
        return SentinelStatsBlock.model_validate({
            "rule_version": self._rules.rule_version,
            "windows_h": self._rules.windows_h,
            "baseline": [_rounded(asdict(stat)) for stat in baseline],
            "rows": [
                {**asdict(row), "by_window": [_rounded(asdict(w)) for w in row.by_window]}
                for row in rows[:cap]
            ],
        })  # fmt: skip
