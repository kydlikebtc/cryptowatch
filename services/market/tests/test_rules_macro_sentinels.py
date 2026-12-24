"""宏观哨兵的规则文件：自己的版本与限额，其余引擎设置沿用主规则文件（P5 规格 2.5）。"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from contract import SENTINEL_CATS
from market.rules import RulesError
from market.rules.macro_sentinels import (
    DEFAULT_MACRO_SENTINEL_RULES_FILE,
    combined_cfg,
    load_macro_sentinel_rules,
    parse_macro_sentinel_rules,
)
from market.rules.p2 import load_sentinel_rules
from market.sentinel.macro_registry import MACRO_RULE_IDS, full_registry, macro_registry
from market.sentinel.registry import default_registry
from market.sentinel.types import DATA_KINDS, RULE_IDS

MAIN = load_sentinel_rules()
RAW: dict[str, Any] = json.loads(
    resources.files("market.rules").joinpath(DEFAULT_MACRO_SENTINEL_RULES_FILE).read_text("utf-8")
)


def mutated(change: Callable[[dict[str, Any]], None]) -> str:
    raw = copy.deepcopy(RAW)
    change(raw)
    return json.dumps(raw)


def test_defaults_match_the_spec() -> None:
    cfg = load_macro_sentinel_rules(MAIN)
    assert set(cfg.rules) == set(MACRO_RULE_IDS)
    assert MACRO_RULE_IDS == (
        "macro_upcoming", "macro_reaction", "onchain_loss", "stablecoin_shift",
    )  # fmt: skip
    upcoming, reaction = cfg.rule("macro_upcoming"), cfg.rule("macro_reaction")
    assert (upcoming.severity, upcoming.notify, upcoming.param("lead_min")) == ("warn", True, 30)
    assert (reaction.severity, reaction.param("settle_min"), reaction.param("max_late_min")) == (
        "info", 15, 60,
    )  # fmt: skip


def test_the_daily_rules_do_not_push_by_default() -> None:
    cfg = load_macro_sentinel_rules(MAIN)
    for rule_id in ("onchain_loss", "stablecoin_shift"):
        assert (cfg.rule(rule_id).severity, cfg.rule(rule_id).notify) == ("info", False)


def test_it_has_its_own_version_and_the_main_file_keeps_its_own() -> None:
    cfg = load_macro_sentinel_rules(MAIN)
    assert MAIN.rule_version == "sentinel-rules-v2"
    assert cfg.rule_version == "macro-sentinel-rules-v2"
    assert set(MAIN.rules) == set(RULE_IDS)
    assert not set(MAIN.rules) & set(cfg.rules)


def test_table_and_block_settings_come_from_the_main_file() -> None:
    """一张表、一个块：保留期、计数窗口、块里放几条、推送重试都只有一份。"""
    cfg = load_macro_sentinel_rules(MAIN)
    shared = ("retention_days", "block_events", "counts_window_h", "recent_window_h")
    assert all(getattr(cfg.engine, name) == getattr(MAIN.engine, name) for name in shared)
    assert (cfg.notify, cfg.categories) == (MAIN.notify, MAIN.categories)
    assert set(RAW) == {"rule_version", "engine", "rules"}
    assert set(RAW["engine"]) == {"max_per_round", "max_per_hour"}


def test_combined_cfg_only_adds_the_rules() -> None:
    cfg = load_macro_sentinel_rules(MAIN)
    both = combined_cfg(MAIN, cfg)
    assert both.rules == {**MAIN.rules, **cfg.rules}
    assert both.model_copy(update={"rules": MAIN.rules}) == MAIN
    assert combined_cfg(MAIN, None) is MAIN


def test_registry_of_the_macro_rules() -> None:
    registry = macro_registry()
    assert registry.rule_ids == MACRO_RULE_IDS
    assert {spec.cat for spec in registry.specs} == {"market"} < set(SENTINEL_CATS)
    assert all("macro" in spec.needs <= DATA_KINDS for spec in registry.specs)
    without = DATA_KINDS - {"macro"}  # 历史回放里永远没有这个种类：全部跳过
    assert registry.skipped(without) == MACRO_RULE_IDS
    assert full_registry().rule_ids == (*default_registry().rule_ids, *MACRO_RULE_IDS)
    for spec in registry.specs:
        assert spec.evaluate.__module__ == f"market.sentinel.rules.{spec.rule_id}"
        assert spec.evaluate.__doc__


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda r: r.update(rule_version=MAIN.rule_version), "rule_version"),
        (lambda r: r["rules"].pop("macro_reaction"), "缺"),
        (lambda r: r["rules"].update(price_spike=r["rules"]["macro_upcoming"]), "多"),
        (lambda r: r["rules"]["macro_upcoming"]["params"].pop("lead_min"), "lead_min"),
        (lambda r: r["rules"]["macro_upcoming"]["params"].update(lead=3), "不认识"),
        (lambda r: r["rules"]["macro_upcoming"]["params"].update(lead_min=0), "lead_min"),
        (lambda r: r["rules"]["macro_upcoming"].update(dedup_s=600), "dedup_s"),
        (lambda r: r["rules"]["macro_reaction"].update(dedup_s=600), "dedup_s"),
        # 恰好等于可报的 45 分钟也不行：引擎按「早于 now − dedup_s」放行，首尾两轮会各报一条
        (lambda r: r["rules"]["macro_reaction"].update(dedup_s=2700), "dedup_s"),
        (lambda r: r["rules"]["macro_reaction"]["params"].update(settle_min=60), "max_late_min"),
        (lambda r: r["rules"]["macro_reaction"]["params"].update(settle_min=7.5), "settle_min"),
        (lambda r: r["rules"]["macro_reaction"]["params"].update(max_late_min=1441), "1440"),
        (lambda r: r["rules"]["macro_reaction"]["params"].update(min_base_days=31), "base_days"),
        (lambda r: r["rules"]["macro_reaction"]["params"].update(min_base_days=0), "base_days"),
        (lambda r: r["rules"]["onchain_loss"]["params"].update(base_days=0), "base_days"),
        (lambda r: r["rules"]["onchain_loss"]["params"].update(base_days=30.5), "base_days"),
        (lambda r: r["rules"]["onchain_loss"]["params"].update(min_base_days=91), "base_days"),
        (lambda r: r["rules"]["onchain_loss"]["params"].update(pctile=0), "pctile"),
        (lambda r: r["rules"]["onchain_loss"]["params"].update(pctile=100.1), "pctile"),
        (lambda r: r["rules"]["onchain_loss"]["params"].update(min_usd=0), "min_usd"),
        (lambda r: r["rules"]["onchain_loss"]["params"].update(max_age_days=0), "max_age_days"),
        # 恰好等于可报的 3 天也不行：可报期两头都含，首尾两轮会各报一条
        (lambda r: r["rules"]["onchain_loss"].update(dedup_s=3 * 86_400), "dedup_s"),
        (lambda r: r["rules"]["stablecoin_shift"]["params"].update(change_days=6.5), "change_days"),
        (lambda r: r["rules"]["stablecoin_shift"]["params"].update(change_days=0), "change_days"),
        (lambda r: r["rules"]["stablecoin_shift"]["params"].update(abs_pct=0), "abs_pct"),
        (lambda r: r["rules"]["stablecoin_shift"]["params"].update(publish_delay_h=-1), "publish"),
        (lambda r: r["rules"]["stablecoin_shift"]["params"].update(publish_delay_h=72), "publish"),
        (lambda r: r["rules"]["stablecoin_shift"].update(dedup_s=6 * 86_400), "dedup_s"),
        (lambda r: r["engine"].update(max_per_round=9), "max_per_round"),
        (lambda r: r.update(notify={}), "notify"),
    ],
)
def test_mistakes_stop_the_start(change: Callable[[dict[str, Any]], None], match: str) -> None:
    with pytest.raises(RulesError, match=match):
        parse_macro_sentinel_rules(mutated(change), MAIN)


def test_an_external_file_can_be_used_and_a_missing_one_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "mine.json"
    path.write_text(mutated(lambda r: r.update(rule_version="mine-v2")), encoding="utf-8")
    assert load_macro_sentinel_rules(MAIN, path).rule_version == "mine-v2"
    with pytest.raises(RulesError, match="读不到"):
        load_macro_sentinel_rules(MAIN, tmp_path / "none.json")
    with pytest.raises(RulesError, match="不符合模型"):
        parse_macro_sentinel_rules("{", MAIN)
