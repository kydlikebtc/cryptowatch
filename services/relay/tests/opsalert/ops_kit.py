"""运维告警测试共用的小工具：造一份取数结果、假渠道、断言没有泄密。全部不连网。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace

import pytest

from contract import SentinelEvent
from relay.opsalert.model import (
    BackupState,
    BackupStatus,
    BlockState,
    DiskState,
    LoginState,
    Snapshot,
    SourceReport,
)
from relay.sharing import SharingReason, SharingReport
from relay.testing import START_MS
from sentinelkit import ChannelName
from sentinelkit.notify.types import SendResult

S = 1_000
MIN = 60 * S
HOUR = 60 * MIN
DAY = 24 * HOUR
GIB = 1024**3
NOW = START_MS + 10 * DAY
QUIET_LOGINS = LoginState()
OK_BACKUP = BackupStatus(BackupState.PRESENT, finished_ms=NOW, ok=True, last_ok_ms=NOW)


def block(
    name: str, age_s: float, *sources: SourceReport, cadence_s: int = 60, now_ms: int = NOW
) -> BlockState:
    return BlockState(name, now_ms - int(age_s * S), cadence_s, sources)


def source(
    name: str, *, ok: bool = False, last_ok_min: float | None = None, error: str | None = "http_503"
) -> SourceReport:
    last_ok_ms = None if last_ok_min is None else NOW - int(last_ok_min * MIN)
    return SourceReport(name, ok, last_ok_ms, None if ok else error)


def snapshot(*blocks: BlockState, **changes: object) -> Snapshot:
    """一切正常的取数结果；按需替换其中几项。中继早就启动了，也做过备份。"""
    base = Snapshot(
        now_ms=NOW,
        started_ms=NOW - DAY,
        installed_ms=START_MS,
        blocks=blocks,
        logins=QUIET_LOGINS,
        sharing=(),
        backup=OK_BACKUP,
        disks=(DiskState("数据目录", 50 * GIB, 100 * GIB),),
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def shared_code(code_id: int = 7, label: str = "甲组") -> SharingReport:
    return SharingReport(
        code_id=code_id,
        label=label,
        max_devices=3,
        distinct_ips=5,
        distinct_networks=4,
        min_gap_ms=90 * S,
        evictions=0,
        reasons=(SharingReason.TOO_MANY_SOURCES,),
    )


class FakeChannel:
    """按脚本依次给出结果，脚本用完后一律成功；记下送达的事件。"""

    def __init__(
        self, name: ChannelName = "telegram", script: Sequence[SendResult | Exception] = ()
    ) -> None:
        self._name: ChannelName = name
        self._script = list(script)
        self.tried: list[SentinelEvent] = []
        self.sent: list[SentinelEvent] = []
        self.closed = 0

    @property
    def name(self) -> ChannelName:
        return self._name

    async def send(self, event: SentinelEvent) -> SendResult:
        self.tried.append(event)
        outcome = self._script.pop(0) if self._script else SendResult(ok=True, status=200)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome.ok:
            self.sent.append(event)
        return outcome

    async def aclose(self) -> None:
        self.closed += 1

    @property
    def titles(self) -> list[str]:
        return [event.title for event in self.sent]


async def until(predicate: Callable[[], bool], timeout_s: float = 5.0) -> None:
    async with asyncio.timeout(timeout_s):
        while not predicate():  # noqa: ASYNC110  条件由后台任务与线程改变，没有事件可等
            await asyncio.sleep(0.005)


def logged(caplog: pytest.LogCaptureFixture) -> str:
    """全部日志，连同结构化上下文。"""
    return "\n".join(f"{r.getMessage()} {getattr(r, 'ctx', {})!r}" for r in caplog.records)
