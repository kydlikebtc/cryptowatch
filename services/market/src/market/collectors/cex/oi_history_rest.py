"""未平仓量历史的公共部分：窗口对齐网格、按页切小窗口顺序拉取、去重升序。

各所接口在 `limit` 小于窗口点数时都只留较新的一端，所以翻页不靠游标，而是把窗口切成每段恰好不超过
一页的小窗口：与返回顺序无关。各所的字段映射与时刻语义在各自的 `<venue>_parse_rest.py`。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass

from market.domain import OiSnap
from market.ports_p5 import OI_PERIOD_MS, OiPeriod

__all__ = ["OiQuery", "OiWindowFetch", "fetch_oi_pages"]

OiWindowFetch = Callable[[int, int], Awaitable[Sequence[OiSnap]]]
"""取一页：参数是快照时刻的左闭右开窗口，两端都在网格上。"""


@dataclass(frozen=True, slots=True)
class OiQuery:
    """一次历史查询。`oldest_ms` 是交易所还留着的最早时刻；None 表示不必收紧。"""

    start_ms: int
    end_ms: int
    period: OiPeriod
    page: int
    oldest_ms: int | None = None

    @property
    def step_ms(self) -> int:
        return OI_PERIOD_MS[self.period]

    def bounds(self) -> tuple[int, int]:
        """`[start_ms, end_ms)` 里的整步时刻，左端收紧到保留期内。"""
        start = self.start_ms if self.oldest_ms is None else max(self.start_ms, self.oldest_ms)
        return _ceil_to(start, self.step_ms), _ceil_to(self.end_ms, self.step_ms)

    def pages(self) -> Iterator[tuple[int, int]]:
        """每段至多 `page` 个点的小窗口，从旧到新。"""
        cursor, end = self.bounds()
        span = self.page * self.step_ms
        while cursor < end:
            upper = min(cursor + span, end)
            yield cursor, upper
            cursor = upper


def _ceil_to(ts_ms: int, step_ms: int) -> int:
    return -(-ts_ms // step_ms) * step_ms


def _finalize(snaps: Iterable[OiSnap], query: OiQuery) -> list[OiSnap]:
    lo, hi = query.bounds()
    by_ts = {s.ts_ms: s for s in snaps if lo <= s.ts_ms < hi and s.ts_ms % query.step_ms == 0}
    return [by_ts[ts] for ts in sorted(by_ts)]


async def fetch_oi_pages(query: OiQuery, fetch: OiWindowFetch) -> tuple[list[OiSnap], int]:
    """逐页拉取（限流在 `HttpClient` 里），返回（窗口内的点，页数）。任何一页失败就整体失败。"""
    collected: list[OiSnap] = []
    pages = 0
    for lower, upper in query.pages():
        collected.extend(await fetch(lower, upper))
        pages += 1
    return _finalize(collected, query), pages
