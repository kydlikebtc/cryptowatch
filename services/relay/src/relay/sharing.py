"""疑似共享（规格 08 第 5.3 节）：从一段时间内登录成功的记录里看出一个码是否多人在用。

判断是纯函数 `evaluate_sharing`；管理后台、命令行与运维告警都经 `read_sharing` 取数，口径只有一份。
门槛在 `rules/sharing_v1.json`，是自定基线，改动任何取值都要换版本号。

只作提示：换网络、换地点同样会增加来源数，手机在 Wi-Fi 与蜂窝之间切换就会换网段，所以不自动处置。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from importlib import resources
from itertools import pairwise
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from common.logging import get_logger
from relay.config import ConfigError
from relay.models import SubscriptionCode, SuccessfulLogin
from relay.netutil import network_key
from relay.ratelimit import rate_key
from relay.repository import Repository

__all__ = [
    "SharingReason",
    "SharingReport",
    "SharingRules",
    "evaluate_sharing",
    "load_sharing_rules",
    "read_sharing",
    "reasons_text",
]

_log = get_logger(__name__)

RULES_FILE: Final = "sharing_v1.json"
_MIN_MS: Final = 60_000
_HOUR_MS: Final = 60 * _MIN_MS

PosInt = Annotated[int, Field(gt=0)]


class SharingRules(BaseModel):
    """`rules/sharing_v1.json`。"""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    rule_version: str = Field(min_length=1, description="改动任何取值都要换版本号")
    window_h: PosInt = Field(description="只看最近这么多小时")
    max_gap_min: PosInt = Field(description="不同网段的两次登录相隔不超过这么多分钟，算快速换网段")
    min_networks: int = Field(
        ge=2, description="快速换网段至少要有几个网段；设备上限更大时以上限为准"
    )
    min_evictions: PosInt = Field(description="挤下线达到这么多次就提示")


class SharingReason(StrEnum):
    """命中的原因；管理后台自己配文案，命令行与运维告警用 `reasons_text`。"""

    TOO_MANY_SOURCES = "too_many_sources"
    FAST_NETWORK_SWITCH = "fast_network_switch"
    FREQUENT_EVICTIONS = "frequent_evictions"


@dataclass(frozen=True, slots=True)
class SharingReport:
    """一个订阅码在时间窗内的登录概况。只有归并后的计数，不含任何 IP。"""

    code_id: int
    label: str
    max_devices: int
    distinct_ips: int
    """不同来源数，IPv6 按 /64 归并。"""
    distinct_networks: int
    """不同网段数，IPv4 按 /24、IPv6 按 /48 归并。"""
    min_gap_ms: int | None
    """换网段的相邻两次登录最短相隔多久；只有一个网段时为 None。"""
    evictions: int
    """挤下线了几次；一次登录同时挤掉几台只算一次（调低上限后的第一次登录就会这样）。"""
    reasons: tuple[SharingReason, ...]

    @property
    def suspected(self) -> bool:
        return bool(self.reasons)


def _reason_text(report: SharingReport, reason: SharingReason) -> str:
    match reason:
        case SharingReason.TOO_MANY_SOURCES:
            return f"{report.distinct_ips} 个来源，超过设备上限 {report.max_devices}"
        case SharingReason.FAST_NETWORK_SWITCH:
            gap_min = round((report.min_gap_ms or 0) / _MIN_MS, 1)
            return f"{report.distinct_networks} 个网段，换网段最短只隔 {gap_min} 分钟"
        case SharingReason.FREQUENT_EVICTIONS:
            return f"挤下线 {report.evictions} 次"


def reasons_text(report: SharingReport) -> str:
    """命中原因的一句话，命令行与运维告警共用；不疑似时为空串。"""
    return "；".join(_reason_text(report, reason) for reason in report.reasons)


def _read_packaged() -> str:
    return resources.files(__package__).joinpath("rules", RULES_FILE).read_text(encoding="utf-8")


def load_sharing_rules() -> SharingRules:
    """读包内的规则文件。

    Raises:
        ConfigError: 文件读不到或内容有误。
    """
    try:
        return SharingRules.model_validate_json(_read_packaged())
    except (OSError, ValidationError) as exc:
        _log.error("sharing_rules_invalid", file=RULES_FILE, error=str(exc))
        raise ConfigError(f"配置错误: 规则文件 {RULES_FILE} 读不到或内容有误") from exc


def _min_gap_ms(logins: Iterable[SuccessfulLogin]) -> int | None:
    """任意两次不同网段的登录之间必有一对相邻的也不同网段，且相隔不会更久，所以只比相邻的。"""
    ordered = sorted(logins, key=lambda item: item.at)
    gaps = (b.at - a.at for a, b in pairwise(ordered) if network_key(a.ip) != network_key(b.ip))
    return min(gaps, default=None)


def _report(
    code: SubscriptionCode, logins: tuple[SuccessfulLogin, ...], rules: SharingRules
) -> SharingReport:
    distinct_ips = len({rate_key(item.ip) for item in logins})
    distinct_networks = len({network_key(item.ip) for item in logins})
    min_gap_ms = _min_gap_ms(logins)
    evictions = sum(item.evicted > 0 for item in logins)
    checks = {
        SharingReason.TOO_MANY_SOURCES: distinct_ips > code.max_devices,
        SharingReason.FAST_NETWORK_SWITCH: (
            min_gap_ms is not None
            and min_gap_ms <= rules.max_gap_min * _MIN_MS
            and distinct_networks >= max(rules.min_networks, code.max_devices)
        ),
        SharingReason.FREQUENT_EVICTIONS: evictions >= rules.min_evictions,
    }
    return SharingReport(
        code_id=code.id,
        label=code.label,
        max_devices=code.max_devices,
        distinct_ips=distinct_ips,
        distinct_networks=distinct_networks,
        min_gap_ms=min_gap_ms,
        evictions=evictions,
        reasons=tuple(reason for reason, hit in checks.items() if hit),
    )


def evaluate_sharing(
    logins: Iterable[SuccessfulLogin], codes: Mapping[int, SubscriptionCode], rules: SharingRules
) -> tuple[SharingReport, ...]:
    """每个订阅码一份概况；只列来源在 2 个及以上的，以及疑似共享的。疑似的在前，来源多的在前。

    Args:
        logins: 时间窗内登录成功的记录，顺序不限。
        codes: 现有的订阅码；不在里面的记录忽略。
    """
    by_code: defaultdict[int, list[SuccessfulLogin]] = defaultdict(list)
    for item in logins:
        by_code[item.code_id].append(item)
    reports = (
        _report(codes[code_id], tuple(items), rules)
        for code_id, items in by_code.items()
        if code_id in codes
    )
    listed = [report for report in reports if report.suspected or report.distinct_ips > 1]
    return tuple(sorted(listed, key=lambda r: (not r.suspected, -r.distinct_ips, r.code_id)))


def read_sharing(
    repo: Repository, *, now_ms: int, rules: SharingRules, code_id: int | None = None
) -> tuple[SharingReport, ...]:
    """取数并判断；`code_id` 只看一个码。要读库升级后才有的列，旧结构的库上会失败。"""
    codes = {code.id: code for code in repo.list_codes()}
    logins = repo.successful_logins(now_ms - rules.window_h * _HOUR_MS, code_id)
    return evaluate_sharing(logins, codes, rules)
