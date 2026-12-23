"""稳定币总市值日度历史（DefiLlama 免费接口）。

官方文档（api-docs.defillama.com，2026-12-23 核对）：`/stablecoincharts/all` 不需要密钥，
一次返回自 2017 年起的全部日度点，没有时间参数；免费接口有限流但**没有公布数值**。每个点的
`date` 是 UTC 00:00 的 Unix **秒**（字符串），`totalCirculatingUSD` 按锚定币种分列，
总市值 = 各项之和。

数据许可未清（规格 8.3）：只用于研究，相应因子的 `license_cleared=false`。
"""

from __future__ import annotations

from typing import Final

from common.logging import get_logger
from netkit import TokenBucket
from quant.series import DAY_MS, HOUR_MS
from research.collectors._daily import daily_page
from research.collectors._http import UNDOCUMENTED_RPS, HistoryHttp
from research.collectors._parse import need_float, need_int, need_list, need_map
from research.collectors.base import HistorySource, Page, PointSeries, SeriesKey
from research.config import Settings

__all__ = ["StablecoinHistory", "build"]

_log = get_logger(__name__)

BASE_URL: Final = "https://stablecoins.llama.fi"
PUBLISH_DELAY_MS: Final = 6 * HOUR_MS
"""日末之后多久才算可得（规格 2.1，自定基线）。"""
_PATH: Final = "/stablecoincharts/all"
_GROUP: Final = "public"
_MS_PER_S: Final = 1000
_CAP: Final = PointSeries("stable_cap_usd")


class StablecoinHistory:
    """`HistorySource` 的稳定币市值实现。"""

    name: Final = "stable"

    def __init__(self, http: HistoryHttp, *, base_url: str = BASE_URL) -> None:
        self._http = http
        self._url = f"{base_url}{_PATH}"

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """只有总市值（与标的无关，按标的各存一份）。"""
        return (_CAP,)

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """见 `HistorySource.fetch`；接口一次给全量，永远只有一页。"""
        if series != _CAP:
            raise ValueError(f"稳定币来源没有这条序列: {series.key}")
        body = await self._http.get(self._url, group=_GROUP)
        caps = [_cap(row) for row in need_list(body, _PATH, min_len=1)]
        values = {day_ms: total for day_ms, total in caps if total > 0}
        if len(values) < len(caps):
            _log.warning("history_points_invalid", series=_CAP.key,
                         dropped=len(caps) - len(values))  # fmt: skip
        return daily_page(values, start_ms=start_ms, end_ms=end_ms, delay_ms=PUBLISH_DELAY_MS)

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()


def _cap(row: object) -> tuple[int, float]:
    item = need_map(row, _PATH)
    day_ms = need_int(item.get("date"), _PATH) * _MS_PER_S // DAY_MS * DAY_MS
    parts = need_map(item.get("totalCirculatingUSD"), _PATH)
    return day_ms, sum(need_float(value, _PATH) for value in parts.values())


def build(settings: Settings) -> HistorySource:
    """按配置组装。"""
    limiters = {_GROUP: TokenBucket(UNDOCUMENTED_RPS, 1)}
    return StablecoinHistory(HistoryHttp("stable", limiters=limiters, proxy=settings.http_proxy))
