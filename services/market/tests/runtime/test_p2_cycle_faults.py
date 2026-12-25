"""P2 接进主循环之后的各种故障：只丢出问题的那一块，P1 与主循环不受影响。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from contract import samples
from market.rules import MarketRules
from market.rules.structure_model import StructureRules
from market.runtime import compute
from market.runtime.p2.service import P2Service
from market.runtime.p2.states import load_states
from market.runtime.testing import ManualClock
from market.storage import StorageError
from market.storage.repo import MarketRepo

from .conftest import P2_MAIN_S, Relay
from .p2_fakes import FakeCalcs

MAIN_S = P2_MAIN_S
P1_MAIN = ["derivatives", "structure", "market", "ladder"]


async def test_one_failing_part_costs_only_its_own_block(
    make: Any, repo: MarketRepo, fake: FakeCalcs, relay: Relay, clock: ManualClock
) -> None:
    service = make(repo, fake)
    await service.run_cycle()
    relay.blocks.clear()
    clock.advance(900 * 1000)
    fake.broken = {"step_zigzag:small"}

    report = await service.run_cycle()

    assert report.failed == ("pivots",)
    assert "pivots" not in report.blocks
    assert {"range", "sentinels", *P1_MAIN} <= set(report.blocks)
    assert not report.ok  # 如实报告有部分失败


async def test_p2_failing_as_a_whole_leaves_p1_untouched(
    make: Any, repo: MarketRepo, fake: FakeCalcs, relay: Relay, clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch, ladder: list[Any],
) -> None:  # fmt: skip
    service = make(repo, fake)
    await service.run_cycle()
    relay.blocks.clear()
    assert service.p2 is not None

    def no_frame(now_ms: int, price: float | None) -> Any:
        raise StorageError("读不到 K 线")

    monkeypatch.setattr(service.p2.pipeline, "frames", replace_frame(no_frame))
    clock.advance(MAIN_S * 1000)
    report = await service.run_cycle()

    assert report.failed == ("range", "pivots", "sentinels")
    assert list(report.blocks) == P1_MAIN == relay.names()
    assert ladder[-1] is None  # 梯度图退回只含 P1 条目的版本


def replace_frame(frame: Any) -> Any:
    class Broken:
        def __init__(self) -> None:
            self.frame = frame

    return Broken()


async def test_ladder_falls_back_when_p2_items_cannot_be_built(
    make: Any, repo: MarketRepo, fake: FakeCalcs, clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch, rules: MarketRules, structure_rules: StructureRules,
) -> None:  # fmt: skip
    calls: list[tuple[str, str | None]] = []

    def build(price: Any, structure: Any, options: Any, deriv: Any, rules: Any,
              version: str, extras: Any = None) -> Any:  # fmt: skip
        calls.append((version, None if extras is None else extras.rule_version))
        if extras is not None:
            raise NotImplementedError
        return samples.build_ladder_block()

    monkeypatch.setattr(compute, "build_ladder_block", build)
    report = await make(repo, fake).run_cycle()
    # 两次都带行情规则的版本；结构规则的版本随 P2 输入走，退回时没有
    assert calls == [
        (rules.rule_version, structure_rules.rule_version),
        (rules.rule_version, None),
    ]
    assert report.ok
    assert "ladder" in report.blocks


async def test_p2_is_skipped_when_the_round_is_out_of_time(
    make: Any, repo: MarketRepo, fake: FakeCalcs, clock: ManualClock
) -> None:
    service = make(repo, fake)
    await service.run_cycle()
    clock.advance(MAIN_S * 1000)
    ticks = iter(range(0, 10_000, 1000))
    service = replace(service, monotonic=lambda: float(next(ticks)))  # 每问一次时间就过去很久
    report = await service.run_cycle()
    assert not {"range", "pivots", "sentinels"} & set(report.blocks)
    assert report.failed == ()


async def test_waiting_for_a_long_rebuild_does_not_eat_the_round_budget(
    make: Any, repo: MarketRepo, fake: FakeCalcs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`once` 要等状态重建完：库里历史一长就要几分钟，等完照样把每一块都算出来、发出去。"""
    service, now_s = make(repo, fake, wait=True), [0.0]
    service = replace(service, monotonic=lambda: now_s[0])
    real = P2Service.prepare

    async def slow(self: P2Service, now_ms: int, *, wait: bool) -> None:
        await real(self, now_ms, wait=wait)
        now_s[0] += 600.0

    monkeypatch.setattr(P2Service, "prepare", slow)
    report = await service.run_cycle()
    assert report.ok
    assert {"market", "derivatives", "structure", "range", "ladder"} <= set(report.blocks)


async def test_state_save_failures_are_survived_and_retried(
    make: Any, repo: MarketRepo, fake: FakeCalcs, clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch, structure_rules: StructureRules,
) -> None:  # fmt: skip
    service = make(repo, fake)
    real_save = repo.save_calc_states

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise StorageError("磁盘满了")

    monkeypatch.setattr(repo, "save_calc_states", refuse)
    report = await service.run_cycle()
    assert report.ok  # 状态没存上：内存里的照常用
    assert "range" in report.blocks
    assert load_states(repo, structure_rules) is None

    monkeypatch.setattr(repo, "save_calc_states", real_save)
    clock.advance(MAIN_S * 1000)
    await service.run_cycle()
    assert load_states(repo, structure_rules) is not None  # 下一轮补存

    def no_events(limit: int) -> Any:
        raise StorageError("读不到事件")

    monkeypatch.setattr(repo, "latest_sentinel_events", no_events)
    clock.advance(3 * MAIN_S * 1000)
    partial = await service.run_cycle()
    assert partial.failed == ("sentinels",)  # 事件流块拼不出来只少它一个
    assert "range" in partial.blocks
