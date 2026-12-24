"""链上哨兵事后表现测试的造数工具：事件、分钟条、部件的一套装配。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from chain.domain import MktBar1m
from chain.rules.outcomes import load_chain_outcome_rules
from chain.runtime.outcomes_part import OutcomesPart
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from chain.testing import NOW_MS, FakeMarketReader, ManualClock, MemoryChainStore, make_bars
from contract import SentinelEvent, SentinelStatsBlock, sentinel_event_id
from quant.outcomes import Outcome, OutcomeRules

T0 = NOW_MS - NOW_MS % DAY_MS
"""UTC 零点：正式格与 15 分钟边界都落在它上面。"""
SETTLE = 15 * MINUTE_MS
HOLD = HOUR_MS
TRIGGER = T0 + 7 * MINUTE_MS + 20_000
"""一根 15 分钟条中间的触发时刻。"""
VERSION = "chain-sentinel-rules-v2"
RULES = load_chain_outcome_rules(None)
MARK_PRICE = 96_500.0
"""事件自带的现价（HL 标记价），故意与币安的分钟条差一截。"""


def sentinel(ts_ms: int, key: str = "taker", **changes: Any) -> SentinelEvent:
    """一条链上哨兵事件；`changes` 覆盖任意字段。"""
    fields: dict[str, Any] = {
        "id": sentinel_event_id(key, ts_ms), "ts_ms": ts_ms, "cat": "market",
        "rule_id": "big_taker_trade", "rule_version": VERSION, "dir": 1, "severity": "info",
        "price": MARK_PRICE, "title": "测试事件", "lines": (), "context": None, "kv": (),
        "dedup_key": key,
    }  # fmt: skip
    return SentinelEvent(**{**fields, **changes})


def many(count: int, *, gap_ms: int = 2 * HOUR_MS, **changes: Any) -> list[SentinelEvent]:
    """同一规则的 `count` 条事件，从 `TRIGGER` 起间隔 `gap_ms`。"""
    return [sentinel(TRIGGER + i * gap_ms, f"k{i}", **changes) for i in range(count)]


def ramp(start_ms: int, minutes: int, base: float = 97_000.0) -> tuple[MktBar1m, ...]:
    """币安永续分钟条：每分钟收盘涨 $1（振幅各 $10，见 `make_bar`）。"""
    return make_bars(start_ms, [base + i for i in range(minutes)])


def due(ts_ms: int, window_h: int) -> int:
    """最早可以回填的时刻。"""
    return ts_ms + window_h * HOUR_MS + SETTLE


@dataclass
class Rig:
    """部件 + 假的行情库 + 内存库；`at` 相当于在某一时刻跑一轮。"""

    rules: OutcomeRules = RULES
    store: MemoryChainStore = field(default_factory=MemoryChainStore)
    market: FakeMarketReader = field(default_factory=lambda: FakeMarketReader(ManualClock(T0)))
    part: OutcomesPart = field(init=False)

    def __post_init__(self) -> None:
        self.restart()

    def restart(self) -> None:
        """重启进程：内存状态全丢，只剩库里的。"""
        self.part = OutcomesPart(
            self.store, self.market, self.rules, symbol="BTC", sentinel_version=VERSION,
            giveup_hold_ms=HOLD,
        )  # fmt: skip

    def feed(self, bars: Sequence[MktBar1m]) -> None:
        """行情库里补进一段分钟条；同一分钟以后来的为准。"""
        merged = {(b.venue, b.open_ms): b for b in (*self.market.bars, *bars)}
        self.market.bars = tuple(merged.values())

    def quote(self, now_ms: int) -> None:
        """只补最新一根：行情服务还在跑，更早的缺口另说。"""
        self.feed(ramp(now_ms - now_ms % MINUTE_MS - MINUTE_MS, 1))

    def at(self, now_ms: int, new: Sequence[SentinelEvent] = ()) -> SentinelStatsBlock:
        self.store.insert_sentinel_events(new)
        return self.part.build(now_ms)

    def settled_at(self, now_ms: int) -> SentinelStatsBlock:
        """行情连续正常满观察期之后的一轮。"""
        self.quote(now_ms - HOLD)
        self.at(now_ms - HOLD)
        self.quote(now_ms)
        return self.at(now_ms)

    def outcome(self, event: SentinelEvent, window_h: int) -> Outcome | None:
        found = [o for o in self.store.outcomes(event.rule_version)
                 if (o.event_id, o.window_h) == (event.id, window_h)]  # fmt: skip
        return found[0] if found else None

    def gave_up(self) -> dict[tuple[str, int], str]:
        return {(g.event_id, g.window_h): g.reason for g in self.store.outcome_giveups()}

    def registered(self) -> set[str]:
        return {e.event_id for e in self.store.pending_outcome_events(10**6, 2**60)}


def reopened(bar: MktBar1m, open_px: float) -> MktBar1m:
    """换掉开盘价。"""
    return replace(bar, open=open_px)
