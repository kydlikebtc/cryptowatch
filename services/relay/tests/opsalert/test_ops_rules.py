"""规则文件：取值与规格 5.2 一致；写错时报配置错误，不带着半套规则启动。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from relay.config import ConfigError
from relay.opsalert import rules
from relay.opsalert.rules import OPS_RULES, load_ops_rules

_DISK = {
    "warn_pct": 10, "warn_pct_gb": 30, "warn_gb": 5,
    "alert_pct": 5, "alert_pct_gb": 15, "alert_gb": 2,
    "clear_s": 600, "remind_h": 6,
}  # fmt: skip


def _raw() -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(rules.read_packaged())
    return parsed


def test_packaged_values_match_the_spec() -> None:
    cfg = load_ops_rules()
    stale = cfg.rule("ops_block_stale")
    assert (stale.param("min_age_s"), stale.param("cadence_x")) == (180, 3)
    assert cfg.rule("ops_source_down").param("down_s") == 300
    # 「持续异常每 6 小时提醒一次」；共享只提示、没有「恢复」，也就没有提醒。
    remind = {name: rule.param("remind_h") for name, rule in cfg.rules.items()}
    assert remind == {name: 0 if name == "ops_code_sharing" else 6 for name in OPS_RULES}
    backup = cfg.rule("ops_backup")
    assert (backup.param("max_age_h"), backup.param("first_h")) == (26, 48)
    disk = cfg.rule("ops_disk_low")
    assert [disk.param(f"warn_{key}") for key in ("pct", "pct_gb", "gb")] == [10, 30, 5]
    assert [disk.param(f"alert_{key}") for key in ("pct", "pct_gb", "gb")] == [5, 15, 2]
    assert cfg.rule_version == "ops-alerts-v2", "改了阈值就要换版本"


def test_exactly_the_rules_of_the_spec() -> None:
    assert set(OPS_RULES) == {
        "ops_block_stale",
        "ops_source_down",
        "ops_login_global_limited",
        "ops_login_bruteforce",
        "ops_client_ip_lost",
        "ops_admin_login_failed",
        "ops_code_sharing",
        "ops_backup",
        "ops_disk_low",
    }
    assert set(load_ops_rules().rules) == set(OPS_RULES)


def test_every_message_can_leave_the_process() -> None:
    """渠道不自带更高的门槛，规则也都外推：否则「恢复」「共享」这类提示会被悄悄过滤。"""
    cfg = load_ops_rules()
    assert all(rule.notify for rule in cfg.rules.values())
    assert all(
        channel.min_severity is None and channel.cats is None
        for channel in cfg.notify.channels.values()
    )


@pytest.mark.parametrize(
    ("rule_id", "field", "value"),
    [
        ("ops_block_stale", "params", {"min_age_s": 180, "cadence_x": 3, "clear_s": 60}),
        ("ops_block_stale", "cooldown_s", 60),
        ("ops_disk_low", "params", {**_DISK, "alert_pct": 10}),
        ("ops_disk_low", "params", {**_DISK, "alert_pct_gb": 30}),
        ("ops_disk_low", "params", {**_DISK, "alert_gb": 5}),
        ("ops_disk_low", "params", {**_DISK, "warn_gb": 31}),
        ("ops_disk_low", "params", {**_DISK, "alert_gb": 16, "warn_gb": 20}),
        ("ops_login_bruteforce", "params", {"window_min": 90, "min_invalid": 30,
                                            "min_limited_sources": 5, "clear_s": 0,
                                            "remind_h": 6}),
        ("ops_backup", "params", {"max_age_h": -1, "first_h": 48, "clear_s": 0, "remind_h": 6}),
    ],
)  # fmt: skip
def test_bad_rule_file_is_a_config_error(
    monkeypatch: pytest.MonkeyPatch, rule_id: str, field: str, value: object
) -> None:
    raw = _raw()
    raw["rules"][rule_id][field] = value
    monkeypatch.setattr(rules, "read_packaged", lambda: json.dumps(raw))
    with pytest.raises(ConfigError, match="ops_alerts_v1"):
        load_ops_rules()
