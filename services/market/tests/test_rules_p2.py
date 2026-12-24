"""P2 规则文件：默认文件可加载、阈值与规格一致、语义校验拦得住写错的配置。"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from market.rules import RulesError
from market.rules.p2 import (
    DEFAULT_SENTINEL_RULES_FILE,
    DEFAULT_STRUCTURE_RULES_FILE,
    VERIFIED_COEFFICIENTS,
    load_sentinel_rules,
    load_structure_rules,
    parse_sentinel_rules,
    parse_structure_rules,
)
from market.sentinel.registry import Registry
from market.sentinel.types import RULE_IDS

Raw = dict[str, Any]


def _raw(name: str) -> Raw:
    data: Raw = json.loads(resources.files("market.rules").joinpath(name).read_text("utf-8"))
    return data


def _mutated(name: str, change: Callable[[Raw], None]) -> str:
    raw = copy.deepcopy(_raw(name))
    change(raw)
    return json.dumps(raw)


def test_structure_defaults_match_the_spec() -> None:
    r = load_structure_rules()
    assert r.rule_version == "structure-rules-v1"
    assert r.atr_period == 14
    tf = r.range.timeframes
    assert (tf["4h"].min_bars, tf["1h"].min_bars) == (6, 12)
    assert (tf["4h"].min_width_atr, tf["4h"].max_width_atr, r.range.tol_w) == (1.0, 3.5, 0.25)
    b = r.breakout
    assert (b.confirm_w, b.tp1_w, b.tp2_w) == VERIFIED_COEFFICIENTS == (0.25, 0.75, 1.15)
    assert (b.vol_warm, b.vol_hot, b.golden_from_h, b.golden_to_h) == (1.5, 2.5, 8, 24)
    assert (r.wave.breakout_h, r.wave.expansion_h) == (8, 24)
    assert set(r.wave.phases) == {"forming", "mature", "breakout", "expansion", "target", "failed"}
    levels = r.pivots.levels
    assert [(levels[k].timeframe, levels[k].n_atr) for k in ("small", "mid", "large")] == [
        ("4h", 2.0), ("1d", 2.0), ("1w", 1.5),
    ]  # fmt: skip
    d = r.divergence
    assert (d.timeframe, d.lookback, d.tentative_vol, d.confirm_bars, d.confirm_vol) == (
        "1h", 24, 1.0, 6, 1.8,
    )  # fmt: skip
    t = r.traps
    assert (t.oi_pctl, t.oi_base_days, t.oi_min_samples, t.track_h) == (90, 30, 60, 72)
    assert (t.strength_strong, t.strength_mid) == (0.8, 0.35)
    assert r.ladder.view_pct == 15
    assert {k: v.side for k, v in r.ladder.categories.items()} == {
        "range": "upcoming", "div_trap": "past", "pivot": "past", "breakout": "past",
    }  # fmt: skip


def test_sentinel_defaults_match_the_spec() -> None:
    cfg = load_sentinel_rules()
    assert cfg.rule_version == "sentinel-rules-v2"
    assert set(cfg.rules) == set(RULE_IDS)
    assert len(cfg.rules) == 15
    assert (cfg.engine.max_per_round, cfg.engine.max_per_hour, cfg.engine.retention_days) == (
        8, 30, 30,
    )  # fmt: skip
    assert cfg.rule("price_spike").param("atr_mult") == 1.5
    assert cfg.rule("price_spike").param("vol_hot") == 1.5
    assert cfg.rule("price_spike").param("vol_thin") == 1.0
    assert cfg.rule("liq_burst").param("mult") == 3.0
    assert cfg.rule("liq_burst").param("base_long_days") == 30
    assert cfg.rule("liq_burst").param("min_base_long_days") == 27
    assert cfg.rule("liq_burst").param("lead_share") == 0.65
    assert cfg.rule("spot_cvd_extreme").param("abs_z") == 2.5
    assert cfg.rule("maxpain_shift").param("mp_change_pct") == 3.0
    assert cfg.rule("maxpain_shift").param("oi_change_pct") == 15.0
    assert cfg.rule("data_health").notify is False
    assert cfg.notify.retries == 3
    assert set(cfg.notify.channels) == {"telegram", "feishu", "wecom"}
    assert set(cfg.categories) == {
        "structure", "market", "derivatives", "positioning", "options", "system",
    }  # fmt: skip


def test_rule_cfg_param_and_unknown_rule_fail_loudly() -> None:
    cfg = load_sentinel_rules()
    with pytest.raises(KeyError):
        cfg.rule("price_spike").param("no_such_param")
    with pytest.raises(KeyError):
        cfg.rule("no_such_rule")


def test_custom_paths_and_missing_files(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    path.write_text(_mutated(DEFAULT_STRUCTURE_RULES_FILE, lambda r: r.update(atr_period=21)))
    assert load_structure_rules(path).atr_period == 21
    with pytest.raises(RulesError, match="读不到规则文件"):
        load_structure_rules(tmp_path / "missing.json")
    with pytest.raises(RulesError, match="读不到规则文件"):
        load_sentinel_rules(tmp_path / "missing.json")


def _set(path: str, value: object) -> Callable[[Raw], None]:
    def change(raw: Raw) -> None:
        node: Any = raw
        *parents, leaf = path.split(".")
        for key in parents:
            node = node[key]
        if value is _DROP:
            del node[leaf]
        else:
            node[leaf] = value

    return change


_DROP = object()


@pytest.mark.parametrize(
    "change",
    [
        _set("breakout.tp1_w", 0.8),
        _set("breakout.tp2_w", 1.2),
        _set("range.tol_w", 0.3),
        _set("breakout.vol_hot", 1.0),
        _set("breakout.golden_to_h", 4),
        _set("wave.expansion_h", 4),
        _set("wave.phases.failed", _DROP),
        _set("wave.boosters.labels.V_mkt24h", _DROP),
        _set("pivots.levels.large.timeframe", "4h"),
        _set("ladder.categories.pivot.side", "upcoming"),
        _set("traps.strength_mid", 0.9),
        _set("atr_period", 0),
        _set("no_such_key", 1),
    ],
)
def test_structure_semantic_errors_are_rejected(change: Callable[[Raw], None]) -> None:
    with pytest.raises(RulesError):
        parse_structure_rules(_mutated(DEFAULT_STRUCTURE_RULES_FILE, change))


@pytest.mark.parametrize(
    "change",
    [
        _set("rules.price_spike", _DROP),
        _set("rules.made_up_rule", {"enabled": True, "severity": "info", "dedup_s": 1,
                                    "cooldown_s": 0, "notify": False, "params": {}}),
        _set("rules.price_spike.params.atr_mult", _DROP),
        _set("rules.price_spike.severity", "panic"),
        _set("categories.options", _DROP),
        _set("notify.channels.wecom", _DROP),
        _set("notify.backoff_max_s", 0.1),
        _set("engine.max_per_hour", 1),
    ],
)  # fmt: skip
def test_sentinel_semantic_errors_are_rejected(change: Callable[[Raw], None]) -> None:
    with pytest.raises(RulesError):
        parse_sentinel_rules(_mutated(DEFAULT_SENTINEL_RULES_FILE, change))


def test_invalid_json_and_custom_registry() -> None:
    with pytest.raises(RulesError):
        parse_structure_rules("{not json")
    with pytest.raises(RulesError, match="语义有误"):
        parse_sentinel_rules(_raw_text(DEFAULT_SENTINEL_RULES_FILE), Registry(()))


def _raw_text(name: str) -> str:
    return json.dumps(_raw(name))
