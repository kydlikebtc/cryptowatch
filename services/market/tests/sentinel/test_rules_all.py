"""对全部规则都成立的性质：格式、措辞、纯度、缺数据时不出错。"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import market.sentinel as sentinel_pkg
from market.sentinel.registry import RuleSpec, default_registry
from market.sentinel.types import RULE_IDS, Candidate, EngineCfg

from .factories import MIN, T0, snapshot
from .scenarios import busy_round

SPECS = default_registry().specs
TRANSITION_RULES = (
    "box_breakout", "breakout_failed", "target_hit", "wave_phase", "pivot_confirmed",
    "basis_extreme", "new_trap", "trap_state", "cvd_divergence", "divergence_confirmed",
    "maxpain_shift", "data_health",  # 评审 S-09 / S-10 之后改为边沿触发
)  # fmt: skip
LEVEL_RULES = ("price_spike", "liq_burst", "spot_cvd_extreme")
INSTRUCTION_WORDS = (
    "买入", "卖出", "做多", "做空", "开仓", "平仓", "加仓", "减仓", "抄底", "逃顶",
    "止损", "止盈", "建议", "应该", "务必", "满仓",
)  # fmt: skip
FORCED_CLOSE = "被动平仓"
"""描述强平性质的固定说法（「以多头被动平仓为主」），说的是已经发生的事，不是指令。"""
IMPURE_MODULES = frozenset({
    "time", "datetime", "asyncio", "random", "os", "socket", "threading", "subprocess",
    "sqlite3", "sqlalchemy", "httpx", "requests", "aiohttp", "websockets",
})  # fmt: skip
OFF_LIMITS = ("market.runtime", "market.storage", "market.notify", "market.sources", "netkit")
TITLE_MAX = 30
LINE_MAX = 90


def _fired(cfg: EngineCfg) -> list[Candidate]:
    """整轮场景里各规则的候选，按注册顺序（直接调用规则函数，不经引擎）。"""
    prev, now = busy_round()
    return [c for spec in SPECS for c in spec.evaluate(now, prev, cfg.rule(spec.rule_id))]


def _texts(cand: Candidate) -> list[str]:
    return [cand.title, *cand.lines, *(part for pair in cand.kv for part in pair)]


def test_the_two_kinds_of_rule_cover_all_fifteen() -> None:
    assert sorted((*TRANSITION_RULES, *LEVEL_RULES)) == sorted(RULE_IDS)


def test_every_rule_fires_in_the_busy_round_in_registry_order(cfg: EngineCfg) -> None:
    fired = [c.rule_id for c in _fired(cfg)]
    assert list(dict.fromkeys(fired)) == list(RULE_IDS)
    assert fired.count("maxpain_shift") == 2  # 痛点与持仓各一条
    assert len(fired) == len(RULE_IDS) + 1


def test_candidates_are_well_formed(cfg: EngineCfg) -> None:
    fired = _fired(cfg)
    assert len({c.dedup_key for c in fired}) == len(fired)
    for cand in fired:
        assert cand.dedup_key.startswith(f"{cand.rule_id}:"), cand.dedup_key
        assert 0 < len(cand.title) <= TITLE_MAX, cand.title
        assert 1 <= len(cand.lines) <= 4, cand.rule_id
        assert all(0 < len(line) <= LINE_MAX for line in cand.lines), cand.lines
        assert any(ch.isdigit() for line in cand.lines for ch in line), cand.lines  # 要点带数值
        keys = [key for key, _ in cand.kv]
        assert keys, cand.rule_id
        assert len(set(keys)) == len(keys), keys
        assert all(text and "\n" not in text and text == text.strip() for text in _texts(cand))
        assert cand.price == 98_000.0


def test_wording_describes_and_never_instructs(cfg: EngineCfg) -> None:
    for cand in _fired(cfg):
        for text in _texts(cand):
            described = text.replace(FORCED_CLOSE, "")
            hits = [word for word in INSTRUCTION_WORDS if word in described]
            assert not hits, (cand.rule_id, text, hits)


def test_rules_are_deterministic_and_leave_inputs_alone(cfg: EngineCfg) -> None:
    before = busy_round()
    assert _fired(cfg) == _fired(cfg)
    assert busy_round() == before


@pytest.mark.parametrize("spec", SPECS, ids=lambda spec: spec.rule_id)
def test_rule_stays_quiet_and_does_not_raise_without_data(spec: RuleSpec, cfg: EngineCfg) -> None:
    """直接调用规则函数（不经引擎的异常兜底）：缺数据只能是空列表，不能抛。"""
    rule, empty, earlier = cfg.rule(spec.rule_id), snapshot(), snapshot(T0 - MIN)
    prev, now = busy_round()
    assert spec.evaluate(empty, None, rule) == []
    assert spec.evaluate(empty, earlier, rule) == []
    assert spec.evaluate(empty, now, rule) == []  # 上一轮有、这一轮全没了：不是事件
    assert isinstance(spec.evaluate(now, earlier, rule), list)
    assert isinstance(spec.evaluate(prev, now, rule), list)  # 时间倒着给也不抛


@pytest.mark.parametrize("rule_id", TRANSITION_RULES)
def test_transition_rules_report_nothing_right_after_a_restart(
    rule_id: str, cfg: EngineCfg
) -> None:
    """没有上一轮（进程刚启动）时，靠「变化」触发的规则不把存量当新事件。"""
    _, now = busy_round()
    assert default_registry().get(rule_id).evaluate(now, None, cfg.rule(rule_id)) == []


@pytest.mark.parametrize("rule_id", LEVEL_RULES)
def test_level_rules_do_not_look_at_the_previous_round(rule_id: str, cfg: EngineCfg) -> None:
    """靠去重键自带时刻 / 对象的规则，结果与上一轮无关——重启后照常工作，由引擎按键去重。"""
    prev, now = busy_round()
    evaluate, rule = default_registry().get(rule_id).evaluate, cfg.rule(rule_id)
    alone = evaluate(now, None, rule)
    assert alone
    assert alone == evaluate(now, prev, rule)


def _imported_modules(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_sentinel_sources_stay_away_from_clock_network_and_storage() -> None:
    root = Path(next(iter(sentinel_pkg.__path__)))
    sources = sorted(root.rglob("*.py"))
    assert len(sources) > len(RULE_IDS)
    for path in sources:
        modules = _imported_modules(path)
        impure = {name for name in modules if name.split(".")[0] in IMPURE_MODULES}
        outside = {name for name in modules if name.startswith(OFF_LIMITS)}
        assert not impure, (path.name, impure)
        assert not outside, (path.name, outside)


def test_each_rule_lives_in_its_own_module() -> None:
    for spec in SPECS:
        assert spec.evaluate.__module__ == f"market.sentinel.rules.{spec.rule_id}"
        assert spec.evaluate.__name__ == spec.rule_id
