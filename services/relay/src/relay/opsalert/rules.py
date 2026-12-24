"""运维告警的规则文件 `rules/ops_alerts_v1.json`：格式与哨兵规则相同，校验也用同一套。

各字段在这里的含义：

- `severity`   默认严重度；磁盘另有更高一档的线
- `dedup_s`    恢复之后这么久之内又越线，算「反复」：照样立刻通知，但之后要稳定这么久才报恢复。
               只提示一次的规则（共享）则是「同一个对象这么久之内不重复提示」
- `params.warn_*` / `params.alert_*`（磁盘的两档）  剩余低于 `pct`% **且**不足 `pct_gb` GB，
               或者不论百分比、直接不足 `gb` GB
- `params.clear_s`   不再越线要保持这么久才算恢复
- `params.remind_h`  没恢复时每隔几小时提醒一次，0 = 不提醒

`engine` 里只用 `retention_days`（已恢复的告警留多久）；`cooldown_s` 没有用处，必须是 0。
门槛是自定基线，改动任何取值都要换 `rule_version`。
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources
from typing import Final

from common.logging import get_logger
from relay.config import ConfigError
from relay.counters import WINDOW_MIN
from sentinelkit import EngineCfg, RuleCfg, RuleFileError, parse_engine_cfg

__all__ = ["OPS_RULES", "load_ops_rules", "read_packaged"]

_log = get_logger(__name__)

RULES_FILE: Final = "ops_alerts_v1.json"
_COMMON: Final = frozenset({"clear_s", "remind_h"})
OPS_RULES: Final[Mapping[str, frozenset[str]]] = {
    "ops_block_stale": _COMMON | {"min_age_s", "cadence_x"},
    "ops_source_down": _COMMON | {"down_s", "never_ok_s"},
    "ops_login_global_limited": _COMMON | {"window_min", "min_count"},
    "ops_login_bruteforce": _COMMON | {"window_min", "min_invalid", "min_limited_sources"},
    "ops_client_ip_lost": _COMMON | {"window_min", "min_count"},
    "ops_admin_login_failed": _COMMON | {"window_min", "min_count"},
    "ops_code_sharing": _COMMON | {"every_s"},
    "ops_backup": _COMMON | {"max_age_h", "first_h"},
    "ops_disk_low": _COMMON
    | {f"{level}_{key}" for level in ("warn", "alert") for key in ("pct", "pct_gb", "gb")},
}
"""规则标识 → 必需的阈值键；规则文件必须恰好覆盖它。"""


def read_packaged() -> str:
    return resources.files(__package__).joinpath("rules", RULES_FILE).read_text(encoding="utf-8")


def _problems(cfg: EngineCfg) -> list[str]:
    problems: list[str] = []
    for rule_id, rule in cfg.rules.items():
        if rule.cooldown_s != 0:
            problems.append(f"rules.{rule_id}.cooldown_s 必须是 0（运维告警不用它）")
        if negative := sorted(name for name, value in rule.params.items() if value < 0):
            problems.append(f"rules.{rule_id}.params 不能为负: {negative}")
        window_min = rule.params.get("window_min")
        if window_min is not None and not 1 <= window_min <= WINDOW_MIN:
            problems.append(f"rules.{rule_id}.params.window_min 要在 1 到 {WINDOW_MIN} 之间")
    return [*problems, *_disk_problems(cfg.rule("ops_disk_low"))]


def _disk_problems(disk: RuleCfg) -> list[str]:
    stricter = [
        f"rules.ops_disk_low.params.alert_{key} 要小于 warn_{key}"
        for key in ("pct", "pct_gb", "gb")
        if disk.param(f"alert_{key}") >= disk.param(f"warn_{key}")
    ]
    swallowed = [  # 否则「百分比且绝对值」那一半永远轮不到
        f"rules.ops_disk_low.params.{level}_gb 要小于 {level}_pct_gb"
        for level in ("warn", "alert")
        if disk.param(f"{level}_gb") >= disk.param(f"{level}_pct_gb")
    ]
    return [*stricter, *swallowed]


def load_ops_rules() -> EngineCfg:
    """读包内的规则文件。

    Raises:
        ConfigError: 文件读不到或内容有误。
    """
    try:
        return parse_engine_cfg(read_packaged(), OPS_RULES, extra_checks=_problems)
    except (OSError, RuleFileError) as exc:
        _log.error("ops_rules_invalid", file=RULES_FILE, error=str(exc))
        raise ConfigError(f"配置错误: 规则文件 {RULES_FILE} 读不到或内容有误") from exc
