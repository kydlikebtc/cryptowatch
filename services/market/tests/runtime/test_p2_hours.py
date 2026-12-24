"""停机补算把走过的每个整点那一步交出去（P4 用它补写缺的结构序列）；从零重建不交。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

import pytest

from market.rules.structure_model import StructureRules
from market.runtime.p2 import bootstrap
from market.runtime.p2.bootstrap import Bootstrap, Restored
from market.runtime.p2.frames import PERP, Frame
from market.runtime.p2.runner import Runner
from market.runtime.p2.states import save_meta, save_states
from market.runtime.p2.step import PART_TRAPS, StepOutput
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage.repo import MarketRepo

from .p2_fakes import HOUR, MIN, T0, FakeCalcs, seed_bars

MINUTES = 40 * 60 + 10
END = T0 + MINUTES * MIN  # 40:10
SPIKES = (*range(1700, 1760), *range(2200, 2260))


@dataclass
class Taken:
    """收下的整点：时刻、那一步的输出、当时看得到的最后一根 1h 条。"""

    hours: list[int] = field(default_factory=list)
    outs: list[StepOutput] = field(default_factory=list)
    last_close: list[int] = field(default_factory=list)
    error: Exception | None = None

    def __call__(self, frame: Frame, out: StepOutput) -> None:
        self.hours.append(frame.now_ms)
        self.outs.append(out)
        self.last_close.append(frame.bars("binance", PERP, "1h")[-1].close_ms)
        if self.error is not None:
            raise self.error


@pytest.fixture
def boot(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> Bootstrap:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    return Bootstrap(Runner(fake.calcs(), structure_rules, sentinel_cfg, "BTC"), repo, Tuning())


StopAt = Callable[[int], Restored]


@pytest.fixture
def stop_at(boot: Bootstrap, repo: MarketRepo, structure_rules: StructureRules) -> StopAt:
    """上一个进程跑到某一刻停下：状态与来历都在库里。"""

    def run(at_ms: int) -> Restored:
        restored = boot.restore(at_ms, fresh=True)
        assert restored is not None
        version = structure_rules.rule_version
        save_states(repo, restored.states, None, version, at_ms)
        save_meta(repo, replace(restored.meta, stepped_ms=at_ms), version, at_ms)
        return restored

    return run


def test_every_hour_of_the_outage_is_handed_over_once(boot: Bootstrap, stop_at: StopAt) -> None:
    stop_at(T0 + 36 * HOUR + 50 * MIN)
    taken = Taken()
    restored = replace(boot, on_hour=taken).restore(END)
    assert restored is not None
    assert restored.mode == "catchup"
    hours = [T0 + h * HOUR for h in (37, 38, 39, 40)]
    assert taken.hours == hours
    assert [out.now_ms for out in taken.outs] == hours
    assert taken.last_close == hours  # 只看得到收盘在整点及之前的 K 线


def test_a_rebuild_from_scratch_hands_over_nothing(boot: Bootstrap, stop_at: StopAt) -> None:
    taken = Taken()
    listening = replace(boot, on_hour=taken)
    first = listening.restore(END)  # 库里没有状态
    stop_at(T0 + 36 * HOUR)
    forced = listening.restore(END, fresh=True)  # 历史被往前回补之后
    assert first is not None
    assert forced is not None
    assert (first.mode, forced.mode, taken.hours) == ("fresh", "fresh", [])


@pytest.mark.parametrize(("minutes", "included"), [(0, True), (2, True), (14, True), (15, False)])
def test_the_hour_just_before_the_stop_is_included_while_its_state_is_intact(
    boot: Bootstrap, stop_at: StopAt, minutes: int, included: bool
) -> None:
    """停在整点后不久：那一格可能还没来得及写。再晚，状态里就有整点之后收盘的 K 线了。"""
    stop_at(T0 + 38 * HOUR + minutes * MIN)
    taken = Taken()
    assert replace(boot, on_hour=taken).restore(END) is not None
    expected = [38, 39, 40] if included else [39, 40]
    assert taken.hours == [T0 + h * HOUR for h in expected]


def test_the_hour_before_the_stop_waits_for_the_walk_that_moves_on(
    boot: Bootstrap, stop_at: StopAt
) -> None:
    """启动时没有网，先原地准备：那一格的数据多半没到齐，交出去写下就不会再改，留给网通后的补算。"""
    at_ms = T0 + 38 * HOUR + 2 * MIN
    stop_at(at_ms)
    taken = Taken()
    listening = replace(boot, on_hour=taken)
    assert listening.restore(at_ms) is not None
    assert taken.hours == []
    assert listening.restore(END) is not None
    assert taken.hours == [T0 + h * HOUR for h in (38, 39, 40)]


@pytest.mark.parametrize("oi_late", [True, False])
def test_traps_are_left_out_while_a_rebuild_for_late_open_interest_is_owed(
    boot: Bootstrap, stop_at: StopAt, repo: MarketRepo, structure_rules: StructureRules,
    oi_late: bool,
) -> None:  # fmt: skip
    """状态少了那几笔套单，据此算出的净占比是错的，又不会再改：宁可空着。"""
    at_ms, version = T0 + 38 * HOUR + 2 * MIN, structure_rules.rule_version
    meta = stop_at(at_ms).meta
    save_meta(repo, replace(meta, stepped_ms=at_ms, oi_late=oi_late), version, at_ms)
    taken = Taken()
    assert replace(boot, on_hour=taken).restore(END) is not None
    assert taken.hours == [T0 + h * HOUR for h in (38, 39, 40)]
    assert [out.traps is None for out in taken.outs] == [oi_late] * 3
    assert [PART_TRAPS in out.failed for out in taken.outs] == [oi_late] * 3
    assert all(out.range_4h is not None for out in taken.outs)


def test_listening_changes_nothing_about_the_restored_states(
    boot: Bootstrap, stop_at: StopAt, repo: MarketRepo
) -> None:
    stop_at(T0 + 36 * HOUR + 3 * MIN)
    before = repo.sentinel_events(0, 2**60)
    listened = replace(boot, on_hour=Taken()).restore(END)
    events = repo.sentinel_events(0, 2**60)
    plain = boot.restore(END)
    assert listened is not None
    assert plain is not None
    assert (listened.states, listened.prev, listened.meta) == (
        plain.states, plain.prev, plain.meta,
    )  # fmt: skip
    assert listened.steps == plain.steps
    assert repo.sentinel_events(0, 2**60) == events
    assert len(events) >= len(before)


def test_a_broken_listener_never_stops_the_restore(
    boot: Bootstrap, stop_at: StopAt, caplog: pytest.LogCaptureFixture
) -> None:
    stop_at(T0 + 38 * HOUR + 30 * MIN)
    taken = Taken(error=RuntimeError("补格坏了"))
    restored = replace(boot, on_hour=taken).restore(END)
    assert restored is not None
    assert restored.meta.stepped_ms == T0 + 40 * HOUR
    assert len(taken.hours) == 2
    assert "p2_hour_listener_failed" in caplog.text


def test_a_failed_side_run_never_stops_the_restore(
    boot: Bootstrap, stop_at: StopAt, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """停机前那个整点要旁路重算一步：它只为补格，出错就少补那一格，恢复本身照走。"""
    stop_at(T0 + 38 * HOUR + 2 * MIN)

    def broken(*_: object, **__: object) -> Runner:
        raise RuntimeError("旁路算坏了")

    taken = Taken()
    monkeypatch.setattr(bootstrap, "Runner", broken)
    restored = replace(boot, on_hour=taken).restore(END)
    assert restored is not None
    assert taken.hours == [T0 + 39 * HOUR, T0 + 40 * HOUR]
    assert "p2_last_hour_failed" in caplog.text
