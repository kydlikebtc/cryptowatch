"""事后表现任务测试的造数工具：哨兵事件、1m 条、任务与依赖的一套装配。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from contract import SentinelEvent, SentinelStatsBlock, sentinel_event_id
from market.config import Settings
from market.domain import Bar1m
from market.p4.api import CycleCtx, JobResult, P4Deps
from market.p4.outcomes_job import OutcomesJob, build_job
from market.p4.reader import MarketReader, ReaderParams
from market.p4.storage import P4Store
from market.runtime.p2.step import StepOutput
from market.storage.repo import MarketRepo
from quant.outcomes import Outcome
from quant.rules import read_rules

from ..helpers import HOUR, MIN, SYMBOL, T0, bar

PARAMS = ReaderParams(own_min_coverage=0.9, basis_step_ms=5 * MIN, stable_delay_ms=6 * HOUR)
VERSION = "sentinel-rules-v2"
BLOCK = "sentinel_stats"
SETTLE = 15 * MIN
TRIGGER = T0 + 7 * MIN + 20_000
"""一条 15m 条中间的触发时刻。"""


def sentinel(ts_ms: int, key: str = "spike", **changes: Any) -> SentinelEvent:
    """一条哨兵事件；`changes` 覆盖任意字段。"""
    fields: dict[str, Any] = {
        "id": sentinel_event_id(key, ts_ms), "ts_ms": ts_ms, "cat": "market",
        "rule_id": "price_spike", "rule_version": VERSION, "dir": 1, "severity": "warn",
        "price": 100_000.0, "title": "测试事件", "lines": (), "context": None, "kv": (),
        "dedup_key": key,
    }  # fmt: skip
    return SentinelEvent(**{**fields, **changes})


def flat(start_ms: int, end_ms: int, price: float = 100_000.0) -> list[Bar1m]:
    """`[start_ms, end_ms)` 每分钟一根、收盘不动的条（高低各离收盘 1 美元）。"""
    return [bar(ts, price) for ts in range(start_ms, end_ms, MIN)]


def step(now_ms: int) -> StepOutput:
    """P2 已就绪的标志；任务只看它在不在。"""
    return StepOutput(now_ms, 1.0)


@dataclass
class Rig:
    """一套任务 + 依赖；`run` 相当于主循环里的一轮。"""

    repo: MarketRepo
    store: P4Store
    settings: Settings
    job: OutcomesJob = field(init=False)

    def __post_init__(self) -> None:
        self.restart()

    def restart(self) -> None:
        """重启进程：内存状态全丢，只剩库里的。"""
        self.job = build_job(self.settings, self.store)

    def deps(self, now_ms: int) -> P4Deps:
        reader = MarketReader(self.repo, self.store, SYMBOL, now_ms, PARAMS)
        return P4Deps(self.store, reader, None, self.settings, self.repo)

    def run(
        self, now_ms: int, new: Sequence[SentinelEvent] = (), *, ready: bool = True
    ) -> JobResult:
        """跑一轮；新事件先进 P2 的事件表（线上就是这个顺序）。"""
        self.repo.insert_sentinel_events(new)
        assert self.job.due(now_ms)
        ctx = CycleCtx(now_ms, {}, step(now_ms) if ready else None, tuple(new))
        return self.job.run(ctx, self.deps(now_ms))

    def block(
        self, now_ms: int, new: Sequence[SentinelEvent] = (), *, ready: bool = True
    ) -> SentinelStatsBlock:
        """跑一轮并取出块；这一轮没出块就失败。"""
        result = self.run(now_ms, new, ready=ready)
        assert set(result.extra) == {BLOCK}, "这一轮应该出块"
        return cast(SentinelStatsBlock, result.extra[BLOCK])

    def fresh_block(self, now_ms: int, *, ready: bool = True) -> SentinelStatsBlock:
        """重启后立刻跑一轮：不等周期，直接拿到此刻的块。"""
        self.restart()
        return self.block(now_ms, ready=ready)

    def feed(self, now_ms: int) -> None:
        """行情跟得上：库里有刚收盘的那根 1m 条。"""
        self.repo.upsert_bars_1m([bar(now_ms // MIN * MIN - MIN, 100_000.0)])

    def outcome(self, event: SentinelEvent, window_h: int) -> Outcome | None:
        found = [o for o in self.store.outcomes()
                 if (o.event_id, o.window_h) == (event.id, window_h)]  # fmt: skip
        return found[0] if found else None

    def gave_up(self) -> dict[tuple[str, int], str]:
        return {(g.event_id, g.window_h): g.reason for g in self.store.giveups()}

    def registered(self) -> set[str]:
        return {event.event_id for event in self.store.outcome_events(0, 2**60)}


def due(ts_ms: int, window_h: int) -> int:
    """最早可以回填的时刻。"""
    return ts_ms + window_h * HOUR + SETTLE


def many(
    count: int, *, start: int = TRIGGER, gap: int = 2 * HOUR, **changes: Any
) -> list[SentinelEvent]:
    """`count` 条同一规则的事件，间隔 `gap`。"""
    return [sentinel(start + i * gap, f"k{i}", **changes) for i in range(count)]


def with_rules(settings: Settings, folder: Path, **changes: object) -> Settings:
    data = {**read_rules("outcomes_v1.json"), **changes}
    (folder / "outcomes_v1.json").write_text(json.dumps(data), encoding="utf-8")
    return settings.model_copy(update={"p4_rules_dir": folder})


__all__ = [
    "BLOCK",
    "SETTLE",
    "TRIGGER",
    "VERSION",
    "Rig",
    "due",
    "flat",
    "many",
    "sentinel",
    "step",
    "with_rules",
]
