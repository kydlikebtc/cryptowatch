"""注册表、事件流区块、文案格式化、再导出助手。"""

from __future__ import annotations

import dataclasses

import pytest

from contract import SENTINEL_CATS
from sentinelkit import (
    Candidate,
    Evaluate,
    RegistryError,
    build_sentinels_block,
    sort_events,
)
from sentinelkit.reexport import rehome
from sentinelkit.texts import dir_word, fmt_hours, fmt_mult, fmt_pct, fmt_usd, fmt_usd_m

from .kit_fakes import (
    ALL_KINDS,
    MIN,
    T0,
    FakeSnap,
    H,
    Kind,
    above_line,
    engine_cfg,
    event,
    registry,
    spec,
)

NOW = T0 + 12 * H


# ---------------------------------------------------------------- 注册表
def test_registry_keeps_order_and_lists_required_params() -> None:
    reg = registry()
    assert reg.rule_ids == ("above_line", "other_rule")
    assert [s.rule_id for s in reg.specs] == ["above_line", "other_rule"]
    assert dict(reg.required_params) == {
        "above_line": frozenset({"line"}),
        "other_rule": frozenset(),
    }
    assert reg.get("other_rule").cat == "market"


def test_runnable_and_skipped_partition_by_available_kinds() -> None:
    reg = registry()
    beta: frozenset[Kind] = frozenset({"beta"})
    assert reg.runnable(ALL_KINDS) == reg.specs
    assert reg.skipped(ALL_KINDS) == ()
    assert [s.rule_id for s in reg.runnable(beta)] == ["other_rule"]
    assert reg.skipped(beta) == ("above_line",)


def test_duplicate_and_unknown_rules_are_errors() -> None:
    with pytest.raises(RegistryError, match="规则标识重复"):
        registry(spec("a"), spec("a"))
    with pytest.raises(RegistryError, match="未注册的规则"):
        registry().get("nope")


def test_evaluate_protocol_accepts_plain_functions() -> None:
    rule: Evaluate[FakeSnap] = above_line
    assert rule(FakeSnap(T0), None, engine_cfg().rule("above_line")) == []


def test_value_types_are_immutable() -> None:
    cand = Candidate("a", 0, "info", "t", (), (), "a:1")
    with pytest.raises(dataclasses.FrozenInstanceError):
        cand.title = "x"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec("a").cat = "market"  # type: ignore[misc]


# ---------------------------------------------------------------- 区块
def test_block_orders_caps_and_counts() -> None:
    cfg = engine_cfg(engine={"block_events": 3})
    events = [event("above_line", str(i), NOW - i * MIN) for i in range(6)]
    old = event("other_rule", "old", NOW - 24 * H - 1, cat="market")
    edge = event("other_rule", "edge", NOW - 24 * H, cat="market")
    block = build_sentinels_block([*events, old, edge, events[0]], NOW, cfg)
    assert [e.ts_ms for e in block.events] == [NOW, NOW - MIN, NOW - 2 * MIN]
    assert tuple(c.cat for c in block.counts_24h) == SENTINEL_CATS
    counts = {c.cat: c.n for c in block.counts_24h}
    assert (counts["positioning"], counts["market"]) == (6, 1)  # 重复 id 只算一次，窗口左端含
    assert block.counts_24h[0].name == "类别-structure"
    assert block.rule_version == "kit-test-v1"
    assert build_sentinels_block([], NOW, cfg).events == ()


def test_sort_events_breaks_ties_by_id() -> None:
    same = [event("above_line", key, NOW) for key in "cab"]
    ordered = sort_events([event("above_line", "late", NOW - 1), *same])
    assert [e.id for e in ordered[:3]] == sorted(e.id for e in same)
    assert ordered[-1].dedup_key == "above_line:late"


# ---------------------------------------------------------------- 文案与再导出
def test_number_formats() -> None:
    assert (fmt_usd(97_275.4), fmt_usd(0.52)) == ("97,275", "0.52")
    assert (fmt_pct(1.84), fmt_pct(-0.9, 1)) == ("+1.84%", "-0.9%")
    assert fmt_mult(1.8249) == "1.82 倍"
    assert fmt_usd_m(18_400_000) == "$18.4M"
    assert (fmt_hours(6), fmt_hours(1.5)) == ("6 小时", "1.5 小时")
    assert [dir_word(d) for d in (1, -1, 0)] == ["向上", "向下", ""]


def test_rehome_only_changes_the_reported_module() -> None:
    @dataclasses.dataclass(frozen=True)
    class Moved:
        value: int

    before = Moved(1)
    rehome("some.public.path", Moved)
    assert Moved.__module__ == "some.public.path"
    assert before == Moved(1)
    assert [f.name for f in dataclasses.fields(Moved)] == ["value"]
