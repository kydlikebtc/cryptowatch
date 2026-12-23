"""Deribit 长历史：DVOL 小时线的收盘值。

官方文档（docs.deribit.com，2026-12-23 核对）：`public/get_volatility_index_data`，
`resolution` 单位秒；`continuation` 非空表示还有更早的数据。未鉴权请求按 IP 限流
但**没有公布数值**，按每秒 2 次跑；超限的业务码是 10028。单页上限文档没写，
实测 1000 根（正好 1000 根时 `continuation` 为空）。数据自 2021-03-24 00:00 UTC 起（实测）。

返回的 `[ts, 开, 高, 低, 收]` 里 ts 是这一小时的**起点**（实测：当前小时的那根还在变），所以收盘值的
时刻与可得时刻都是 ts + 1 小时。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from netkit import Params, TokenBucket
from quant.series import HOUR_MS, Point
from research.collectors._http import UNDOCUMENTED_RPS, HistoryHttp, SourceBlockedError
from research.collectors._parse import need_float, need_int, need_list, need_map
from research.collectors._window import snapshot_window
from research.collectors.base import HistorySource, Page, PointSeries, SeriesKey
from research.config import Settings
from research.errors import BackfillError

__all__ = ["DeribitHistory", "build"]

BASE_URL: Final = "https://www.deribit.com"
PAGE_ROWS: Final = 1000
_PATH: Final = "/api/v2/public/get_volatility_index_data"
_GROUP: Final = "public"
_TOO_MANY_REQUESTS: Final = 10028
_DVOL: Final = PointSeries("dvol")


class DeribitHistory:
    """`HistorySource` 的 Deribit 实现。"""

    name: Final = "deribit"

    def __init__(self, http: HistoryHttp, *, base_url: str = BASE_URL) -> None:
        self._http = http
        self._base_url = base_url

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """只有 DVOL。"""
        return (_DVOL,)

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """见 `HistorySource.fetch`；`ts_ms` 是小时收盘时刻。"""
        if series != _DVOL:
            raise ValueError(f"Deribit 没有这条序列: {series.key}")
        window = snapshot_window(start_ms, end_ms, HOUR_MS, PAGE_ROWS)
        if window is None:
            return Page((), (), None)
        params: Params = {
            "currency": symbol,
            "start_timestamp": window.start_ms - HOUR_MS,
            "end_timestamp": window.end_ms - HOUR_MS - 1,
            "resolution": "3600",
        }
        body = await self._http.get(f"{self._base_url}{_PATH}", params, group=_GROUP, check=_check)
        result = need_map(need_map(body, _PATH).get("result"), _PATH)
        if result.get("continuation") is not None:
            raise BackfillError(f"deribit: 一页装不下 {PAGE_ROWS} 根，单页上限可能变小了")
        closes = dict(_close(row) for row in need_list(result.get("data"), _PATH))
        points = tuple(Point(ts, ts, closes[ts], None) for ts in sorted(closes) if window.holds(ts))
        return Page((), points, window.next_ms)

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()


def _check(raw: object) -> None:
    error: Mapping[str, Any] | None = need_map(raw, _PATH).get("error")
    if error is None:
        return
    detail = f"{_PATH} {error!r:.200}"
    if need_map(error, _PATH).get("code") == _TOO_MANY_REQUESTS:
        raise SourceBlockedError(detail)
    raise BackfillError(f"deribit: {detail}")


def _close(row: object) -> tuple[int, float]:
    columns = need_list(row, _PATH, min_len=5)
    return need_int(columns[0], _PATH) + HOUR_MS, need_float(columns[4], _PATH)


def build(settings: Settings) -> HistorySource:
    """按配置组装。"""
    limiters = {_GROUP: TokenBucket(UNDOCUMENTED_RPS, 1)}
    return DeribitHistory(HistoryHttp("deribit", limiters=limiters, proxy=settings.http_proxy))
