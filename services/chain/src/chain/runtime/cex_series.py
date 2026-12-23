"""CEX 历史序列的两件运行时小事：取最近一段并落库、给历史回补用的暂存库。

取哪些序列、各多久由采集层的 `DEFAULT_PLAN` 决定（规格 3.3），这里只展开，不另立一份。
"""

from __future__ import annotations

import asyncio
from bisect import bisect_left, insort
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Final, cast

from chain.collectors.cex.backfill import DEFAULT_PLAN, SeriesPlan
from chain.domain import CexVenue, OiPoint, RatioKind, RatioPoint, TakerPoint
from chain.ports import CexCollector, CexStore, OiHistorySource, RatioSource, TakerVolumeSource
from chain.runtime.tuning import DAY_MS, HOUR_MS, STEP5_MS

__all__ = ["Series", "StagedCexStore", "series_of", "stored_points", "sync_window"]

_KINDS: Final[tuple[RatioKind, ...]] = ("top_position", "top_account", "all_account")
_Point = OiPoint | RatioPoint | TakerPoint


@dataclass(frozen=True, slots=True)
class Series:
    """一所的一条序列；`kind` 只有多空统计才有。"""

    venue: CexVenue
    plan: SeriesPlan
    kind: RatioKind | None = None

    @property
    def name(self) -> str:
        """与回补报告里的名字一致，如 "okx.ratio.top_position.1h"。"""
        middle = "" if self.kind is None else f".{self.kind}"
        return f"{self.venue}.{self.plan.metric}{middle}.{self.plan.res}"

    @property
    def step_ms(self) -> int:
        return STEP5_MS if self.plan.res == "5m" else HOUR_MS

    @property
    def page_ms(self) -> int:
        """一页请求覆盖的时长。"""
        return self.plan.chunk * self.step_ms


def _supports(collector: CexCollector, plan: SeriesPlan) -> bool:
    if plan.metric == "oi":
        return isinstance(collector, OiHistorySource)
    return isinstance(collector, TakerVolumeSource)


def series_of(collector: CexCollector) -> tuple[Series, ...]:
    """该采集器真实支持的全部序列（能力用 `isinstance` 判断）。"""
    found: list[Series] = []
    for plan in DEFAULT_PLAN[collector.venue]:
        if plan.metric == "ratio":
            if isinstance(collector, RatioSource):
                kinds = [kind for kind in _KINDS if kind in collector.ratio_kinds]
                found += [Series(collector.venue, plan, kind) for kind in kinds]
        elif _supports(collector, plan):
            found.append(Series(collector.venue, plan))
    return tuple(found)


def stored_points(
    store: CexStore, series: Series, symbol: str, start_ms: int, end_ms: int
) -> tuple[_Point, ...]:
    """库里这条序列在 `[start_ms, end_ms)` 的点，升序（同步）。"""
    venue, res = series.venue, series.plan.res
    if series.plan.metric == "oi":
        return store.oi_points(venue, symbol, res, start_ms, end_ms)
    if series.kind is not None:
        return store.ratio_points(venue, symbol, series.kind, res, start_ms, end_ms)
    return store.taker_points(venue, symbol, res, start_ms, end_ms)


async def sync_window(
    collector: CexCollector,
    series: Series,
    store: CexStore,
    symbol: str,
    start_ms: int,
    end_ms: int,
) -> int | None:
    """取 `[start_ms, end_ms)` 并在线程里落库，返回最新一点的时刻；一个点都没有为 None。

    Raises:
        netkit.CollectorError: 取数失败。
        chain.errors.StorageError: 写库失败。
        TypeError: 采集器不支持这条序列。
    """
    res = series.plan.res
    job: Callable[[], int]
    points: Sequence[_Point]
    if series.plan.metric == "oi" and isinstance(collector, OiHistorySource):
        points = oi = await collector.fetch_oi_history(symbol, start_ms, end_ms, res)
        job = partial(store.upsert_oi, oi)
    elif series.kind is not None and isinstance(collector, RatioSource):
        points = ratios = await collector.fetch_ratios(symbol, series.kind, start_ms, end_ms, res)
        job = partial(store.upsert_ratios, ratios)
    elif series.plan.metric == "taker" and isinstance(collector, TakerVolumeSource):
        points = taker = await collector.fetch_taker(symbol, start_ms, end_ms, res)
        job = partial(store.upsert_taker, taker)
    else:
        raise TypeError(f"{collector.venue} 不支持 {series.name}")
    if not points:
        return None
    await asyncio.to_thread(job)
    return points[-1].ts_ms


