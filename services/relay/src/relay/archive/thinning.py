"""抽稀与保留（P4 规格第 11 节，默认值是自定基线）。

7 天内全留；7–30 天每块每 5 分钟留一份；30 天以上每小时留一份；超过 365 天删除。
「每 N 分钟一份」按 UTC 对齐的格子算，留每格最早的一份：规则与运行时刻无关，重复跑结果不变。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from relay.archive.store import ArchiveStore, Merge
from relay.config import Settings

DEFAULT_BATCH: Final = 200  # 一个事务最多删多少行上下：让写入线程能在步与步之间落新块
_S: Final = 1000
_DAY_MS: Final = 86_400_000


@dataclass(frozen=True, slots=True)
class Tier:
    """`[start_ms, end_ms)` 内每 `step_ms` 留一份。"""

    start_ms: int
    end_ms: int
    step_ms: int


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    full_ms: int
    mid_ms: int
    mid_step_ms: int
    coarse_step_ms: int
    max_ms: int

    @classmethod
    def from_settings(cls, settings: Settings) -> RetentionPolicy:
        return cls(
            full_ms=settings.archive_full_days * _DAY_MS,
            mid_ms=settings.archive_mid_days * _DAY_MS,
            mid_step_ms=settings.archive_mid_step_s * _S,
            coarse_step_ms=settings.archive_coarse_step_s * _S,
            max_ms=settings.archive_max_days * _DAY_MS,
        )

    def tiers(self, now_ms: int) -> tuple[Tier, Tier]:
        mid_start = now_ms - self.mid_ms
        return (
            Tier(now_ms - self.max_ms, mid_start, self.coarse_step_ms),
            Tier(mid_start, now_ms - self.full_ms, self.mid_step_ms),
        )

    def expire_before(self, now_ms: int) -> int:
        return now_ms - self.max_ms


def plan_merges(times: Sequence[int], step_ms: int) -> tuple[Merge, ...]:
    """升序的生成时刻 → 要合并的格子：每格留第一份，其余删掉。只有一份的格子不出现。"""
    buckets = (tuple(items) for _, items in groupby(times, key=lambda t: t // step_ms))
    return tuple(Merge(first, rest) for first, *others in buckets if (rest := tuple(others)))


def _chunks(merges: Sequence[Merge], batch: int) -> Iterator[tuple[Merge, ...]]:
    chunk: tuple[Merge, ...] = ()
    size = 0
    for item in merges:
        chunk, size = (*chunk, item), size + len(item.doomed_ms)
        if size >= batch:
            yield chunk
            chunk, size = (), 0
    if chunk:
        yield chunk


class Thinner:
    def __init__(
        self, store: ArchiveStore, policy: RetentionPolicy, *, batch: int = DEFAULT_BATCH
    ) -> None:
        self._store = store
        self._policy = policy
        self._batch = batch

    def steps(self, now_ms: int) -> Iterator[int]:
        """逐步执行一轮抽稀；每走一步提交一个小事务并给出删掉的行数，调用方可以随时停下。

        Raises:
            ArchiveError: 归档库读写失败。
        """
        for name in self._store.block_names():
            yield from self._expire(name, self._policy.expire_before(now_ms))
            for tier in self._policy.tiers(now_ms):
                times = self._store.times(name, tier.start_ms, tier.end_ms)
                for chunk in _chunks(plan_merges(times, tier.step_ms), self._batch):
                    yield self._store.merge(name, chunk)

    def _expire(self, name: str, before_ms: int) -> Iterator[int]:
        while removed := self._store.expire(name, before_ms, limit=self._batch):
            yield removed
