"""链上哨兵规则文件：默认值与规格第 10 节一致，写错就在加载时报错。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from chain.rules.chain_sentinels import (
    CHAIN_RULE_CATS,
    CHAIN_RULE_IDS,
    CHAIN_RULE_PARAMS,
    load_chain_sentinels,
    parse_chain_sentinels,
)
from contract import SENTINEL_CATS
from sentinelkit import CHANNEL_NAMES, Registry, RuleFileError, RuleSpec

REPO = Path(__file__).resolve().parents[4]
DEFAULT_FILE = REPO / "services/chain/src/chain/rules/chain_sentinels_v1.json"
MARKET_FILE = REPO / "services/market/src/market/rules/sentinels_v1.json"

DAY = 86_400
# 规则标识: (类别, 严重度, 是否外推, 冷却秒, 阈值)
SPEC: dict[str, tuple[str, str, bool, int, dict[str, float]]] = {
    "hl_smart_move": ("positioning", "warn", True, 0, {"min_usd": 1_000_000}),
    "hl_smart_adjust": ("positioning", "info", False, 3_600, {"min_usd": 3_000_000}),
    "hl_whale_liq": (
        "positioning",
        "warn",
        True,
        0,
        {"min_usd": 1_000_000, "alert_usd": 10_000_000},
    ),
    "hl_liq_magnet": ("positioning", "info", True, 0, {"rounds": 3}),
    "hl_liq_wall_near": (
        "market",
        "warn",
        True,
        0,
        {"top_n": 3, "dist_pct": 0.5, "min_usd": 20_000_000},
    ),
    "cex_batch_new": ("positioning", "info", False, 0, {}),
    "cex_batch_state": ("positioning", "warn", True, 0, {}),
    "cex_tilt_consensus": ("positioning", "info", True, 0, {}),
    "liq_est_sweep": ("market", "info", False, 0, {}),
    "big_taker_trade": (
        "market",
        "info",
        False,
        0,
        {"window_min": 15, "min_usd": 5_000_000, "min_tier": 3},
    ),
    "chain_data_health": (
        "system",
        "info",
        False,
        0,
        {
            "coverage_min_pct": 60,
            "coverage_low_min": 10,
            "hl_429_min_count": 1,
            "leaderboard_max_age_h": 3,
            "marketdb_bad_min": 5,
        },
    ),
}


def _raw() -> dict[str, Any]:
    raw: dict[str, Any] = json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))
    return raw


def _with_params(rule_id: str, **params: float) -> str:
    raw = _raw()
    rule = raw["rules"][rule_id]
    changed = {**rule, "params": {**rule["params"], **params}}
    return json.dumps({**raw, "rules": {**raw["rules"], rule_id: changed}})


def test_default_file_covers_exactly_the_spec_rules() -> None:
    cfg = load_chain_sentinels()
    assert set(cfg.rules) == set(CHAIN_RULE_IDS) == set(SPEC)
    assert len(CHAIN_RULE_IDS) == len(set(CHAIN_RULE_IDS)) == 11
    assert set(cfg.categories) == set(SENTINEL_CATS)
    assert set(cfg.notify.channels) == set(CHANNEL_NAMES)


@pytest.mark.parametrize("rule_id", sorted(SPEC))
def test_default_values_match_the_spec(rule_id: str) -> None:
    cat, severity, notify, cooldown_s, params = SPEC[rule_id]
    rule = load_chain_sentinels().rule(rule_id)
    assert CHAIN_RULE_CATS[rule_id] == cat
    assert (rule.enabled, rule.severity, rule.notify) == (True, severity, notify)
    assert rule.cooldown_s == cooldown_s
    assert rule.params == params
    assert CHAIN_RULE_PARAMS[rule_id] == frozenset(params)
    assert 0 < rule.dedup_s <= 30 * DAY


def test_one_shot_events_stay_deduplicated_long_after_they_leave_the_block() -> None:
    """去重靠库里的旧事件：保留期不能短于去重期，否则删掉之后会重复报。"""
    cfg = load_chain_sentinels()
    for rule_id in ("hl_smart_move", "hl_smart_adjust", "hl_whale_liq"):
        assert cfg.rule(rule_id).dedup_s == 30 * DAY
    longest_s = max(rule.dedup_s for rule in cfg.rules.values())
    assert longest_s <= cfg.engine.retention_days * DAY


def test_events_are_kept_long_enough_for_later_statistics() -> None:
    cfg = load_chain_sentinels()
    assert cfg.rule_version == "chain-sentinel-rules-v3"
    assert cfg.engine.retention_days == 400


def test_big_trade_windows_must_line_up_and_be_deduplicated() -> None:
    """一个窗口在下一个收完之前每轮都会命中：去重期短于窗口就会重复报。"""
    raw = _raw()
    rule = {**raw["rules"]["big_taker_trade"], "dedup_s": 15 * 60 - 1}
    broken = {**raw, "rules": {**raw["rules"], "big_taker_trade": rule}}
    with pytest.raises(RuleFileError, match="dedup_s 不能小于 window_min"):
        parse_chain_sentinels(json.dumps(broken))
    cfg = parse_chain_sentinels(_with_params("big_taker_trade", window_min=30))
    assert cfg.rule("big_taker_trade").param("window_min") == 30


def test_rule_ids_do_not_collide_with_market() -> None:
    market = json.loads(MARKET_FILE.read_text(encoding="utf-8"))
    assert set(market["rules"]).isdisjoint(CHAIN_RULE_IDS)
    chain = _raw()
    # 两个服务的事件在前端合并显示，类别名必须一致
    assert chain["categories"] == market["categories"]
    assert chain["rule_version"] != market["rule_version"]


def test_declared_params_fit_a_sentinelkit_registry() -> None:
    """M12 的注册表直接取用这两张表，就一定与规则文件对得上。"""
    registry = Registry[int, str](
        [
            RuleSpec[int, str](
                rule_id=rule_id,
                cat=CHAIN_RULE_CATS[rule_id],
                needs=frozenset(),
                params=CHAIN_RULE_PARAMS[rule_id],
                evaluate=lambda snapshot, prev_snapshot, rule_cfg: [],
            )
            for rule_id in CHAIN_RULE_IDS
        ]
    )
    assert dict(registry.required_params) == dict(CHAIN_RULE_PARAMS)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (_with_params("hl_smart_move", min_usd=0), "rules.hl_smart_move.params.min_usd 必须大于 0"),
        (_with_params("hl_smart_adjust", min_usd=999_999), "不能小于 hl_smart_move 的"),
        (_with_params("hl_whale_liq", alert_usd=999_999), "alert_usd 不能小于 min_usd"),
        (_with_params("hl_liq_magnet", rounds=2.5), "hl_liq_magnet.params.rounds 必须是整数"),
        (_with_params("hl_liq_wall_near", top_n=0.5), "hl_liq_wall_near.params.top_n 必须是整数"),
        (_with_params("hl_liq_wall_near", dist_pct=101), "params.dist_pct 不能大于 100"),
        (_with_params("big_taker_trade", min_tier=4), "params.min_tier 不能大于 3"),
        (_with_params("big_taker_trade", window_min=7), "params.window_min 必须能整除 1440"),
        (_with_params("big_taker_trade", window_min=7.5), "params.window_min 必须是整数"),
        (_with_params("big_taker_trade", min_usd=0), "big_taker_trade.params.min_usd 必须大于 0"),
        (_with_params("chain_data_health", coverage_min_pct=101), "coverage_min_pct 不能大于 100"),
        (_with_params("chain_data_health", hl_429_min_count=1.5), "hl_429_min_count 必须是整数"),
        (_with_params("cex_batch_new", min_usd=1), "有不认识的键"),
    ],
)
def test_bad_thresholds_are_rejected(raw: str, expected: str) -> None:
    with pytest.raises(RuleFileError, match=expected):
        parse_chain_sentinels(raw)


def test_missing_rule_and_bad_json_are_rejected() -> None:
    raw = _raw()
    rules = {k: v for k, v in raw["rules"].items() if k != "liq_est_sweep"}
    with pytest.raises(RuleFileError, match="liq_est_sweep"):
        parse_chain_sentinels(json.dumps({**raw, "rules": rules}))
    with pytest.raises(RuleFileError, match="不符合模型"):
        parse_chain_sentinels("{")


def test_external_file_overrides_the_default(tmp_path: Path) -> None:
    path = tmp_path / "chain_sentinels_v1.json"
    path.write_text(_with_params("hl_smart_move", min_usd=2_000_000), encoding="utf-8")
    assert load_chain_sentinels(path).rule("hl_smart_move").param("min_usd") == 2_000_000


def test_unreadable_file_is_a_clear_error(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(RuleFileError, match="读不到"):
        load_chain_sentinels(tmp_path / "nope.json")
    assert any("chain_sentinel_rules_unreadable" in r.getMessage() for r in caplog.records)