class StagedCexStore:
    """历史回补的暂存库：查的是事先读进内存的时刻，写的先攒着，由 `flush` 在线程里落库。

    `run_cex_backfill` 在事件循环里直接调存储的同步方法；命令行里没有别的事，无所谓，常驻服务里
    会一次次卡住成交流。它只用到「某段有几个点」与三个 upsert，这里就只实现这几个。
    """

    def __init__(self, store: CexStore) -> None:
        self._store = store
        self._known: dict[str, list[int]] = {}
        self._pending: list[tuple[Callable[[Any], int], Sequence[_Point]]] = []

    async def load(self, series: Sequence[Series], symbol: str, now_ms: int) -> None:
        """把各序列已有的时刻读进来。"""

        def read() -> dict[str, list[int]]:
            return {
                item.name: [
                    point.ts_ms
                    for point in stored_points(
                        self._store,
                        item,
                        symbol,
                        now_ms - (item.plan.days + 1) * DAY_MS,
                        now_ms + 1,
                    )
                ]
                for item in series
            }

        self._known = await asyncio.to_thread(read)

    def as_store(self) -> CexStore:
        """按存储协议交给回补；没实现的方法一旦被用到会立刻报错。"""
        return cast("CexStore", self)

    async def flush(self) -> None:
        """落库攒下的点；失败的放回去。

        Raises:
            chain.errors.StorageError: 写库失败。
        """
        batch, self._pending = self._pending, []
        for index, (save, points) in enumerate(batch):
            try:
                await asyncio.to_thread(save, points)
            except BaseException:
                self._pending = [*batch[index:], *self._pending]
                raise

    # ------------------------------------------------------------ 回补用到的方法
    def oi_points(
        self, venue: str, _symbol: str, res: str, start_ms: int, end_ms: int
    ) -> Sequence[int]:
        return self._slice(f"{venue}.oi.{res}", start_ms, end_ms)

    def ratio_points(
        self, venue: str, _symbol: str, kind: str, res: str, start_ms: int, end_ms: int
    ) -> Sequence[int]:
        return self._slice(f"{venue}.ratio.{kind}.{res}", start_ms, end_ms)

    def taker_points(
        self, venue: str, _symbol: str, res: str, start_ms: int, end_ms: int
    ) -> Sequence[int]:
        return self._slice(f"{venue}.taker.{res}", start_ms, end_ms)

    def upsert_oi(self, points: Sequence[OiPoint]) -> int:
        return self._stage(self._store.upsert_oi, points, lambda p: f"{p.venue}.oi.{p.res}")

    def upsert_ratios(self, points: Sequence[RatioPoint]) -> int:
        return self._stage(
            self._store.upsert_ratios, points, lambda p: f"{p.venue}.ratio.{p.kind}.{p.period}"
        )

    def upsert_taker(self, points: Sequence[TakerPoint]) -> int:
        return self._stage(self._store.upsert_taker, points, lambda p: f"{p.venue}.taker.{p.res}")

    def _slice(self, name: str, start_ms: int, end_ms: int) -> Sequence[int]:
        known = self._known.get(name, [])
        return known[bisect_left(known, start_ms) : bisect_left(known, end_ms)]

    def _stage(
        self, save: Callable[[Any], int], points: Sequence[Any], name_of: Callable[[Any], str]
    ) -> int:
        self._pending.append((save, points))
        for point in points:
            known = self._known.setdefault(name_of(point), [])
            at = bisect_left(known, point.ts_ms)
            if at == len(known) or known[at] != point.ts_ms:
                insort(known, point.ts_ms)
        return len(points)
