"""账本：把每一轮的判断变成「要不要发消息」（纯函数，时刻由调用方给）。

- 越线立刻记一笔、发一条；不再越线要稳定 `clear_s` 秒才算恢复，恢复时再发一条。
- 恢复后 `dedup_s` 之内又越线算反复：照样立刻发，但之后要稳定 `dedup_s` 才报恢复，来回跳不会刷屏。
- 一直没好每 `remind_h` 小时提醒一次；同一条规则的提醒合在一起发。
- 只提示一次的（`Finding.notice`）没有恢复与提醒，同一个对象 `dedup_s` 之内不重复。
- 说不准的（`Verdict.held`）原样留着，既不新开也不算恢复。
- 规则停用了、或规则文件里已经没有它（换过版本）的，悄悄结掉，不发恢复。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from itertools import groupby
from typing import Final

from contract import SEVERITIES, Severity
from relay.opsalert.model import Alert, Finding, Kind, Member, Message, Verdict
from sentinelkit import EngineCfg, RuleCfg

__all__ = ["Book", "Turn", "take_turn"]

_S: Final = 1_000
_HOUR: Final = 3_600 * _S
_KIND_ORDER: Final = tuple(Kind)


@dataclass(frozen=True, slots=True)
class Book:
    open: Mapping[str, Alert] = field(default_factory=dict)
    closed: Mapping[str, Alert] = field(default_factory=dict)
    """每个键最近一次已恢复的那笔，用来认出反复。"""


@dataclass(frozen=True, slots=True)
class Turn:
    book: Book
    messages: tuple[Message, ...]


@dataclass(frozen=True, slots=True)
class _Entry:
    """一笔账在这一轮之后的样子，以及为它要发的那种消息。"""

    alert: Alert
    kind: Kind | None = None


def _rank(severity: Severity) -> int:
    return SEVERITIES.index(severity)


def _within(now_ms: int, then_ms: int | None, seconds: float) -> bool:
    return then_ms is not None and now_ms - then_ms < seconds * _S


def _open(finding: Finding, prior: Alert | None, rule: RuleCfg, now_ms: int) -> _Entry:
    muted = (
        finding.notice and prior is not None and _within(now_ms, prior.notified_ms, rule.dedup_s)
    )
    flapping = (
        not finding.notice
        and prior is not None
        and _within(now_ms, prior.resolved_ms, rule.dedup_s)
    )
    alert = Alert(
        key=finding.key,
        rule_id=finding.rule_id,
        severity=finding.severity,
        label=finding.label,
        lines=finding.lines,
        notice=finding.notice,
        opened_ms=now_ms,
        last_ms=now_ms,
        members=tuple(member.name for member in finding.members),
        seen=tuple((member.name, now_ms) for member in finding.members),
        flapping=flapping,
        # 静默的那次沿用上次提示的时刻：既不会补发，也不会把「一天一次」往后推。
        notified_ms=prior.notified_ms if muted and prior is not None else None,
    )
    return _Entry(alert, None if muted else Kind.OPENED)


def _is_news(member: Member, alert: Alert, rule: RuleCfg, now_ms: int) -> bool:
    """事件开始之后还好好的、现在才坏的才算新情况；从一开始就坏了、只是过期得晚的不算。"""
    if member.name in alert.members or member.since_ms is None:
        return False
    recently_bad = _within(now_ms, dict(alert.seen).get(member.name), rule.dedup_s)
    return member.since_ms > alert.opened_ms and not recently_bad


def _continue(alert: Alert, finding: Finding, rule: RuleCfg, now_ms: int) -> _Entry:
    worse = _rank(finding.severity) > _rank(alert.severity) or any(
        _is_news(member, alert, rule, now_ms) for member in finding.members
    )
    updated = replace(
        alert,
        severity=max(alert.severity, finding.severity, key=_rank),
        label=finding.label,
        lines=finding.lines,
        members=tuple(member.name for member in finding.members),
        seen=tuple({**dict(alert.seen), **{m.name: now_ms for m in finding.members}}.items()),
        last_ms=now_ms,
        clearing_ms=None,
    )
    if alert.notified_ms is None:
        return _Entry(updated, Kind.OPENED)  # 上一次没送出去（重启后核对投递记录得知）
    if alert.notice:
        return _Entry(updated)
    return _Entry(updated, Kind.WORSE if worse else None)


def _settle(alert: Alert, rule: RuleCfg, now_ms: int) -> _Entry:
    """这一轮不越线了：稳定够久才算恢复，恢复的时刻记成刚开始不越线的那一刻。"""
    clearing_ms = now_ms if alert.clearing_ms is None else alert.clearing_ms
    hold_s = rule.dedup_s if alert.flapping else rule.param("clear_s")
    if now_ms - clearing_ms < hold_s * _S:
        return _Entry(replace(alert, clearing_ms=clearing_ms))
    quiet = alert.notice or alert.notified_ms is None
    return _Entry(replace(alert, resolved_ms=clearing_ms), None if quiet else Kind.RESOLVED)


def _absent(alert: Alert, verdict: Verdict, cfg: EngineCfg, now_ms: int) -> _Entry:
    if alert.rule_id in verdict.off_rules or alert.rule_id not in cfg.rules:
        return _Entry(replace(alert, resolved_ms=now_ms))
    if alert.key in verdict.held or alert.rule_id in verdict.held_rules:
        return _Entry(alert)
    return _settle(alert, cfg.rule(alert.rule_id), now_ms)


def _with_reminders(entries: Iterable[_Entry], cfg: EngineCfg, now_ms: int) -> list[_Entry]:
    """一条规则里有一笔到了提醒的时候，就把这条规则还在越线的全带上，免得各提醒各的。"""
    entries = list(entries)

    def waiting(entry: _Entry) -> bool:
        alert = entry.alert
        return entry.kind is None and alert.last_ms == now_ms and not alert.notice

    def due(entry: _Entry) -> bool:
        if not waiting(entry):
            return False
        every_ms = cfg.rule(entry.alert.rule_id).param("remind_h") * _HOUR
        return 0 < every_ms <= now_ms - (entry.alert.notified_ms or now_ms)

    due_rules = {entry.alert.rule_id for entry in entries if due(entry)}
    return [
        replace(entry, kind=Kind.REMINDER)
        if waiting(entry) and entry.alert.rule_id in due_rules
        else entry
        for entry in entries
    ]


def _messages(entries: Iterable[_Entry]) -> tuple[Message, ...]:
    """同一种变化、同一条规则合成一条；先说坏消息，严重的在前。"""
    told = [(entry.kind, entry.alert) for entry in entries if entry.kind is not None]

    def order(item: tuple[Kind, Alert]) -> tuple[int, str]:
        return _KIND_ORDER.index(item[0]), item[1].rule_id

    grouped = [
        Message(kind, rule_id, tuple(alert for _, alert in items))
        for (kind, rule_id), items in groupby(
            sorted(told, key=order), key=lambda item: (item[0], item[1].rule_id)
        )
    ]

    def urgency(message: Message) -> tuple[bool, int]:
        worst = max(_rank(alert.severity) for alert in message.alerts)
        return message.kind is Kind.RESOLVED, -worst

    return tuple(sorted(grouped, key=urgency))


def take_turn(book: Book, verdict: Verdict, cfg: EngineCfg, now_ms: int) -> Turn:
    """走一轮：返回新账本与这一轮要发的消息。消息里的每一笔都已记上通知时刻。"""
    findings = {finding.key: finding for finding in verdict.findings}
    entries = [
        _continue(alert, findings[key], cfg.rule(alert.rule_id), now_ms)
        if key in findings
        else _absent(alert, verdict, cfg, now_ms)
        for key, alert in book.open.items()
    ] + [
        _open(finding, book.closed.get(key), cfg.rule(finding.rule_id), now_ms)
        for key, finding in findings.items()
        if key not in book.open
    ]
    entries = [
        entry if entry.kind is None else replace(entry, alert=_notified(entry.alert, now_ms))
        for entry in _with_reminders(entries, cfg, now_ms)
    ]
    after = [entry.alert for entry in entries]
    return Turn(
        book=Book(
            open={alert.key: alert for alert in after if alert.resolved_ms is None},
            closed={
                **book.closed,
                **{alert.key: alert for alert in after if alert.resolved_ms is not None},
            },
        ),
        messages=_messages(entries),
    )


def _notified(alert: Alert, now_ms: int) -> Alert:
    return replace(alert, notified_ms=now_ms)
