"""`evaluate_rules`：对任意快照类型求值；停用 / 缺数据 / 出错的规则互不影响。"""

from __future__ import annotations

import logging

import pytest

from sentinelkit import Candidate, RuleCfg, evaluate_rules

from .kit_fakes import (
    ALL_KINDS,
    T0,
    FakeSnap,
    Kind,
    Rule,
    candidate,
    engine_cfg,
    events_named,
    registry,
    rule_cfg,
    spec,
)

PREV, NOW = FakeSnap(T0, 9.0), FakeSnap(T0 + 60_000, 11.0)


def _emit(*keys: str, rule_id: str) -> Rule:
    def evaluate(snap: FakeSnap, prev: FakeSnap | None, cfg: RuleCfg) -> list[Candidate]:
        return [candidate(rule_id, key) for key in keys]

    return evaluate


def _run(reg_specs: tuple = (), *, cfg=None, prev=PREV, available=ALL_KINDS):  # type: ignore[no-untyped-def,type-arg]
    return evaluate_rules(
        NOW,
        prev,
        cfg or engine_cfg(),
        registry(*reg_specs),
        ts_ms=NOW.now_ms,
        available=available,
    )


def test_rule_sees_both_snapshots_and_its_own_thresholds() -> None:
    assert [c.dedup_key for c in _run()] == ["above_line:10"]
    assert _run(prev=None) == []  # 靠状态变化触发的规则，刚启动时不出候选


def test_order_is_registry_then_rule() -> None:
    specs = (
        spec("other_rule", _emit("b", "a", rule_id="other_rule")),
        spec("above_line", _emit("z", rule_id="above_line")),
    )
    assert [c.dedup_key for c in _run(specs)] == ["other_rule:b", "other_rule:a", "above_line:z"]


def test_missing_data_kind_skips_the_rule_and_says_so(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    only: frozenset[Kind] = frozenset({"beta"})
    assert _run(available=only) == []
    (summary,) = events_named(caplog, "sentinel_rules_evaluated")
    assert summary["skipped"] == ["above_line"]
    assert summary["available"] == ["beta"]
    assert (summary["ts_ms"], summary["has_prev"]) == (NOW.now_ms, True)


def test_disabled_rule_is_skipped() -> None:
    cfg = engine_cfg(rules={"above_line": rule_cfg(enabled=False, params={"line": 10.0})})
    assert _run(cfg=cfg) == []


def test_rule_without_config_is_skipped_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    specs = (spec("not_in_file", _emit("a", rule_id="not_in_file")),)
    assert _run(specs) == []
    (warned,) = events_named(caplog, "sentinel_rule_not_configured")
    assert warned == {"rule_id": "not_in_file", "ts_ms": NOW.now_ms}


def test_failing_rule_only_loses_its_own_candidates(caplog: pytest.LogCaptureFixture) -> None:
    def boom(snap: FakeSnap, prev: FakeSnap | None, cfg: RuleCfg) -> list[Candidate]:
        raise ZeroDivisionError("基线为零")

    specs = (spec("other_rule", boom), spec("above_line", _emit("ok", rule_id="above_line")))
    assert [c.dedup_key for c in _run(specs)] == ["above_line:ok"]
    (failed,) = events_named(caplog, "sentinel_rule_failed")
    assert failed["rule_id"] == "other_rule"
    assert failed["error_type"] == "ZeroDivisionError"
    assert failed["ts_ms"] == NOW.now_ms


@pytest.mark.parametrize(
    "bad",
    [
        candidate("other_rule", "x"),  # 别的规则的标识
        Candidate("above_line", 0, "info", "t", (), (), "other_rule:x"),  # 键前缀不对
        Candidate("above_line", 0, "info", "t", (), (), "above_line:"),  # 冒号后面没有内容
        "不是候选",
    ],
)
def test_malformed_candidates_are_rejected(caplog: pytest.LogCaptureFixture, bad: object) -> None:
    def evaluate(snap: FakeSnap, prev: FakeSnap | None, cfg: RuleCfg) -> list[Candidate]:
        return [bad, candidate("above_line", "ok")]  # type: ignore[list-item]

    assert [c.dedup_key for c in _run((spec("above_line", evaluate),))] == ["above_line:ok"]
    assert len(events_named(caplog, "sentinel_candidate_rejected")) == 1
