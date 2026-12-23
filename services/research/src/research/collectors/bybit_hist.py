"""Bybit 长历史：USDT 永续 1h K 线、单边持仓量、已结算费率、账户多空比、QQQ 永续价。

官方文档（bybit-exchange.github.io/docs/v5，2026-12-23 核对）：
- 限额：每 IP 5 秒 600 次；超限返回 HTTP 403，要求停 10 分钟。
- `/v5/market/open-interest`：`openInterest` 是多空两侧之和，`singleOpenInterest` 是单边；
  `intervalTime=1h`，limit ≤ 200。连续数据自 2020-08-04 08:00 UTC 起，
  之前只有 2020-07-20 08:00 孤立的一条（实测，多空比相同）。
- `/v5/market/funding/history`：起止要一起给，limit ≤ 200；超过单页上限时返回最新的一批（实测）。
- `/v5/market/account-ratio`：limit ≤ 500。文档没写时间戳是周期起点还是终点；
  实测 1h 与 5min 两种周期在同一时刻的值相同、整点过后一分多钟就能取到且不再变化，因此是**该时刻的
  快照**，`avail = ts` 不含未来信息。持仓量同样如此。
- `/v5/market/kline`：降序，limit ≤ 1000，线性合约成交量是 base 币；没有主动买卖量。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from common.logging import get_logger
from netkit import Params, RetryableResponseError
from quant.series import HOUR_MS, Bar, Point
from research.collectors._funding import LOOKBACK_MS, settled_page
from research.collectors._http import HistoryHttp, SourceBlockedError, bucket
from research.collectors._parse import (
    bars_page,
    make_bar,
    need_float,
    need_int,
    need_list,
    need_map,
)
from research.collectors._window import Window, closed_window, snapshot_window
from research.collectors.base import BarSeries, HistorySource, Page, PointSeries, SeriesKey
from research.config import Settings
from research.errors import BackfillError

__all__ = ["BybitHistory", "build"]

_log = get_logger(__name__)

BASE_URL: Final = "https://api.bybit.com"
REQUESTS_PER_S: Final = 600 / 5
KLINE_ROWS: Final = 1000
OI_ROWS: Final = 200
RATIO_ROWS: Final = 500
FUNDING_ROWS: Final = 200
_GROUP: Final = "public"
_OI_BOTH_SIDES: Final = 2
_RATE_LIMIT_CODES: Final = frozenset({10006, 10018})
"""10006 请求过于频繁、10018 超过 IP 限额（错误码页）。"""
_TRANSIENT_CODES: Final = frozenset({10000, 10016})
"""10000 服务端超时、10016 服务内部错误（错误码页）。"""
_BARS: Final = BarSeries("bybit", "perp", "1h")
_FUNDING: Final = "funding_8h_pct:bybit"
_OI: Final = "oi_base:bybit"
_RATIO: Final = "ls.acct:bybit"
_QQQ: Final = "qqq_px:bybit"
_QQQ_PAIR: Final = "QQQUSDT"


class BybitHistory:
    """`HistorySource` 的 Bybit 实现。"""

    name: Final = "bybit"

    def __init__(self, http: HistoryHttp, *, base_url: str = BASE_URL) -> None:
        self._http = http
        self._base_url = base_url

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """永续 1h K 线与四条点序列。"""
        return (_BARS, *(PointSeries(m) for m in (_OI, _FUNDING, _RATIO, _QQQ)))

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """见 `HistorySource.fetch`。"""
        pair = f"{symbol}USDT"
        if series == _BARS:
            return await self._bars(series.key, pair, start_ms, end_ms)
        if isinstance(series, PointSeries):
            if series.metric == _OI:
                return await self._oi(pair, start_ms, end_ms)
            if series.metric == _FUNDING:
                return await self._funding(pair, start_ms, end_ms)
            if series.metric == _RATIO:
                return await self._ratio(pair, start_ms, end_ms)
            if series.metric == _QQQ:
                page = await self._bars(_QQQ, _QQQ_PAIR, start_ms, end_ms)
                points = tuple(Point(b.open_ms, b.close_ms, b.close, None) for b in page.bars)
                return Page((), points, page.next_ms)
        raise ValueError(f"Bybit 没有这条序列: {series.key}")

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()

    async def _list(self, path: str, params: Params) -> Sequence[Any]:
        """公共外壳：检查业务码，返回 `result.list`。"""
        body = await self._http.get(
            f"{self._base_url}{path}",
            {"category": "linear", **params},
            group=_GROUP,
            check=lambda raw: _check(raw, path),
        )
        return need_list(need_map(need_map(body, path).get("result"), path).get("list"), path)

    async def _bars(self, what: str, pair: str, start_ms: int, end_ms: int) -> Page:
        window = closed_window(start_ms, end_ms, HOUR_MS, KLINE_ROWS)
        if window is None:
            return Page((), (), None)
        params: Params = {
            "symbol": pair, "interval": "60", "start": window.start_ms, "end": window.end_ms - 1,
            "limit": KLINE_ROWS,
        }  # fmt: skip
        rows = await self._list("/v5/market/kline", params)
        return bars_page(what, window, [_bar(row) for row in rows])

    async def _oi(self, pair: str, start_ms: int, end_ms: int) -> Page:
        window = snapshot_window(start_ms, end_ms, HOUR_MS, OI_ROWS)
        if window is None:
            return Page((), (), None)
        params: Params = {"symbol": pair, "intervalTime": "1h", **_span(window), "limit": OI_ROWS}
        rows = await self._list("/v5/market/open-interest", params)
        values = [_single_side(need_map(row, _OI)) for row in rows]
        halved = sum(1 for _, _, fallback in values if fallback)
        if halved:
            _log.warning("oi_single_side_missing", series=_OI, rows=halved, used="openInterest ÷ 2",
                         from_ms=window.start_ms, to_ms=window.end_ms)  # fmt: skip
        return _points_page(_OI, window, [(ts, value) for ts, value, _ in values])

    async def _ratio(self, pair: str, start_ms: int, end_ms: int) -> Page:
        window = snapshot_window(start_ms, end_ms, HOUR_MS, RATIO_ROWS)
        if window is None:
            return Page((), (), None)
        params: Params = {"symbol": pair, "period": "1h", **_span(window), "limit": RATIO_ROWS}
        rows = await self._list("/v5/market/account-ratio", params)
        return _points_page(_RATIO, window, [_long_short(need_map(r, _RATIO)) for r in rows])

    async def _funding(self, pair: str, start_ms: int, end_ms: int) -> Page:
        # 按最密的 1 小时结算留足余量：窗口（含前文）里最多 200 次结算，单页装得下。
        since = max(0, start_ms - LOOKBACK_MS)
        until = min(since + FUNDING_ROWS * HOUR_MS, end_ms)
        params: Params = {
            "symbol": pair, "startTime": since, "endTime": until - 1, "limit": FUNDING_ROWS,
        }  # fmt: skip
        settled = []
        for row in await self._list("/v5/market/funding/history", params):
            item = need_map(row, _FUNDING)
            ts_ms = need_int(item.get("fundingRateTimestamp"), _FUNDING)
            settled.append((ts_ms, need_float(item.get("fundingRate"), _FUNDING)))
        return settled_page(
            _FUNDING, settled, start_ms=start_ms, end_ms=end_ms, known_until_ms=until
        )


def _span(window: Window) -> dict[str, int]:
    """起止两端都含。"""
    return {"startTime": window.start_ms, "endTime": window.end_ms - 1}


def _check(raw: object, path: str) -> None:
    body = need_map(raw, path)
    code = body.get("retCode")
    if code == 0:
        return
    detail = f"{path} retCode={code} {body.get('retMsg')!r:.200}"
    if code in _RATE_LIMIT_CODES:
        raise SourceBlockedError(detail)
    if code in _TRANSIENT_CODES:
        raise RetryableResponseError(detail)
    raise BackfillError(f"bybit: {detail}")


def _bar(row: object) -> Bar | None:
    what = "bybit kline"
    columns = need_list(row, what, min_len=6)
    return make_bar(need_int(columns[0], what), HOUR_MS, columns[1:5], columns[5], None, what)


def _single_side(item: Mapping[str, Any]) -> tuple[int, float, bool]:
    """（时刻，单边持仓量 BTC，是否由双边折半）。历史里缺单边字段的时段才用双边 ÷ 2。"""
    ts_ms = need_int(item.get("timestamp"), _OI)
    single = item.get("singleOpenInterest")
    if single not in (None, ""):
        return ts_ms, need_float(single, _OI), False
    return ts_ms, need_float(item.get("openInterest"), _OI) / _OI_BOTH_SIDES, True


def _long_short(item: Mapping[str, Any]) -> tuple[int, float]:
    """（时刻，多头账户占比 ÷ 空头账户占比）；空头占比为 0 时比值无意义，给 0 由下游丢弃。"""
    longs = need_float(item.get("buyRatio"), _RATIO)
    shorts = need_float(item.get("sellRatio"), _RATIO)
    return need_int(item.get("timestamp"), _RATIO), longs / shorts if shorts > 0 else 0.0


def _points_page(what: str, window: Window, values: Sequence[tuple[int, float]]) -> Page:
    """只留窗口内、大于 0 的值：持仓量与多空比都不可能是 0，出现即按缺数据处理。"""
    kept = {ts: value for ts, value in values if window.holds(ts) and value > 0}
    zeros = sum(1 for _, value in values if value <= 0)
    if zeros:
        _log.warning("history_points_invalid", series=what, dropped=zeros,
                     from_ms=window.start_ms, to_ms=window.end_ms)  # fmt: skip
    return Page((), tuple(Point(ts, ts, kept[ts], None) for ts in sorted(kept)), window.next_ms)


def build(settings: Settings) -> HistorySource:
    """按配置组装。"""
    limiters = {_GROUP: bucket(REQUESTS_PER_S, settings.backfill_rate_share)}
    return BybitHistory(HistoryHttp("bybit", limiters=limiters, proxy=settings.http_proxy))
