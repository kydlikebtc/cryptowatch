"""哨兵规则注册表：15 条规则齐全、按模块顺序、缺数据种类时跳过而不是报错。"""

from __future__ import annotations

import sys
import types

import pytest

from contract import SENTINEL_CATS
from market.rules.p2 import load_sentinel_rules
from market.sentinel import registry as registry_module
from market.sentinel.registry import (
    RULE_MODULES,
    Registry,
    RegistryError,
    RuleSpec,
    default_registry,
)
from market.sentinel.types import DATA_KINDS, RULE_IDS, Candidate, DataKind, RuleCfg, Snapshot


def _noop(snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg) -> list[Candidate]:
    return []


def _spec(rule_id: str, needs: frozenset[str] = frozenset()) -> RuleSpec:
    return RuleSpec(rule_id, "market", needs, (), _noop)  # type: ignore[arg-type]


def test_default_registry_covers_all_fifteen_rules() -> None:
    registry = default_registry()
    assert set(registry.rule_ids) == set(RULE_IDS)
    assert len(registry.specs) == 15
    assert RULE_MODULES == SENTINEL_CATS
    cats = [spec.cat for spec in registry.specs]
    assert cats == sorted(cats, key=RULE_MODULES.index)  # 按模块（类别）顺序注册
    for spec in registry.specs:
        assert spec.needs <= set(DATA_KINDS)
        assert spec.evaluate.__doc__, spec.rule_id


def test_rule_params_declared_in_registry_exist_in_rule_file() -> None:
    cfg = load_sentinel_rules()
    for spec in default_registry().specs:
        for name in spec.params:
            assert isinstance(cfg.rule(spec.rule_id).param(name), float)


def test_runnable_and_skipped_partition_by_available_data() -> None:
    registry = default_registry()
    everything = frozenset(DATA_KINDS)
    assert registry.runnable(everything) == registry.specs
    assert registry.skipped(everything) == ()
    only: frozenset[DataKind] = frozenset({"structure"})
    runnable = {s.rule_id for s in registry.runnable(only)}
    assert runnable == {s.rule_id for s in registry.specs if s.needs <= only}
    assert "box_breakout" in runnable
    assert "liq_burst" in registry.skipped(only)
    assert runnable | set(registry.skipped(only)) == set(RULE_IDS)
    assert registry.runnable(frozenset()) == tuple(s for s in registry.specs if not s.needs)


def test_get_and_duplicate_and_unknown() -> None:
    registry = Registry([_spec("a"), _spec("b", frozenset({"liq"}))])
    assert registry.get("b").needs == {"liq"}
    assert registry.rule_ids == ("a", "b")
    with pytest.raises(RegistryError, match="未注册的规则"):
        registry.get("c")
    with pytest.raises(RegistryError, match="规则标识重复"):
        Registry([_spec("a"), _spec("a")])


def test_module_without_rules_tuple_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = types.ModuleType("market.sentinel.rules.system")
    broken.RULES = [_spec("data_health")]  # type: ignore[attr-defined]  # 不是 tuple
    monkeypatch.setitem(sys.modules, "market.sentinel.rules.system", broken)
    with pytest.raises(RegistryError, match="必须导出 RULES"):
        default_registry()


def test_registry_must_match_rule_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry_module, "RULE_MODULES", ("structure",))
    with pytest.raises(RegistryError, match="不一致"):
        default_registry()
