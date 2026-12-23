"""币安长历史：U 本位永续 / 现货 / 标记价 K 线、已结算费率、基差、QQQ 永续价。

官方文档（developers.binance.com 与 binance-spot-api-docs，2026-12-23 核对）：
- `/fapi/v1/klines`、`/fapi/v1/markPriceKlines`：limit 500–1000 权重 5；IP 上限 2400 权重 / 分钟。
- `/api/v3/klines`：权重 2，limit ≤ 1000；IP 上限 6000 权重 / 分钟。
- `/fapi/v1/fundingRate`：升序，起止都含；limit > 200 时 100 次 / 5 分钟 / IP（≤ 200 与
  fundingInfo 共用 500 次 / 5 分钟，线上服务在用，所以这里固定走大页）。`rateType=Special`
  是分红类附加费率，不算进来。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final, Literal

from netkit import Params
from quant.series import TF_MS, Bar, Point
from research.collectors._funding import LOOKBACK_MS, settled_page
from research.collectors._http import HistoryHttp, bucket
from research.collectors._parse import (
    bars_page,
    make_bar,
    need_float,
    need_int,
    need_list,
    need_map,
)
from research.collectors._window import Window, closed_window
from research.collectors.base import BarSeries, HistorySource, Page, PointSeries, SeriesKey
from research.config import Settings
from research.storage.series import StoredTf

__all__ = ["BinanceHistory", "build"]

FAPI_URL: Final = "https://fapi.binance.com"
SPOT_URL: Final = "https://api.binance.com"
FAPI_WEIGHT_PER_S: Final = 2400 / 60
SPOT_WEIGHT_PER_S: Final = 6000 / 60
FUNDING_REQUESTS_PER_S: Final = 100 / 300
PAGE_ROWS: Final = 1000
_FAPI_KLINE_WEIGHT: Final = 5
_SPOT_KLINE_WEIGHT: Final = 2

_Kind = Literal["perp", "spot", "mark"]
_KINDS: Final[tuple[_Kind, ...]] = ("perp", "spot", "mark")
_TFS: Final[tuple[StoredTf, ...]] = ("15m", "1h")
_ENDPOINTS: Final[Mapping[_Kind, tuple[str, str, int]]] = {
    "perp": ("fapi", "/fapi/v1/klines", _FAPI_KLINE_WEIGHT),
    "mark": ("fapi", "/fapi/v1/markPriceKlines", _FAPI_KLINE_WEIGHT),
    "spot": ("spot", "/api/v3/klines", _SPOT_KLINE_WEIGHT),
}
# K 线数组的列：开盘时刻、开、高、低、收、成交量、…、主动买入量（base）。
_VOLUME: Final = 5
_TAKER_BUY: Final = 9
_COLUMNS: Final = 10
_FUNDING: Final = "funding_8h_pct:binance"
_BASIS: Final = "basis_pct:binance"
_QQQ: Final = "qqq_px:binance"
_QQQ_PAIR: Final = "QQQUSDT"


class BinanceHistory:
    """`HistorySource` 的币安实现。"""

    name: Final = "binance"

    def __init__(
        self,
        http: HistoryHttp,
        *,
        fapi_url: str = FAPI_URL,
        spot_url: str = SPOT_URL,
        page_rows: int = PAGE_ROWS,
    ) -> None:
        self._http = http
        self._hosts = {"fapi": fapi_url, "spot": spot_url}
        self._page_rows = page_rows

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """永续 / 现货 / 标记价的 15m 与 1h，加三条点序列。"""
        bars = tuple(BarSeries("binance", kind, tf) for kind in _KINDS for tf in _TFS)
        return (*bars, PointSeries(_FUNDING), PointSeries(_BASIS), PointSeries(_QQQ))

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """见 `HistorySource.fetch`。"""
        pair = f"{symbol}USDT"
        if isinstance(series, BarSeries):
            return await self._bars(pair, series, start_ms, end_ms)
        if series.metric == _FUNDING:
            return await self._funding(pair, start_ms, end_ms)
        if series.metric == _BASIS:
            return await self._basis(pair, start_ms, end_ms)
        if series.metric == _QQQ:
            return await self._qqq(start_ms, end_ms)
        raise ValueError(f"币安没有这条序列: {series.key}")

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()

    async def _klines(
        self, kind: _Kind, pair: str, tf: StoredTf, window: Window
    ) -> list[Bar | None]:
        group, path, weight = _ENDPOINTS[kind]
        params: Params = {
            "symbol": pair, "interval": tf, "startTime": window.start_ms,
            "endTime": window.end_ms - 1, "limit": self._page_rows,
        }  # fmt: skip
        body = await self._http.get(f"{self._hosts[group]}{path}", params, group=group, cost=weight)
        return [_bar(row, kind, tf) for row in need_list(body, path)]

    async def _bars(self, pair: str, series: BarSeries, start_ms: int, end_ms: int) -> Page:
        window = closed_window(start_ms, end_ms, TF_MS[series.tf], self._page_rows)
        if window is None:
            return Page((), (), None)
        kind = next(kind for kind in _KINDS if kind == series.market)
        return bars_page(series.key, window, await self._klines(kind, pair, series.tf, window))

    async def _basis(self, pair: str, start_ms: int, end_ms: int) -> Page:
        """标记价收盘 ÷ 现货收盘 − 1；两边同一根 15m 条都在才有点。"""
        window = closed_window(start_ms, end_ms, TF_MS["15m"], self._page_rows)
        if window is None:
            return Page((), (), None)
        mark = bars_page(f"{_BASIS}:mark", window, await self._klines("mark", pair, "15m", window))
        spot = bars_page(f"{_BASIS}:spot", window, await self._klines("spot", pair, "15m", window))
        spot_close = {bar.open_ms: bar.close for bar in spot.bars}
        points = tuple(
            Point(bar.open_ms, bar.close_ms, (bar.close / spot_close[bar.open_ms] - 1) * 100, None)
            for bar in mark.bars
            if bar.open_ms in spot_close
        )
        return Page((), points, window.next_ms)

    async def _qqq(self, start_ms: int, end_ms: int) -> Page:
        window = closed_window(start_ms, end_ms, TF_MS["1h"], self._page_rows)
        if window is None:
            return Page((), (), None)
        page = bars_page(_QQQ, window, await self._klines("perp", _QQQ_PAIR, "1h", window))
        points = tuple(Point(bar.open_ms, bar.close_ms, bar.close, None) for bar in page.bars)
        return Page((), points, page.next_ms)

    async def _funding(self, pair: str, start_ms: int, end_ms: int) -> Page:
        path = "/fapi/v1/fundingRate"
        params: Params = {
            "symbol": pair, "startTime": max(0, start_ms - LOOKBACK_MS), "endTime": end_ms - 1,
            "limit": self._page_rows,
        }  # fmt: skip
        url = f"{self._hosts['fapi']}{path}"
        rows = need_list(await self._http.get(url, params, group="funding"), path)
        settled = [_settlement(row, path) for row in rows]
        more = len(rows) >= self._page_rows
        until = max(ts for ts, _ in settled) + 1 if more and settled else end_ms
        regular = [(ts, rate) for ts, rate in settled if rate is not None]
        return settled_page(
            _FUNDING, regular, start_ms=start_ms, end_ms=end_ms, known_until_ms=until
        )


def _bar(row: object, kind: _Kind, tf: StoredTf) -> Bar | None:
    columns: Sequence[Any] = need_list(row, f"binance {kind} kline", min_len=_COLUMNS)
    # 标记价没有成交，买卖量不适用（接口恒给 "0"），记成 None 而不是 0。
    buy = None if kind == "mark" else columns[_TAKER_BUY]
    what = f"binance {kind} kline"
    open_ms = need_int(columns[0], what)
    return make_bar(open_ms, TF_MS[tf], columns[1:5], columns[_VOLUME], buy, what)


def _settlement(row: object, what: str) -> tuple[int, float | None]:
    """（结算时刻，费率）；分红类附加费率的费率位给 None。"""
    item = need_map(row, what)
    ts_ms = need_int(item.get("fundingTime"), what)
    special = item.get("rateType", "Regular") != "Regular"
    return ts_ms, None if special else need_float(item.get("fundingRate"), what)


def build(settings: Settings) -> HistorySource:
    """按配置组装。"""
    share = settings.backfill_rate_share
    limiters = {
        "fapi": bucket(FAPI_WEIGHT_PER_S, share, max_cost=_FAPI_KLINE_WEIGHT),
        "spot": bucket(SPOT_WEIGHT_PER_S, share, max_cost=_SPOT_KLINE_WEIGHT),
        "funding": bucket(FUNDING_REQUESTS_PER_S, share),
    }
    return BinanceHistory(HistoryHttp("binance", limiters=limiters, proxy=settings.http_proxy))
