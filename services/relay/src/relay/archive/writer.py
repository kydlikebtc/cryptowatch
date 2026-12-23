"""归档写入器：写入口的旁路观察者，后台线程落库（P4 规格第 11 节）。

`on_accepted` 只入队。队列有界，满了丢新块并计数；写失败只记日志与计数；一个线程既落新块、
又每小时跑一次抽稀，抽稀拆成小步，步与步之间先把新到的块落掉。
"""

from __future__ import annotations

import threading
import time
from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from contract import BLOCK_SPECS
from relay.archive.store import ArchiveError, ArchiveStore
from relay.archive.thinning import DEFAULT_BATCH, RetentionPolicy, Thinner
from relay.auditgate import PruneSchedule
from relay.blocks import StoredBlock
from relay.config import Settings

__all__ = ["ArchiveWriter", "WriterOptions"]

_log = get_logger(__name__)

THREAD_NAME: Final = "relay-archive-writer"
# 规格第 14 节没有给这几项环境变量，先作为本模块的常量。
MAX_PENDING: Final = 64
THIN_INTERVAL_MS: Final = 3_600_000
_POLL_S: Final = 30.0  # 没有新块时多久醒一次，看抽稀到没到点
_CLOSE_TIMEOUT_S: Final = 10.0
_S: Final = 1000
_COUNTS: Final = (
    "stored",
    "replaced",
    "unchanged",
    "throttled",
    "oversized",
    "dropped",
    "failed",
    "thinned",
    "thin_failed",
)


@dataclass(frozen=True, slots=True)
class WriterOptions:
    policy: RetentionPolicy
    max_body_bytes: int
    blocks: frozenset[str] = frozenset()  # 空 = 全部
    min_gap_ms: Mapping[str, int] = MappingProxyType({})

    @classmethod
    def from_settings(cls, settings: Settings) -> WriterOptions:
        steps = {name: step_s * _S for name, step_s in settings.archive_step_overrides}
        return cls(
            policy=RetentionPolicy.from_settings(settings),
            max_body_bytes=settings.archive_max_body_bytes,
            blocks=frozenset(settings.archive_blocks),
            min_gap_ms=MappingProxyType(steps),
        )


def _schema_version(block: StoredBlock) -> str:
    """写入口只接受与注册表完全一致的版本，所以直接查注册表，不必再解析一遍信封。"""
    spec = BLOCK_SPECS.get(block.name)
    return f"{block.name}-?" if spec is None else spec.schema_version


