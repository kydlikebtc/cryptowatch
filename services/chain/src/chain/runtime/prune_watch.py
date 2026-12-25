"""盯着清理与折叠有没有按时做成：长期没做成时记一条错误，并在数据健康里多出一条。

清理不跑，页面上的读数一切照常，只有库越来越大，靠人看是看不出来的。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Final

from chain.domain import SourceHealth
from chain.errors import StorageError
from chain.ports import OpsStore
from chain.runtime.tuning import HOUR_MS, S_MS
from common.clock import Clock
from common.logging import get_logger

__all__ = ["PRUNE_OK_KEY", "SRC_PRUNE", "PruneWatch"]

_log = get_logger(__name__)
PRUNE_OK_KEY: Final = "prune_ok_ms"
"""`kv_meta` 里的键：上次清理成功的时刻，UTC 毫秒。从没成功过的是第一次启动的时刻。"""
SRC_PRUNE: Final = "chain.prune"
_MISSED: Final = 2
"""超过几个间隔没做成才算超期。"""
_SPARE_S: Final = 600.0
"""补做的机会里留给它自己跑完的时间；真实库的副本上第一次折叠 40 万行用 3.5 秒。"""
_ERROR: Final = (
    "清理过期数据与折叠旧明细没有按时做成，库会一直变大，读数不受影响；原因见链上服务的日志"
)


class PruneWatch:
    """超期要同时满足两条：

    1. 按墙钟，离上次做成超过两个间隔；
    2. 到点之后，醒着的时间已经够 `run_by_clock` 补做一次（`first_s` 加上跑完的余量）。

    第二条按单调时钟数，主机休眠时它停走：睡了一整夜刚醒，或停机几天刚启动，都先等它补上。睡睡醒醒
    时累计着算，不从头来，否则清理一直失败也报不出来。

    没调过 `begin`（`once`）时什么也不报。除 `begin` 外都在事件循环里调用，不碰库。
    """

    def __init__(
        self,
        store: OpsStore,
        clock: Clock,
        *,
        interval_s: float,
        first_s: float,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._clock = clock
        self._interval_ms = round(interval_s * S_MS)
        self._chance_s = first_s + _SPARE_S
        self._monotonic = monotonic
        self._ok_ms: int | None = None
        self._due_s: float | None = None
        """第一次看到它到点时的单调时钟；没到点为 None。"""
        self._late = False

    def begin(self) -> None:
        """常驻启动时调一次，接着上次停下时的数；要读写库，在线程里调用。

        没有记过、或记的时刻比现在还晚（那时时钟是快的），从现在算起。读写库失败只记日志：少了它
        服务照样能跑。
        """
        now_ms, stored = self._clock.now_ms(), None
        self._ok_ms = now_ms
        try:
            stored = _parse(self._store.get_meta(PRUNE_OK_KEY))
            self._ok_ms = now_ms if stored is None else min(stored, now_ms)
            if self._ok_ms != stored:
                self._store.set_meta(PRUNE_OK_KEY, str(self._ok_ms))
        except StorageError as exc:
            _log.warning("prune_mark_unavailable", error=str(exc), counting_from_ms=self._ok_ms)
        _log.info(
            "prune_watch_started", stored_ms=stored, counting_from_ms=self._ok_ms,
            age_h=self._hours(now_ms - self._ok_ms), limit_h=self._hours(self._limit_ms),
        )  # fmt: skip

    def succeeded(self, ok_ms: int) -> None:
        """刚清理成功，下一轮的宽限从头给；`ok_ms` 已经由调用方写进库。"""
        self._ok_ms, self._due_s = ok_ms, None

    def health(self) -> tuple[SourceHealth, ...]:
        """超期时的一条异常，平时为空；每轮快车道问一次，刚转为超期时记一条错误。"""
        if self._ok_ms is None:
            return ()
        now_ms, was_late = self._clock.now_ms(), self._late
        self._ok_ms = min(self._ok_ms, now_ms)  # 时钟往回校正过：从现在数，别等它追上
        self._late = self._is_late(now_ms - self._ok_ms)
        if not self._late:
            return ()
        if not was_late:
            _log.error(
                "prune_overdue", last_ok_ms=self._ok_ms, now_ms=now_ms,
                age_h=self._hours(now_ms - self._ok_ms), limit_h=self._hours(self._limit_ms),
                awake_since_due_s=round(self._monotonic() - (self._due_s or 0.0)),
                hint="看 background_task_crashed（task=prune）、clock_job_due、clock_job_postponed",
            )  # fmt: skip
        return (SourceHealth(SRC_PRUNE, ok=False, last_ok_ms=self._ok_ms, error=_ERROR),)

    @property
    def _limit_ms(self) -> int:
        return _MISSED * self._interval_ms

    def _is_late(self, age_ms: int) -> bool:
        if age_ms <= self._interval_ms:
            self._due_s = None
            return False
        now_s = self._monotonic()
        if self._due_s is None:
            self._due_s = now_s
        return age_ms > self._limit_ms and now_s - self._due_s >= self._chance_s

    @staticmethod
    def _hours(ms: int) -> float:
        return round(ms / HOUR_MS, 1)


def _parse(text: str | None) -> int | None:
    """库里的值；没有、或不是数字（被人手改坏了）为 None。"""
    return int(text) if text is not None and text.isdecimal() else None
