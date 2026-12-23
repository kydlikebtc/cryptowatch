"""块归档与历史快照回放（P4 规格第 11 节）。对外只有一个装配入口 `build`。

「快照回放」给的是用户当时看到的内容，不是按当前规则重算的结果。

装配（R2）：`settings.archive_enabled` 为真时调用 `build(settings)`；把 `observer` 挂进
`runtime.observers`；`settings.history_enabled` 为真时把 `router` 挂到公开应用，
位置在 `/api/{rest:path}` 兜底路由之前。退出时等写入口的通知器清空后再 `close()`。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import APIRouter

from common.clock import Clock, SystemClock
from common.logging import get_logger
from relay.archive.store import ArchiveStore
from relay.archive.writer import ArchiveWriter, WriterOptions
from relay.config import Settings
from relay.hooks import BlockObserver

__all__ = ["ArchiveHandle", "build"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ArchiveHandle:
    observer: BlockObserver
    router: APIRouter
    _writer: ArchiveWriter = field(repr=False)
    _store: ArchiveStore = field(repr=False)

    def wait_idle(self, timeout_s: float) -> bool:
        """阻塞等到积压落完；超时返回 False。测试与运维脚本用，不要在事件循环里直接调。"""
        return self._writer.wait_idle(timeout_s)

    def close(self) -> None:
        """落完积压、停掉后台线程、断开归档库；可重复调用。"""
        clean = self._writer.close()
        self._store.close()
        _log.info("archive_closed", clean=clean, **self._writer.stats())


def build(settings: Settings, *, clock: Clock | None = None) -> ArchiveHandle:
    """构造归档写入器与回放路由，并启动后台线程。归档库此刻打不开也不会失败。

    Raises:
        ArchiveError: `RELAY_ARCHIVE_DB_URL` 不是合法的数据库地址。
    """
    # 放在函数里导入：api 依赖 relay.public → relay.runtime，这样从 runtime / serve 里
    # 顶层导入本包都不会成环。
    from relay.archive.api import create_history_router

    store = ArchiveStore(settings.archive_db_url)
    options = WriterOptions.from_settings(settings)
    writer = ArchiveWriter(store, options, clock if clock is not None else SystemClock())
    _log.info(
        "archive_built",
        blocks=sorted(options.blocks) or "all",
        min_gap_ms=dict(options.min_gap_ms),
        max_body_bytes=options.max_body_bytes,
        history_max_days=settings.history_max_days,
    )
    return ArchiveHandle(
        observer=writer,
        router=create_history_router(store, settings),
        _writer=writer,
        _store=store,
    )
