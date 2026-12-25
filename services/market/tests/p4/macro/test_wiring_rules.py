"""接线规则：包内默认可用、外部目录整份覆盖、写错了启动时就报错。"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from market.p4.macro.wiring_rules import WIRING_FILE, PaceRules, load_wiring_rules
from quant.rules import RulesError

PACKAGED = resources.files("market.p4.macro").joinpath("rules", WIRING_FILE)


def _write(directory: Path, **changes: Any) -> Path:
    data = json.loads(PACKAGED.read_text(encoding="utf-8"))
    (directory / WIRING_FILE).write_text(json.dumps({**data, **changes}), encoding="utf-8")
    return directory


def test_packaged_rules_load() -> None:
    rules = load_wiring_rules()
    assert rules.rule_version == "macro-wiring-v1"
    assert rules.paces.qqq.check_s < 120  # 整点后、面板任务跑之前至少要看一次
    assert rules.disabled_reason.startswith("未接入")
    assert "非官方行情" in rules.booster.ahead


def test_external_directory_replaces_the_packaged_file(tmp_path: Path) -> None:
    assert load_wiring_rules(_write(tmp_path, onchain_history_days=120)).onchain_history_days == 120


def test_missing_external_file_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(RulesError):
        load_wiring_rules(tmp_path)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"onchain_history_days": 0}, "onchain_history_days"),
        ({"typo": 1}, "typo"),
        (
            {"booster": {"level_band_pp": 0.5, "ahead": "没有占位符", "behind": "{value}",
                         "level": "{value}", "unavailable": {"default": "x"}}},
            "ahead",
        ),
        (
            {"booster": {"level_band_pp": 0.5, "ahead": "{value}", "behind": "{value}",
                         "level": "{value}", "unavailable": {"no_data": "x"}}},
            "default",
        ),
    ],
)  # fmt: skip
def test_bad_values_are_rejected(tmp_path: Path, changes: dict[str, Any], message: str) -> None:
    with pytest.raises(RulesError, match=message):
        load_wiring_rules(_write(tmp_path, **changes))


def test_pace_limits() -> None:
    with pytest.raises(ValueError, match="timeout_s"):
        PaceRules(check_s=60, timeout_s=60, retry_base_s=60, retry_max_s=60)
    with pytest.raises(ValueError, match="retry_max_s"):
        PaceRules(check_s=60, timeout_s=50, retry_base_s=60, retry_max_s=30)


def test_quick_retries_fit_inside_the_first_retry() -> None:
    """快试的总时长不超过原来第一次重试的间隔；旧的外部规则文件没有这个字段，用缺省值。"""
    paces = load_wiring_rules().paces
    assert paces.onchain.unreached_retry_s == 60
    assert [pace.quick_tries for pace in (paces.qqq, paces.onchain, paces.calendar)] == [1, 5, 15]
    never = PaceRules(
        check_s=60, timeout_s=50, retry_base_s=30, retry_max_s=30, unreached_retry_s=60
    )
    assert never.quick_tries == 0  # 原来就比它密，不用快试


def test_retry_delay_doubles_up_to_the_cap() -> None:
    pace = PaceRules(check_s=60, timeout_s=50, retry_base_s=100, retry_max_s=350)
    assert [pace.retry_ms(n) for n in (1, 2, 3, 4, 500)] == [
        100_000, 200_000, 350_000, 350_000, 350_000,
    ]  # fmt: skip
