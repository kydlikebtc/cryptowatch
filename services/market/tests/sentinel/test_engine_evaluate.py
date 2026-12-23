"""引擎 `evaluate_rules`：按注册顺序求值、跳过停用 / 缺数据的规则、单条规则出错互不影响。"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from market.sentinel.engine import evaluate_rules
from market.sentinel.registry import Registry, RuleSpec, default_registry
from market.sentinel.types import DATA_KINDS, Candidate, DataKind, EngineCfg, RuleCfg, Snapshot

from .factories import T0, candidate, snapshot, with_rule

Evaluate = Callable[[Snapshot, Snapshot | None, RuleCfg], list[Candidate]]


def _emit(*keys: str, rule_id: str) -> Evaluate:
    def evaluate(snap: Snapshot, prev: Snapshot | None, rule_cfg: RuleCfg) -> list[Candidate]:
        return [candidate(rule_id, key) for key in keys]

    return evaluate


def _spec(rule_id: str, evaluate: Evaluate, needs: frozenset[DataKind] = frozenset()) -> RuleSpec:
    return RuleSpec(rule_id, "structure", needs, frozenset(), evaluate)


def test_candidates_follow_registry_order_then_rule_order(cfg: EngineCfg) -> None:
    registry = Registry(
        [
            _spec("target_hit", _emit("b", "a", rule_id="target_hit")),
            _spec("box_breakout", _emit("z", rule_id="box_breakout")),
        ]
    )
    got = evaluate_rules(snapshot(), None, cfg, registry)
    assert [c.dedup_key for c in got] == ["target_hit:b", "target_hit:a", "box_breakout:z"]


def test_rule_receives_both_snapshots_and_its_own_config(cfg: EngineCfg) -> None:
    seen: list[tuple[Snapshot, Snapshot | None, RuleCfg]] = []

    def spy(snap: Snapshot, prev: Snapshot | None, rule_cfg: RuleCfg) -> list[Candidate]:
        seen.append((snap, prev, rule_cfg))
        return []

    now, prev = snapshot(T0 + 60_000), snapshot(T0)
    assert evaluate_rules(now, prev, cfg, Registry([_spec("price_spike", spy)])) == []
    assert seen == [(now, prev, cfg.rule("price_spike"))]


def test_disabled_rule_is_skipped(cfg: EngineCfg) -> None:
    off = with_rule(cfg, "target_hit", enabled=False)
    registry = Registry(
        [
            _spec("target_hit", _emit("a", rule_id="target_hit")),
            _spec("box_breakout", _emit("b", rule_id="box_breakout")),
        ]
    )
    assert [c.rule_id for c in evaluate_rules(snapshot(), None, off, registry)] == ["box_breakout"]


def test_rule_missing_its_data_kind_is_skipped(cfg: EngineCfg) -> None:
    registry = Registry(
        [
            _spec("liq_burst", _emit("a", rule_id="liq_burst"), frozenset({"liq"})),
            _spec("box_breakout", _emit("b", rule_id="box_breakout"), frozenset({"structure"})),
        ]
    )
    replay = snapshot(available=frozenset({"structure", "bars"}))
    assert [c.rule_id for c in evaluate_rules(replay, None, cfg, registry)] == ["box_breakout"]


def test_failing_rule_only_loses_its_own_candidates(cfg: EngineCfg) -> None:
    def boom(snap: Snapshot, prev: Snapshot | None, rule_cfg: RuleCfg) -> list[Candidate]:
        raise ZeroDivisionError("基线为零")

    registry = Registry(
        [
            _spec("target_hit", _emit("a", rule_id="target_hit")),
            _spec("wave_phase", boom),
            _spec("box_breakout", _emit("b", rule_id="box_breakout")),
        ]
    )
    got = evaluate_rules(snapshot(), None, cfg, registry)
    assert [c.rule_id for c in got] == ["target_hit", "box_breakout"]


@pytest.mark.parametrize(
    "bad",
    [
        candidate("box_breakout", "x"),  # 别的规则的 rule_id
        Candidate("target_hit", 0, "info", "t", (), (), "box_breakout:x"),  # 键前缀不对
        Candidate("target_hit", 0, "info", "t", (), (), "target_hit"),  # 键里没有内容
    ],
)
def test_candidate_with_foreign_rule_id_or_key_is_dropped(cfg: EngineCfg, bad: Candidate) -> None:
    def evaluate(snap: Snapshot, prev: Snapshot | None, rule_cfg: RuleCfg) -> list[Candidate]:
        return [bad, candidate("target_hit", "ok")]

    got = evaluate_rules(snapshot(), None, cfg, Registry([_spec("target_hit", evaluate)]))
    assert [c.dedup_key for c in got] == ["target_hit:ok"]


def test_rule_absent_from_rule_file_is_skipped(cfg: EngineCfg) -> None:
    registry = Registry(
        [
            _spec("not_in_file", _emit("a", rule_id="not_in_file")),
            _spec("box_breakout", _emit("b", rule_id="box_breakout")),
        ]
    )
    assert [c.rule_id for c in evaluate_rules(snapshot(), None, cfg, registry)] == ["box_breakout"]


def test_rule_returning_garbage_is_contained(cfg: EngineCfg) -> None:
    def garbage(snap: Snapshot, prev: Snapshot | None, rule_cfg: RuleCfg) -> list[Candidate]:
        return None  # type: ignore[return-value]

    registry = Registry(
        [_spec("wave_phase", garbage), _spec("box_breakout", _emit("b", rule_id="box_breakout"))]
    )
    assert [c.rule_id for c in evaluate_rules(snapshot(), None, cfg, registry)] == ["box_breakout"]


def test_default_registry_on_an_empty_snapshot_yields_nothing(cfg: EngineCfg) -> None:
    """全部 15 条真实规则对「什么数据都没有」的快照都返回空，不抛异常。"""
    registry = default_registry()
    empty = snapshot(price=None, available=DATA_KINDS)
    assert evaluate_rules(empty, None, cfg, registry) == []
    assert evaluate_rules(empty, empty, cfg, registry) == []
    assert evaluate_rules(snapshot(available=frozenset()), None, cfg, registry) == []
