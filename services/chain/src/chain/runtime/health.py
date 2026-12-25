"""数据健康的汇总：各数据源自报的状态，加上只有运行时知道的几条（取数失败、推送、发布、清理超期）。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from chain.domain import CEX_REST_SOURCES, CexVenue, SourceHealth
from chain.runtime.parts import Sources
from common.logging import get_logger
from netkit import redact_userinfo

__all__ = ["HealthBoard", "HealthView"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class HealthView:
    """一轮开始时的健康状况。

    Attributes:
        entries: 全部数据源，进各块的 `data_health` 与哨兵快照。
        market_ok: 只读市场库是否正常；没有配置为 None。
        leaderboard_last_ok_ms: 排行榜最近一次成功；从未成功或 HL 停用为 None。
        collected_ms: 自有数据源里最近一次成功的时刻（只读市场库不算：那是别的服务在采）。
    """

    entries: tuple[SourceHealth, ...]
    market_ok: bool | None
    leaderboard_last_ok_ms: int | None
    collected_ms: int | None


def _with_failure(entry: SourceHealth, errors: Mapping[CexVenue, str]) -> SourceHealth:
    """采集器自报正常、但某一项数据确实没取到：以没取到为准。"""
    for venue, reason in errors.items():
        if entry.ok and entry.source == CEX_REST_SOURCES[venue]:
            return replace(entry, ok=False, error=reason)
    return entry


def _redacted(entry: SourceHealth) -> SourceHealth:
    """对外之前的最后一道：错误文本来自各处的异常，里面的 URL 不许带凭据。"""
    return entry if entry.error is None else replace(entry, error=redact_userinfo(entry.error))


@dataclass(slots=True)
class HealthBoard:
    """各来源的健康条目；错误文本在这里统一脱敏，之后进块与日志。

    Attributes:
        market_configured: 没有配置只读市场库时，条目照给（说明原因），但不当作异常计时。
        cex_errors: 最近一次取数仍然失败的场所 → 原因。
        extra: 只在异常时才有的条目（推送渠道、发布、清理超期）。
    """

    sources: Sources
    market_configured: bool
    cex_errors: Callable[[], Mapping[CexVenue, str]]
    extra: Callable[[], Sequence[SourceHealth]] = tuple
    _bad: frozenset[str] = frozenset()

    async def collect(self) -> HealthView:
        """汇总一次；状态变化时记日志。"""
        hl, errors = self.sources.hl, self.cex_errors()
        board = None if hl is None else hl.leaderboard.health()
        own = [
            *(() if hl is None or board is None else (hl.info.health(), hl.stream.health(), board)),
            *(_with_failure(collector.health(), errors) for collector in self.sources.cex),
            *(stream.health() for stream in self.sources.big),
        ]
        market = await asyncio.to_thread(self.sources.market.health)  # 要查一次库
        entries = tuple(_redacted(entry) for entry in (*own, market, *self.extra()))
        self._log_changes(entries)
        return HealthView(
            entries=entries,
            market_ok=market.ok if self.market_configured else None,
            leaderboard_last_ok_ms=None if board is None else board.last_ok_ms,
            collected_ms=max((e.last_ok_ms for e in own if e.last_ok_ms), default=None),
        )

    def _log_changes(self, entries: Sequence[SourceHealth]) -> None:
        bad = {entry.source: entry.error for entry in entries if not entry.ok}
        if self._bad != frozenset(bad):
            _log.warning(
                "source_health_changed", bad=bad, recovered=sorted(self._bad - frozenset(bad))
            )
            self._bad = frozenset(bad)
