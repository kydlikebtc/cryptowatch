"""Hyperliquid 长历史：已结算费率。

官方文档（hyperliquid.gitbook.io 的 rate-limits 与 info 页，2026-12-23 核对）：
- 每 IP 每分钟 1200 权重；`fundingHistory` 基础权重 20，**另按返回条数每 20 条加 1**，
  满页 500 条共 45。
- 带时间范围的响应最多 500 条、升序，用最后一条的时刻继续翻。

实测：最早 2023-05-12 00:00 UTC；2023-06-08 之前每 8 小时结算一次，之后每小时一次，所以折算
8 小时等效费率不能一律乘 8（见 `_funding`）。

这个主机的额度与持仓服务、行情服务共用，回补固定在每分钟 100 权重以内。
"""

from __future__ import annotations

from typing import Any, Final

from netkit import Params, TokenBucket
from research.collectors._funding import LOOKBACK_MS, settled_page
from research.collectors._http import HistoryHttp
from research.collectors._parse import need_float, need_int, need_list, need_map
from research.collectors.base import HistorySource, Page, PointSeries, SeriesKey
from research.config import Settings

__all__ = ["HyperliquidHistory", "build", "weight_budget_per_min"]

BASE_URL: Final = "https://api.hyperliquid.xyz"
WEIGHT_PER_MIN: Final = 1200
BACKFILL_WEIGHT_CAP: Final = 100
"""回补每分钟最多用的权重（规格 2.4），不随占比放大。"""
PAGE_ROWS: Final = 500
PAGE_WEIGHT: Final = 20 + PAGE_ROWS // 20
FIRST_MS: Final = 1_683_849_600_000
"""2023-05-12 00:00 UTC，`startTime=0` 时返回的第一条。更早的区间直接跳过，不白耗权重。"""
_GROUP: Final = "info"
_FUNDING: Final = PointSeries("funding_8h_pct:hyperliquid")


class HyperliquidHistory:
    """`HistorySource` 的 Hyperliquid 实现。"""

    name: Final = "hyperliquid"

    def __init__(
        self, http: HistoryHttp, *, base_url: str = BASE_URL, page_rows: int = PAGE_ROWS
    ) -> None:
        self._http = http
        self._url = f"{base_url}/info"
        self._page_rows = page_rows

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """只有费率：持仓量没有历史接口，K 线只留最近 5000 根。"""
        return (_FUNDING,)

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """见 `HistorySource.fetch`。"""
        if series != _FUNDING:
            raise ValueError(f"Hyperliquid 没有这条序列: {series.key}")
        start_ms = max(start_ms, FIRST_MS)
        if start_ms >= end_ms:
            return Page((), (), None)
        request: Params = {
            "type": "fundingHistory", "coin": symbol, "startTime": start_ms - LOOKBACK_MS,
            "endTime": end_ms - 1,
        }  # fmt: skip
        body = await self._http.get(self._url, request, group=_GROUP, cost=PAGE_WEIGHT)
        settled = [_settlement(row) for row in need_list(body, _FUNDING.metric)]
        more = len(settled) >= self._page_rows
        until = max(ts for ts, _ in settled) + 1 if more else end_ms
        return settled_page(
            _FUNDING.metric, settled, start_ms=start_ms, end_ms=end_ms, known_until_ms=until
        )

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()


def _settlement(row: Any) -> tuple[int, float]:
    what = _FUNDING.metric
    item = need_map(row, what)
    return need_int(item.get("time"), what), need_float(item.get("fundingRate"), what)


def weight_budget_per_min(share: float) -> float:
    """每分钟的权重预算：公开限额 × 占比，且不超过固定上限。"""
    return min(WEIGHT_PER_MIN * share, BACKFILL_WEIGHT_CAP)


def build(settings: Settings) -> HistorySource:
    """按配置组装。

    令牌桶容量是一页（45），每分钟只补预算的一半：任意 60 秒最多 45 + 50 = 95，不会超过 100。
    """
    half_rate_per_s = weight_budget_per_min(settings.backfill_rate_share) / 2 / 60
    limiters = {_GROUP: TokenBucket(half_rate_per_s, PAGE_WEIGHT)}
    http = HistoryHttp("hyperliquid", limiters=limiters, proxy=settings.http_proxy, post_json=True)
    return HyperliquidHistory(http)
