"""规则文件的解析与语义校验：写错就在启动时报错，并说清错在哪。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from sentinelkit import EngineCfg, RuleFileError, engine_cfg_problems, parse_engine_cfg

from .kit_fakes import engine_cfg, raw_cfg, registry, rule_cfg

REQUIRED = registry().required_params


def _parse(raw: dict[str, Any]) -> EngineCfg:
    return parse_engine_cfg(json.dumps(raw), REQUIRED)


def _patched(section: str, **changes: Any) -> dict[str, Any]:
    raw = raw_cfg()
    return {**raw, section: {**raw[section], **changes}}


def test_valid_file_parses_and_optional_fields_have_defaults() -> None:
    cfg = _parse(raw_cfg())
    assert cfg.rule("above_line").param("line") == 10.0
    assert (cfg.notify.uncertain_retries, cfg.notify.redeliver_window_s) == (1, 1800.0)
    assert cfg.notify.pause_max_s == 600.0
    assert engine_cfg_problems(cfg, REQUIRED) == []
    with pytest.raises(KeyError):
        cfg.rule("nope")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (_patched("rules", extra_rule=rule_cfg()), "多 \\['extra_rule'\\]"),
        ({**raw_cfg(), "rules": {"other_rule": rule_cfg()}}, "缺 \\['above_line'\\]"),
        (_patched("rules", above_line=rule_cfg()), "params 缺少 \\['line'\\]"),
        (
            _patched("rules", other_rule=rule_cfg(params={"lime": 1})),
            "rules.other_rule.params 有不认识的键 \\['lime'\\]",
        ),
        (
            _patched("rules", other_rule=rule_cfg(dedup_s=31 * 86_400)),
            "rules.other_rule.dedup_s 不能长于",
        ),
        ({**raw_cfg(), "categories": {"market": "行情"}}, "categories 的键必须是"),
        (
            _patched("notify", channels={"wecom": {"min_severity": None, "cats": None}}),
            "notify.channels 的键必须是",
        ),
        (_patched("notify", backoff_base_s=60.0), "backoff_base_s 不能大于"),
        (_patched("engine", max_per_round=31), "max_per_round 不能大于"),
        (_patched("engine", counts_window_h=49), "counts_window_h 不能大于"),
    ],
)
def test_semantic_mistakes_are_reported(raw: dict[str, Any], expected: str) -> None:
    with pytest.raises(RuleFileError, match=expected):
        _parse(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (_patched("engine", surprise=1), "engine.surprise"),
        (_patched("rules", other_rule=rule_cfg(severity="fatal")), "rules.other_rule.severity"),
        (_patched("rules", other_rule=rule_cfg(dedup_s=-1)), "rules.other_rule.dedup_s"),
        ({**raw_cfg(), "rule_version": ""}, "rule_version"),
    ],
)
def test_model_mistakes_name_the_field(raw: dict[str, Any], expected: str) -> None:
    with pytest.raises(RuleFileError, match=expected):
        _parse(raw)
    with pytest.raises(RuleFileError, match="不符合模型"):
        parse_engine_cfg("{", REQUIRED)


def test_extra_checks_run_only_on_otherwise_valid_files() -> None:
    seen: list[EngineCfg] = []

    def check(cfg: EngineCfg) -> list[str]:
        seen.append(cfg)
        return ["line 太小"] if cfg.rule("above_line").param("line") < 5 else []

    ok = parse_engine_cfg(json.dumps(raw_cfg()), REQUIRED, extra_checks=check)
    assert seen == [ok] == [engine_cfg()]
    small = _patched("rules", above_line=rule_cfg(params={"line": 1}))
    with pytest.raises(RuleFileError, match="line 太小"):
        parse_engine_cfg(json.dumps(small), REQUIRED, extra_checks=check)
    seen.clear()
    with pytest.raises(RuleFileError):
        parse_engine_cfg(
            json.dumps(_patched("rules", above_line=rule_cfg())), REQUIRED, extra_checks=check
        )
    assert seen == []
