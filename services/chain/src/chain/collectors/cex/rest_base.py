"""三所 REST 采集器共用的骨架：健康、关闭、按页切窗的历史序列。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from chain.collectors.cex.grid import (
    STEP_MS,
    HasTs,
    align,
    ceil_to,
    finalize,
    floor_to,
    page_windows,
)
from chain.domain import CexVenue, DataRes, RatioKind, SourceHealth
from common.clock import Clock
from common.logging import get_logger
from netkit import HttpClient

__all__ = ["CexRestBase", "HistoryQuery", "RestDeps"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RestDeps:
    """一个采集器的依赖。

    Attributes:
        base_url: 主机地址，不带末尾斜杠。
        quote: 合约的计价币。
        oi_side_factor: 接口的 OI 乘以它得到**单边** OI（规则文件 `oi_side_factor`）。
    """

    http: HttpClient
    clock: Clock
    base_url: str
    quote: str
    oi_side_factor: float


@dataclass(frozen=True, slots=True)
class HistoryQuery:
    """一次历史序列请求。

    Attributes:
        what: 日志里的名字，如 "oi"、"ratio.top_position"。
        page: 每次请求至多多少个点。
        max_age_ms: 接口的保留期；早于它的部分直接不请求。None 表示不限。
    """

    what: str
    symbol: str
    start_ms: int
    end_ms: int
    res: DataRes
    page: int
    max_age_ms: int | None = None


class CexRestBase:
    """公共部分。子类只加自己真实支持的能力方法（运行时用 `isinstance` 判断能力）。"""

    venue: CexVenue

    def __init__(self, deps: RestDeps) -> None:
        self._http = deps.http
        self._clock = deps.clock
        self._base_url = deps.base_url.rstrip("/")
        self._quote = deps.quote
        self._factor = deps.oi_side_factor
        self._log = _log.bind(venue=self.venue)

    def health(self) -> SourceHealth:
        """最近的请求状况；不发请求。"""
        return self._http.health()

    async def aclose(self) -> None:
        """关闭连接池，可重复调用。"""
        await self._http.aclose()

    def _pair(self, symbol: str) -> str:
        return f"{symbol}{self._quote}"

    async def _history[P: HasTs](
        self, query: HistoryQuery, fetch: Callable[[int, int], Awaitable[Sequence[P]]]
    ) -> list[P]:
        """逐页顺序取 `[start_ms, end_ms)`，任何一页失败即整体失败（不返回半截数据）。

        `fetch(lo, hi)` 收到的窗口已对齐网格、至多一页，返回的点允许越界或重复。
        """
        step_ms = STEP_MS[query.res]
        lo, hi = align(query.start_ms, query.end_ms, step_ms)
        now_ms = self._clock.now_ms()
        hi = min(hi, floor_to(now_ms, step_ms) + step_ms)
        if query.max_age_ms is not None:
            lo = max(lo, ceil_to(now_ms - query.max_age_ms, step_ms))
        collected: list[P] = []
        pages = 0
        for lower, upper in page_windows(lo, hi, step_ms, query.page):
            collected.extend(await fetch(lower, upper))
            pages += 1
        points = finalize(collected, lo, hi, step_ms)
        self._log.info(
            "cex_history_fetched",
            what=query.what,
            symbol=query.symbol,
            res=query.res,
            start_ms=query.start_ms,
            end_ms=query.end_ms,
            clipped_start_ms=lo,
            pages=pages,
            points=len(points),
            discarded=len(collected) - len(points),
            first_ms=points[0].ts_ms if points else None,
            last_ms=points[-1].ts_ms if points else None,
        )
        return points

    def _require_kind(self, kind: str, supported: Sequence[RatioKind]) -> RatioKind:
        """把端口传来的 `str` 收窄成支持的口径。"""
        for known in supported:
            if known == kind:
                return known
        raise ValueError(f"{self.venue} 不支持口径 {kind!r}（支持: {sorted(supported)}）")
