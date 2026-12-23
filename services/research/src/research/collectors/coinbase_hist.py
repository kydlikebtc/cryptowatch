"""Coinbase 现货长历史：BTC-USD 的 15m 与 1h K 线。

官方文档（docs.cdp.coinbase.com，2026-12-23 核对）：`/products/<id>/candles` 每次最多 300 根，
粒度只有 60 / 300 / 900 / 3600 / 21600 / 86400 秒（没有 4 小时）；公开端点每 IP 每秒 10 次，
超限 429。列为 `[时刻（秒）, 低, 高, 开, 收, 量]`，没有主动买卖量；没有成交的时段不返回。
`start` / `end` 两端都含（文档没写，实测）。
"""

from __future__ import annotations

from typing import Final

from netkit import Params
from quant.series import TF_MS, Bar
from research.collectors._http import HistoryHttp, bucket
from research.collectors._parse import bars_page, make_bar, need_int, need_list
from research.collectors._window import closed_window
from research.collectors.base import BarSeries, HistorySource, Page, SeriesKey
from research.config import Settings
from research.storage.series import STORED_TFS

__all__ = ["CoinbaseHistory", "build"]

BASE_URL: Final = "https://api.exchange.coinbase.com"
REQUESTS_PER_S: Final = 10.0
PAGE_ROWS: Final = 300
_GROUP: Final = "public"
_MS_PER_S: Final = 1000


class CoinbaseHistory:
    """`HistorySource` 的 Coinbase 实现。"""

    name: Final = "coinbase"

    def __init__(self, http: HistoryHttp, *, base_url: str = BASE_URL) -> None:
        self._http = http
        self._base_url = base_url

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """现货 15m（溢价因子用）与 1h。"""
        return tuple(BarSeries("coinbase", "spot", tf) for tf in STORED_TFS)

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """见 `HistorySource.fetch`。"""
        if not isinstance(series, BarSeries):
            raise ValueError(f"Coinbase 没有这条序列: {series.key}")
        step_ms = TF_MS[series.tf]
        window = closed_window(start_ms, end_ms, step_ms, PAGE_ROWS)
        if window is None:
            return Page((), (), None)
        params: Params = {
            "granularity": step_ms // _MS_PER_S,
            "start": window.start_ms // _MS_PER_S,
            "end": (window.end_ms - step_ms) // _MS_PER_S,
        }
        url = f"{self._base_url}/products/{symbol}-USD/candles"
        body = await self._http.get(url, params, group=_GROUP)
        rows = need_list(body, "coinbase candles")
        return bars_page(series.key, window, [_bar(row, step_ms) for row in rows])

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()


def _bar(row: object, step_ms: int) -> Bar | None:
    what = "coinbase candle"
    ts_s, low, high, open_, close, volume = need_list(row, what, min_len=6)[:6]
    open_ms = need_int(ts_s, what) * _MS_PER_S
    return make_bar(open_ms, step_ms, (open_, high, low, close), volume, None, what)


def build(settings: Settings) -> HistorySource:
    """按配置组装。"""
    limiters = {_GROUP: bucket(REQUESTS_PER_S, settings.backfill_rate_share)}
    return CoinbaseHistory(HistoryHttp("coinbase", limiters=limiters, proxy=settings.http_proxy))
