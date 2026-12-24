"""两份规则文件并行：各算各的限额，写同一张表、一次写完；没有宏观配置时与以前完全一样。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from contract import SentinelEvent, sentinel_event_id
from market.rules.macro_sentinels import load_macro_sentinel_rules
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.events import MemoryEventLog, StoreEventLog
from market.runtime.p2.frames import Frame
from market.runtime.p2.runner import PART_SENTINELS, RoundResult, Runner
from market.runtime.p2.snapshot import Extras
from market.runtime.p2.states import init_states
from market.sentinel.macro_facts import MacroFacts
from market.sentinel.types import Candidate, EngineCfg, Snapshot
from market.storage.repo import MarketRepo

from ..sentinel.macro_factories import macro_event
from .p2_fakes import DAY, MIN, T0, FakeCalcs

NOW = T0 + DAY
RELEASE = NOW + 20 * MIN
FACTS = MacroFacts((macro_event("nfp", RELEASE), macro_event("cpi", RELEASE + 5 * MIN)))


@pytest.fixture
def macro(sentinel_cfg: EngineCfg) -> EngineCfg:
    return load_macro_sentinel_rules(sentinel_cfg)


def limited(cfg: EngineCfg, per_round: int, per_hour: int) -> EngineCfg:
    limits = {"max_per_round": per_round, "max_per_hour": per_hour}
    return cfg.model_copy(update={"engine": cfg.engine.model_copy(update=limits)})


def spike(key: str) -> Candidate:
    return Candidate(
        "price_spike", 1, "warn", "15 分钟急涨", ("要点 1",), (), f"price_spike:{key}", 1.0
    )


def stored(rule_id: str, key: str, ts_ms: int) -> SentinelEvent:
    dedup_key = f"{rule_id}:{key}"
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, ts_ms), ts_ms=ts_ms, cat="market", rule_id=rule_id,
        rule_version="v", dir=0, severity="warn", price=1.0, title="旧", lines=(), context=None,
        kv=(), dedup_key=dedup_key,
    )  # fmt: skip


class Bench:
    """假计算器 + 真引擎；主规则那一组的候选由测试指定，宏观组用真实规则求值。"""

    def __init__(
        self, fake: FakeCalcs, rules: StructureRules, cfg: EngineCfg, macro: EngineCfg | None,
        spikes: int = 0,
    ) -> None:  # fmt: skip
        real = default_calcs()

        def evaluate(snapshot: Snapshot, prev: Any, used: EngineCfg, registry: Any) -> Any:
            if "price_spike" in used.rules:
                return [spike(str(i)) for i in range(spikes)]
            return real.evaluate_rules(snapshot, prev, used, registry)

        self.calcs = replace(
            fake.calcs(), evaluate_rules=evaluate, run_engine=real.run_engine,
            macro_registry=real.macro_registry,
        )  # fmt: skip
        self.runner = Runner(self.calcs, rules, cfg, "BTC", macro=macro)

    def run(self, log: Any, *, now_ms: int = NOW, facts: MacroFacts | None = FACTS) -> RoundResult:
        frame = Frame(now_ms, 97_000.0, lambda *a: (), lambda s: (), lambda v: (), None, ())
        extras = Extras(macro=facts, kinds=frozenset() if facts is None else frozenset({"macro"}))
        return self.runner.run(
            init_states(self.calcs, self.runner.rules), frame, extras, None, log,
            isolate=True, eager_profile=False,
        )  # fmt: skip


def rules_of(result: RoundResult) -> list[str]:
    return [event.rule_id for event in result.events]


def test_both_groups_write_to_the_same_table_with_their_own_versions(
    repo: MarketRepo, fake: FakeCalcs, structure_rules: StructureRules, sentinel_cfg: EngineCfg,
    macro: EngineCfg,
) -> None:  # fmt: skip
    bench = Bench(fake, structure_rules, sentinel_cfg, macro, spikes=1)
    result = bench.run(StoreEventLog(repo))
    assert result.failed == ()
    assert rules_of(result) == ["price_spike", "macro_upcoming", "macro_upcoming"]
    versions = {(e.rule_id, e.rule_version) for e in repo.sentinel_events(0, 2**60)}
    assert versions == {
        ("price_spike", sentinel_cfg.rule_version), ("macro_upcoming", macro.rule_version),
    }  # fmt: skip
    assert rules_of(bench.run(StoreEventLog(repo), now_ms=NOW + MIN)) == []  # 都已记过


def test_a_full_main_group_never_crowds_out_the_macro_group(
    fake: FakeCalcs, structure_rules: StructureRules, sentinel_cfg: EngineCfg, macro: EngineCfg
) -> None:
    log = MemoryEventLog()
    log.add([stored("liq_burst", str(i), NOW - (i + 1) * MIN) for i in range(30)])
    bench = Bench(fake, structure_rules, sentinel_cfg, macro, spikes=20)
    # 主规则组的小时名额已满：它自己一条也出不来，宏观的两条照出
    assert rules_of(bench.run(log)) == ["macro_upcoming", "macro_upcoming"]

    roomy = Bench(fake, structure_rules, limited(sentinel_cfg, 8, 60), macro, spikes=20)
    fresh = MemoryEventLog()
    assert rules_of(roomy.run(fresh)).count("price_spike") == 8  # 每轮上限也各算各的
    assert len(fresh.events) == 10


def test_a_full_macro_group_never_crowds_out_the_main_group(
    fake: FakeCalcs, structure_rules: StructureRules, sentinel_cfg: EngineCfg, macro: EngineCfg
) -> None:
    log = MemoryEventLog()
    log.add([stored("macro_upcoming", str(i), NOW - (i + 1) * MIN) for i in range(5)])
    tight = Bench(
        fake, structure_rules, limited(sentinel_cfg, 2, 2), limited(macro, 1, 6), spikes=2
    )
    # 库里 5 条宏观事件不占主规则组的 2 个名额；宏观组只剩 1 个名额
    assert rules_of(tight.run(log)) == ["price_spike", "price_spike", "macro_upcoming"]


def test_without_macro_rules_or_macro_data_nothing_changes(
    fake: FakeCalcs, structure_rules: StructureRules, sentinel_cfg: EngineCfg, macro: EngineCfg
) -> None:
    off = Bench(fake, structure_rules, sentinel_cfg, None, spikes=1).run(MemoryEventLog())
    quiet = Bench(fake, structure_rules, sentinel_cfg, macro, spikes=1).run(
        MemoryEventLog(), facts=None
    )
    assert rules_of(off) == rules_of(quiet) == ["price_spike"]
    assert off.events == quiet.events


def test_events_saved_before_a_write_failure_are_still_handed_over(
    repo: MarketRepo, fake: FakeCalcs, structure_rules: StructureRules, sentinel_cfg: EngineCfg,
    macro: EngineCfg, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """写到宏观那几条时库坏了：前一组已经写进去的仍要交给推送，下一轮补上没写成的。"""
    real = repo.insert_sentinel_events

    def flaky(events: Any) -> int:
        if events[0].rule_id == "macro_upcoming":
            raise RuntimeError("磁盘满了")
        return real(events)

    monkeypatch.setattr(repo, "insert_sentinel_events", flaky)
    bench = Bench(fake, structure_rules, sentinel_cfg, macro, spikes=1)
    broken = bench.run(StoreEventLog(repo))
    assert broken.failed[-1] == PART_SENTINELS
    assert rules_of(broken) == ["price_spike"]
    monkeypatch.setattr(repo, "insert_sentinel_events", real)
    assert rules_of(bench.run(StoreEventLog(repo), now_ms=NOW + MIN)) == ["macro_upcoming"] * 2
