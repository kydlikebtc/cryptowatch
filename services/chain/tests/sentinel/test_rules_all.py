"""对全部规则都成立的性质：注册信息、格式、措辞、纯度、缺数据时不出错。"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import chain.sentinel as sentinel_pkg
import chain.sentinel.registry as registry_module
from chain.rules.chain_sentinels import CHAIN_RULE_CATS, CHAIN_RULE_IDS, CHAIN_RULE_PARAMS
from chain.sentinel import ChainDataKind, ChainSnapshot, default_registry
from chain.testing import assert_no_full_address
from sentinelkit import Candidate, EngineCfg, RegistryError, RuleSpec

from .factories import MIN, NOW, bare, snap
from .scenarios import busy_round

SPECS = default_registry().specs
NEEDS: dict[str, set[str]] = {
    "hl_smart_move": {"hl"}, "hl_smart_adjust": {"hl"},
    "hl_whale_liq": {"hl"}, "hl_liq_magnet": {"hl"},
    "hl_liq_wall_near": {"hl"}, "cex_batch_new": {"cex"}, "cex_batch_state": {"cex"},
    "cex_tilt_consensus": {"cex"}, "liq_est_sweep": {"liq_est"},
    "big_taker_trade": {"big_trades"}, "chain_data_health": {"health"},
}  # fmt: skip
LEVEL_RULES = ("hl_liq_wall_near", "big_taker_trade")
TRANSITION_RULES = tuple(rule_id for rule_id in CHAIN_RULE_IDS if rule_id not in LEVEL_RULES)
INSTRUCTION_WORDS = ("建议", "应该", "务必", "满仓", "抄底", "逃顶", "跟单", "必涨", "必跌")
IMPURE_MODULES = frozenset({
    "time", "asyncio", "random", "os", "socket", "threading", "subprocess", "sqlite3",
    "sqlalchemy", "httpx", "requests", "aiohttp", "websockets", "netkit",
})  # fmt: skip
OFF_LIMITS = (
    "chain.ports", "chain.config", "chain.collectors", "chain.storage", "chain.marketdb",
    "chain.runtime", "chain.universe", "chain.profile", "chain.calc", "chain.testing",
)  # fmt: skip
TITLE_MAX = 30
LINE_MAX = 90


def _fired(cfg: EngineCfg) -> list[Candidate]:
    prev, now = busy_round()
    return [c for spec in SPECS for c in spec.evaluate(now, prev, cfg.rule(spec.rule_id))]


def _texts(cand: Candidate) -> list[str]:
    return [cand.title, *cand.lines, *(part for pair in cand.kv for part in pair)]


def test_registry_matches_the_rule_file_tables() -> None:
    registry = default_registry()
    assert registry.rule_ids == CHAIN_RULE_IDS
    assert dict(registry.required_params) == dict(CHAIN_RULE_PARAMS)
    for spec in registry.specs:
        assert spec.cat == CHAIN_RULE_CATS[spec.rule_id]
        assert spec.needs == NEEDS[spec.rule_id]
        assert spec.evaluate.__name__ == spec.rule_id


def test_registry_refuses_to_start_when_the_tables_disagree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(registry_module, "CHAIN_RULE_IDS", (*CHAIN_RULE_IDS, "ghost"))
    with pytest.raises(RegistryError, match="ghost"):
        default_registry()


def test_every_rule_fires_once_in_the_busy_round(cfg: EngineCfg) -> None:
    assert tuple(c.rule_id for c in _fired(cfg)) == CHAIN_RULE_IDS


def test_candidates_are_well_formed(cfg: EngineCfg) -> None:
    for cand in _fired(cfg):
        assert cand.dedup_key.startswith(f"{cand.rule_id}:")
        assert 0 < len(cand.title) <= TITLE_MAX, cand.title
        assert 1 <= len(cand.lines) <= 4, cand.rule_id
        assert all(0 < len(line) <= LINE_MAX for line in cand.lines), cand.lines
        keys = [key for key, _ in cand.kv]
        assert keys
        assert len(set(keys)) == len(keys), keys
        assert all(text and "\n" not in text and text == text.strip() for text in _texts(cand))


def test_wording_describes_and_never_instructs(cfg: EngineCfg) -> None:
    for cand in _fired(cfg):
        for text in _texts(cand):
            assert not [word for word in INSTRUCTION_WORDS if word in text], (cand.rule_id, text)
            assert_no_full_address(text)


@pytest.mark.parametrize(
    ("rule_ids", "basis"),
    [
        (
            (
                "hl_smart_move",
                "hl_smart_adjust",
                "hl_whale_liq",
                "hl_liq_magnet",
                "hl_liq_wall_near",
            ),
            "实测",
        ),
        (("cex_batch_new", "cex_batch_state"), "估算"),
        (("cex_tilt_consensus",), "比例"),
        (("liq_est_sweep",), "模型估算"),
    ],
)
def test_every_event_states_its_basis(
    cfg: EngineCfg, rule_ids: tuple[str, ...], basis: str
) -> None:
    """实测与估算分开写明口径（规格通用约定）。"""
    found = {c.rule_id: dict(c.kv).get("口径", "") for c in _fired(cfg)}
    assert all(basis in found[rule_id] for rule_id in rule_ids)


def test_rules_are_deterministic_and_leave_inputs_alone(cfg: EngineCfg) -> None:
    before = busy_round()
    assert _fired(cfg) == _fired(cfg)
    assert busy_round() == before


@pytest.mark.parametrize("spec", SPECS, ids=lambda spec: spec.rule_id)
def test_rule_stays_quiet_without_data(
    spec: RuleSpec[ChainSnapshot, ChainDataKind], cfg: EngineCfg
) -> None:
    """直接调用规则函数（不经引擎的异常兜底）：缺数据只能是空列表，不能抛。"""
    rule, empty = cfg.rule(spec.rule_id), bare()
    prev, now = busy_round()
    assert spec.evaluate(empty, None, rule) == []
    assert spec.evaluate(empty, bare(NOW - MIN), rule) == []
    assert spec.evaluate(empty, now, rule) == []  # 上一轮有、这一轮全没了：不是事件
    assert spec.evaluate(snap(), snap(NOW - MIN), rule) == []  # 数据齐全但没有事
    assert isinstance(spec.evaluate(prev, now, rule), list)  # 时间倒着给也不抛


@pytest.mark.parametrize("rule_id", TRANSITION_RULES)
def test_transition_rules_need_a_previous_round(rule_id: str, cfg: EngineCfg) -> None:
    """没有上一轮（刚启动），或上一轮不具备该数据：存量不当新事件。"""
    _, now = busy_round()
    evaluate, rule = default_registry().get(rule_id).evaluate, cfg.rule(rule_id)
    assert evaluate(now, None, rule) == []
    if rule_id != "chain_data_health":  # 健康规则不依赖三个块
        assert evaluate(now, bare(NOW - MIN), rule) == []


@pytest.mark.parametrize("rule_id", LEVEL_RULES)
def test_level_rules_do_not_look_at_the_previous_round(rule_id: str, cfg: EngineCfg) -> None:
    prev, now = busy_round()
    evaluate, rule = default_registry().get(rule_id).evaluate, cfg.rule(rule_id)
    alone = evaluate(now, None, rule)
    assert alone
    assert alone == evaluate(now, prev, rule)


def _imported(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_sources_stay_away_from_clock_network_and_storage() -> None:
    sources = sorted(Path(next(iter(sentinel_pkg.__path__))).rglob("*.py"))
    assert len(sources) > len(CHAIN_RULE_IDS)
    for path in sources:
        modules, text = _imported(path), path.read_text(encoding="utf-8")
        assert not {m for m in modules if m.split(".")[0] in IMPURE_MODULES}, path.name
        assert not {m for m in modules if m.startswith(OFF_LIMITS)}, path.name
        assert ".now(" not in text, path.name
        assert ".today(" not in text, path.name


def test_each_rule_lives_in_its_own_module() -> None:
    for spec in SPECS:
        assert spec.evaluate.__module__ == f"chain.sentinel.rules.{spec.rule_id}"
