"""一轮判断：取数 → 判断 → 记账 → 出消息。同步执行，由 `runner` 在自己的线程里每 30 秒调一次。

发消息之前先落库：进程在送达之前停掉的话，重启后核对投递记录就知道那条没送出去，会补发。
库写不进时照样把消息交出去——磁盘写满正是最需要告警的时候。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from contract import SentinelEvent
from relay.db import DatabaseError
from relay.opsalert.book import Book, take_turn
from relay.opsalert.evaluate import evaluate
from relay.opsalert.facts import FactsReader
from relay.opsalert.model import Alert, Kind, Message
from relay.opsalert.store import OpsStore
from relay.opsalert.texts import build_event
from sentinelkit import EngineCfg

__all__ = ["OpsMonitor"]

_log = get_logger(__name__)

_S: Final = 1_000
_DAY: Final = 86_400 * _S

_AlertId = tuple[str, int]


def _id(alert: Alert) -> _AlertId:
    return alert.key, alert.opened_ms


def _all(book: Book) -> tuple[Alert, ...]:
    return (*book.open.values(), *book.closed.values())


def _essence(alert: Alert) -> Alert:
    """去掉每轮都在变的（已经多久、最近一次看到）：只为它们不值得写一次库。"""
    return replace(alert, lines=(), seen=(), last_ms=0)


def _changed(before: Book, after: Book) -> dict[_AlertId, Alert]:
    known = {_id(alert): _essence(alert) for alert in _all(before)}
    return {_id(a): a for a in _all(after) if known.get(_id(a)) != _essence(a)}


def _with_event_ids(book: Book, ids: Mapping[_AlertId, str]) -> Book:
    def stamped(alerts: Mapping[str, Alert]) -> dict[str, Alert]:
        return {
            key: replace(alert, event_id=ids.get(_id(alert), alert.event_id))
            for key, alert in alerts.items()
        }

    return Book(open=stamped(book.open), closed=stamped(book.closed))


def _log_message(message: Message, event: SentinelEvent) -> None:
    """没有配置渠道时，这条日志就是告警本身。"""
    write = _log.info if message.kind is Kind.RESOLVED else _log.warning
    write(
        f"ops_alert_{message.kind}",
        rule_id=message.rule_id,
        severity=event.severity,
        title=event.title,
        lines=list(event.lines),
        keys=[alert.key for alert in message.alerts],
        event_id=event.id,
    )


class OpsMonitor:
    """不是线程安全的：只由一个线程调用 `tick`。"""

    def __init__(
        self,
        reader: FactsReader,
        store: OpsStore,
        cfg: EngineCfg,
        clock: Clock,
        *,
        started_ms: int,
        grace_s: float,
        asleep_s: float,
        has_channels: bool,
    ) -> None:
        self._reader = reader
        self._store = store
        self._cfg = cfg
        self._clock = clock
        self._started_ms = started_ms
        self._since_ms = started_ms
        """宽限期从这里算起：启动的时刻，或者最近一次从睡眠里醒来的时刻。"""
        self._idle_from_ms = started_ms
        self._grace_ms = grace_s * _S
        self._asleep_ms = asleep_s * _S
        self._has_channels = has_channels
        self._book: Book | None = None
        self._installed_ms: int | None = None
        self._unsaved: Mapping[_AlertId, Alert] = {}
        self._pruned_ms: int | None = None

    @property
    def open_alerts(self) -> tuple[Alert, ...] | None:
        """没恢复的，先发生的在前；数字是最近一轮的，比库里的新。还没判断过时是 None。"""
        if self._book is None:
            return None
        alerts = self._book.open.values()
        return tuple(sorted(alerts, key=lambda alert: (alert.opened_ms, alert.key)))

    def tick(self) -> tuple[SentinelEvent, ...]:
        """走一轮，返回要推送的消息。启动后、睡眠醒来后的宽限期内什么也不做。

        Raises:
            DatabaseError: 读不到上次停下时的账本；下一轮再试，在那之前不判断，免得重复报。
        """
        now_ms = self._clock.now_ms()
        try:
            return () if self._settling(now_ms) else self._judge(now_ms)
        finally:
            self._idle_from_ms = self._clock.now_ms()

    def _settling(self, now_ms: int) -> bool:
        """还在宽限期里。

        从上一轮结束到这一轮开始隔得太久（或时钟往回跳了），说明整台机器睡过去了：盘上的块都已过期，
        可各服务也才刚醒。当作刚启动，重新给宽限与期限。从上一轮**结束**算起，判断本身慢不会被当成睡眠。
        """
        gap_ms = now_ms - self._idle_from_ms
        if abs(gap_ms) > self._asleep_ms:
            _log.warning("ops_rounds_paused", gap_s=gap_ms / _S, decision="grace_again")
            self._since_ms = now_ms
            self._reader.restart(now_ms)
        return now_ms - self._since_ms < self._grace_ms

    def _judge(self, now_ms: int) -> tuple[SentinelEvent, ...]:
        before = self._book if self._book is not None else self._resume(now_ms)
        snap = self._reader.read(installed_ms=self._installed(now_ms))
        turn = take_turn(before, evaluate(snap, self._cfg), self._cfg, now_ms)
        told = [
            (message, build_event(message, now_ms, self._cfg.rule_version))
            for message in turn.messages
        ]
        after = _with_event_ids(
            turn.book, {_id(a): event.id for message, event in told for a in message.alerts}
        )
        for message, event in told:
            _log_message(message, event)
        self._book = after
        self._save(_changed(before, after))
        self._prune(now_ms)
        return tuple(event for _, event in told)

    # ------------------------------------------------------------ 账本与库
    def _resume(self, now_ms: int) -> Book:
        window_s = max(rule.dedup_s for rule in self._cfg.rules.values())
        book = self._store.load(now_ms - int(window_s * _S))
        unsent = self._unsent(book.open.values())
        _log.info(
            "ops_alerts_resumed",
            open=sorted(book.open),
            recently_closed=len(book.closed),
            announce_again=sorted(unsent),
            rule_gone=sorted(
                key for key, alert in book.open.items() if alert.rule_id not in self._cfg.rules
            ),
        )
        return replace(
            book,
            open={
                key: replace(alert, notified_ms=None) if key in unsent else alert
                for key, alert in book.open.items()
            },
        )

    def _unsent(self, alerts: Iterable[Alert]) -> frozenset[str]:
        """发过消息、却没有任何投递记录的：上次停下时还在队列里。没配渠道时本来就没有记录。"""
        if not self._has_channels:
            return frozenset()
        waiting = {alert.event_id: alert.key for alert in alerts if alert.event_id is not None}
        if not waiting:
            return frozenset()
        settled = {item.event_id for item in self._store.deliveries_for(tuple(waiting))}
        return frozenset(
            alert.key
            for alert in alerts
            if alert.event_id is not None and alert.event_id not in settled
        )

    def _installed(self, now_ms: int) -> int:
        if self._installed_ms is None:
            try:
                self._installed_ms = self._store.installed_ms(now_ms)
            except DatabaseError as exc:
                _log.warning("ops_installed_unknown", error=str(exc), decision="retry_next_round")
                return self._started_ms
        return self._installed_ms

    def _save(self, changed: Mapping[_AlertId, Alert]) -> None:
        pending = {**self._unsaved, **changed}
        if not pending:
            return
        try:
            self._store.save(pending.values())
        except DatabaseError as exc:
            self._unsaved = pending
            _log.error(
                "ops_alerts_not_saved",
                count=len(pending),
                error=str(exc),
                decision="send_anyway_and_retry",
            )
            return
        self._unsaved = {}

    def _prune(self, now_ms: int) -> None:
        if self._pruned_ms is not None and now_ms - self._pruned_ms < _DAY:
            return
        self._pruned_ms = now_ms
        try:
            removed = self._store.prune(now_ms - int(self._cfg.engine.retention_days * _DAY))
        except DatabaseError as exc:
            _log.warning("ops_alerts_prune_failed", error=str(exc))
            return
        if removed:
            _log.info("ops_alerts_pruned", removed=removed)
