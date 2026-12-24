"""运维告警的文案：标题、要点行，以及交给推送渠道的事件（纯函数）。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from contract import SEVERITIES, SentinelEvent, Severity, sentinel_event_id
from relay.opsalert.model import Alert, Kind, Message

__all__ = ["alert_title", "build_event", "fmt_gb", "fmt_span"]

_S: Final = 1_000
_MIN: Final = 60 * _S
_HOUR: Final = 60 * _MIN
_DAY: Final = 24 * _HOUR
_GIB: Final = 1024**3
_LABELS_SHOWN: Final = 3

# 规则标识 → （越线时的说法, 恢复时的说法）
_NAMES: Final[Mapping[str, tuple[str, str]]] = {
    "ops_block_stale": ("数据块停更", "数据块恢复更新"),
    "ops_source_down": ("数据源中断", "数据源恢复"),
    "ops_login_global_limited": ("登录全局限速已触发", "登录全局限速已解除"),
    "ops_login_bruteforce": ("有人在试订阅码", "试订阅码的已停止"),
    "ops_client_ip_lost": ("登录来源 IP 丢失", "登录来源 IP 恢复正常"),
    "ops_admin_login_failed": ("管理后台口令连续输错", "管理后台口令没有再输错"),
    "ops_code_sharing": ("疑似共享订阅码", "不再疑似共享订阅码"),
    "ops_backup": ("备份异常", "备份恢复正常"),
    "ops_disk_low": ("磁盘空间不足", "磁盘空间恢复"),
}
_PREFIX: Final[Mapping[Kind, str]] = {
    Kind.OPENED: "",
    Kind.WORSE: "情况加重：",
    Kind.REMINDER: "仍未恢复：",
    Kind.RESOLVED: "",
}


def fmt_span(ms: int) -> str:
    """时长：「40 秒」「12 分钟」「26 小时」「3 天」。只留一个单位，运维看的是量级。"""
    ms = max(ms, 0)
    if ms < _MIN:
        return f"{ms // _S} 秒"
    if ms < 2 * _HOUR:
        return f"{ms // _MIN} 分钟"
    if ms < 2 * _DAY:
        return f"{ms // _HOUR} 小时"
    return f"{ms // _DAY} 天"


def fmt_gb(size: int) -> str:
    return f"{size / _GIB:.1f} GB"


def _title(rule_id: str, labels: tuple[str, ...], *, resolved: bool) -> str:
    # 历史里可能有早先版本的规则：没有中文名就写标识，不让管理后台的整页打不开。
    name = _NAMES.get(rule_id, (rule_id, rule_id))[1 if resolved else 0]
    named = tuple(label for label in labels if label)
    if not named:
        return name
    more = f" 等 {len(named)} 项" if len(named) > _LABELS_SHOWN else ""
    return f"{name}：{'、'.join(named[:_LABELS_SHOWN])}{more}"


def alert_title(alert: Alert) -> str:
    """管理后台里一行的标题。"""
    return _title(alert.rule_id, (alert.label,), resolved=False)


def _lines(message: Message, now_ms: int) -> tuple[str, ...]:
    # 时长都从告警那刻算起：异常比告警开始得早（停更要过 3 分钟才算），写成「持续了」会少报。
    alerts = message.alerts
    if message.kind is Kind.RESOLVED:
        return tuple(
            f"{alert.label or '这次异常'}：告警后 "
            f"{fmt_span((alert.resolved_ms or now_ms) - alert.opened_ms)}恢复"
            for alert in alerts
        )
    lines = tuple(line for alert in alerts for line in alert.lines)
    if message.kind is Kind.OPENED:
        return lines
    since = min(alert.opened_ms for alert in alerts)
    return (*lines, f"{fmt_span(now_ms - since)}前开始告警")


def _severity(message: Message) -> Severity:
    if message.kind is Kind.RESOLVED:
        return SEVERITIES[0]
    return max((alert.severity for alert in message.alerts), key=SEVERITIES.index)


def build_event(message: Message, now_ms: int, rule_version: str) -> SentinelEvent:
    labels = tuple(alert.label for alert in message.alerts)
    title = _title(message.rule_id, labels, resolved=message.kind is Kind.RESOLVED)
    dedup_key = f"{message.kind}:" + ",".join(alert.key for alert in message.alerts)
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, now_ms),
        ts_ms=now_ms,
        cat="system",
        rule_id=message.rule_id,
        rule_version=rule_version,
        dir=0,
        severity=_severity(message),
        price=None,
        title=_one_line(f"{_PREFIX[message.kind]}{title}"),
        lines=tuple(_one_line(line) for line in _lines(message, now_ms)),
        context=None,
        kv=(),
        dedup_key=dedup_key,
    )


def _one_line(text: str) -> str:
    """标签与数据源的报错都是别处来的字符串：换行会被契约拒绝，整条告警就发不出去。"""
    return " ".join(text.split())