class ArchiveWriter:
    """实现 `relay.hooks.BlockObserver`。构造即启动后台线程，用完要 `close()`。"""

    def __init__(
        self,
        store: ArchiveStore,
        options: WriterOptions,
        clock: Clock,
        *,
        max_pending: int = MAX_PENDING,
        poll_s: float = _POLL_S,
        thin_batch: int = DEFAULT_BATCH,
    ) -> None:
        self._store = store
        self._options = options
        self._clock = clock
        self._max_pending = max_pending
        self._poll_s = poll_s
        self._thinner = Thinner(store, options.policy, batch=thin_batch)
        self._thin_schedule = PruneSchedule(interval_ms=THIN_INTERVAL_MS)
        self._state = threading.Condition()
        self._pending: deque[StoredBlock] = deque()
        self._counts: Counter[str] = Counter()
        self._busy = False
        self._closing = False
        self._thread = threading.Thread(target=self._run, name=THREAD_NAME, daemon=True)
        self._thread.start()

    # ------------------------------------------------------------ 对外

    def on_accepted(self, block: StoredBlock) -> None:
        """入队后立即返回，不抛异常。"""
        options = self._options
        if options.blocks and block.name not in options.blocks:
            return
        if len(block.body) > options.max_body_bytes:
            self._reject("oversized", block, bytes=len(block.body), limit=options.max_body_bytes)
            return
        with self._state:
            accepted = not self._closing and len(self._pending) < self._max_pending
            if accepted:
                self._pending.append(block)
                self._state.notify_all()
        if not accepted:
            self._reject("dropped", block, closing=self._closing, limit=self._max_pending)

    def stats(self) -> Mapping[str, int]:
        """进程内计数与当前积压；重启清零。"""
        with self._state:
            counts = {name: self._counts[name] for name in _COUNTS}
            return MappingProxyType({**counts, "pending": len(self._pending)})

    def wait_idle(self, timeout_s: float) -> bool:
        """阻塞等到积压全部处理完；超时返回 False。"""
        with self._state:
            return self._state.wait_for(lambda: not self._pending and not self._busy, timeout_s)

    def close(self, timeout_s: float = _CLOSE_TIMEOUT_S) -> bool:
        """不再收新块，落完积压后停掉线程；库卡住时最多等 `timeout_s` 秒。返回是否干净退出。"""
        with self._state:
            self._closing = True
            self._state.notify_all()
        self._thread.join(timeout_s)
        clean = not self._thread.is_alive()
        if not clean:
            _log.warning("archive_close_timeout", timeout_s=timeout_s, **self.stats())
        return clean

    # ------------------------------------------------------------ 后台线程

    def _run(self) -> None:
        while self._wait_for_work():
            try:
                self._drain()
                if not self._closing and self._thin_schedule.due(self._clock.now_ms()):
                    self._thin()
            finally:
                with self._state:
                    self._busy = False
                    self._state.notify_all()

    def _wait_for_work(self) -> bool:
        """等到有新块、到了该醒的时候或要关闭；关闭且没有积压时返回 False。"""
        with self._state:
            self._state.wait_for(lambda: self._pending or self._closing, self._poll_s)
            self._busy = bool(self._pending) or not self._closing
            return self._busy

    def _drain(self) -> None:
        while True:
            with self._state:
                if not self._pending:
                    return
                block = self._pending.popleft()
                depth = len(self._pending)
            self._archive(block, depth)

    def _archive(self, block: StoredBlock, depth: int) -> None:
        started = time.perf_counter()
        try:
            outcome = self._store.record(
                block,
                schema_version=_schema_version(block),
                min_gap_ms=self._options.min_gap_ms.get(block.name, 0),
            )
        except ArchiveError as exc:
            self._reject("failed", block, error=str(exc), queue_depth=depth)
            return
        except Exception:
            # 线程边界：没料到的错误也不能让归档从此停摆。
            _log.exception("archive_unexpected_error", block=block.name)
            self._count("failed")
            return
        self._count(outcome.value)
        _log.debug(
            "archive_recorded",
            block=block.name,
            generated_ms=block.generated_ms,
            outcome=outcome.value,
            elapsed_ms=int((time.perf_counter() - started) * _S),
            queue_depth=depth,
        )

    def _thin(self) -> None:
        started = time.perf_counter()
        removed = 0
        try:
            for step in self._thinner.steps(self._clock.now_ms()):
                removed += step
                self._count("thinned", step)
                self._drain()
                if self._closing:
                    break
        except ArchiveError as exc:
            self._count("thin_failed")
            _log.error("archive_thin_failed", error=str(exc), removed=removed)
            return
        except Exception:
            self._count("thin_failed")
            _log.exception("archive_thin_unexpected_error", removed=removed)
            return
        _log.info(
            "archive_thinned",
            removed=removed,
            elapsed_ms=int((time.perf_counter() - started) * _S),
            **{f"total_{name}": value for name, value in self.stats().items()},
        )

    # ------------------------------------------------------------ 计数

    def _count(self, name: str, n: int = 1) -> int:
        with self._state:
            self._counts[name] += n
            return self._counts[name]

    def _reject(self, reason: str, block: StoredBlock, **context: object) -> None:
        total = self._count(reason)
        _log.warning(
            f"archive_block_{reason}",
            block=block.name,
            generated_ms=block.generated_ms,
            total=total,
            **context,
        )
