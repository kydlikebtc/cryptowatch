"""OKX 长历史：USDT 永续 1h K 线、最近约 3 个月的已结算费率。

官方文档（www.okx.com/docs-v5/en，2026-12-23 核对）：
- `/api/v5/market/history-candles`：20 次 / 2 秒 / IP，limit ≤ 300；`after` / `before` 都不含端点；
  合约的 `volCcy` 是 base 币数量；`confirm=1` 才是已收盘。
- `/api/v5/public/funding-rate-history`：10 次 / 2 秒（IP + 合约），limit ≤ 400，只有最近三个月；
  取 `realizedRate`（实际结算值），不取 `fundingRate`（预测值）。
- 错误码 50011 是限流；50001 / 50013 / 50026 是服务暂不可用。

2019-12 的小时线与日线对不上（日线自 2020-01-01 才有，成交量换算系数前后差 100 倍，实测），因此只取
2020-01-01 起的数据。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from netkit import Params, RetryableResponseError
from quant.series import DAY_MS, HOUR_MS, Bar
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
from research.collectors._window import closed_window
from research.collectors.base import BarSeries, HistorySource, Page, PointSeries, SeriesKey
from research.config import Settings
from research.errors import BackfillError

__all__ = ["OkxHistory", "build"]

BASE_URL: Final = "https://www.okx.com"
CANDLE_REQUESTS_PER_S: Final = 20 / 2
FUNDING_REQUESTS_PER_S: Final = 10 / 2
CANDLE_ROWS: Final = 300
FUNDING_ROWS: Final = 400
FUNDING_RETENTION_MS: Final = 100 * DAY_MS
"""文档写「最多三个月」；实测能取到约 92 天。更早的区间直接跳过，不发空请求。"""
TRUSTED_FROM_MS: Final = 1_577_836_800_000
"""2020-01-01 00:00 UTC，见模块说明。"""
_RATE_LIMIT_CODES: Final = frozenset({"50011"})
_TRANSIENT_CODES: Final = frozenset({"50001", "50013", "50026"})
_BARS: Final = BarSeries("okx", "perp", "1h")
_FUNDING: Final = "funding_8h_pct:okx"
_CONFIRMED: Final = "1"


class OkxHistory:
    """`HistorySource` 的 OKX 实现。"""

    name: Final = "okx"

    def __init__(self, http: HistoryHttp, *, base_url: str = BASE_URL) -> None:
        self._http = http
        self._base_url = base_url

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """永续 1h K 线与费率。"""
        return (_BARS, PointSeries(_FUNDING))

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """见 `HistorySource.fetch`。"""
        inst = f"{symbol}-USDT-SWAP"
        if series == _BARS:
            return await self._bars(inst, max(start_ms, TRUSTED_FROM_MS), end_ms)
        if series == PointSeries(_FUNDING):
            return await self._funding(inst, start_ms, end_ms)
        raise ValueError(f"OKX 没有这条序列: {series.key}")

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()

    async def _data(self, path: str, params: Params, *, group: str) -> Sequence[Any]:
        body = await self._http.get(
            f"{self._base_url}{path}", params, group=group, check=lambda raw: _check(raw, path)
        )
        return need_list(need_map(body, path).get("data"), path)

    async def _bars(self, inst: str, start_ms: int, end_ms: int) -> Page:
        window = closed_window(start_ms, end_ms, HOUR_MS, CANDLE_ROWS)
        if window is None:
            return Page((), (), None)
        params: Params = {
            "instId": inst, "bar": "1H", "after": window.end_ms, "before": window.start_ms - 1,
            "limit": CANDLE_ROWS,
        }  # fmt: skip
        rows = await self._data("/api/v5/market/history-candles", params, group="candles")
        confirmed = [columns for columns in map(_columns, rows) if columns[8] == _CONFIRMED]
        return bars_page(_BARS.key, window, [_bar(columns) for columns in confirmed])

    async def _funding(self, inst: str, start_ms: int, end_ms: int) -> Page:
        oldest_ms = end_ms - FUNDING_RETENTION_MS
        if start_ms < oldest_ms:
            return Page((), (), oldest_ms)
        since = start_ms - LOOKBACK_MS
        until = min(since + FUNDING_ROWS * HOUR_MS, end_ms)
        params: Params = {
            "instId": inst,
            "after": until,
            "before": since - 1,
            "limit": FUNDING_ROWS,
        }
        rows = await self._data("/api/v5/public/funding-rate-history", params, group="funding")
        settled = []
        for row in rows:
            item = need_map(row, _FUNDING)
            ts_ms = need_int(item.get("fundingTime"), _FUNDING)
            settled.append((ts_ms, need_float(item.get("realizedRate"), _FUNDING)))
        return settled_page(
            _FUNDING, settled, start_ms=start_ms, end_ms=end_ms, known_until_ms=until
        )


def _check(raw: object, path: str) -> None:
    body = need_map(raw, path)
    code = body.get("code")
    if code == "0":
        return
    detail = f"{path} code={code} {body.get('msg')!r:.200}"
    if code in _RATE_LIMIT_CODES:
        raise SourceBlockedError(detail)
    if code in _TRANSIENT_CODES:
        raise RetryableResponseError(detail)
    raise BackfillError(f"okx: {detail}")


def _columns(row: object) -> Sequence[Any]:
    """`[ts, 开, 高, 低, 收, 张数, base 币数量, 计价币数量, confirm]`。"""
    return need_list(row, "okx candle", min_len=9)


def _bar(columns: Sequence[Any]) -> Bar | None:
    what = "okx candle"
    return make_bar(need_int(columns[0], what), HOUR_MS, columns[1:5], columns[6], None, what)


def build(settings: Settings) -> HistorySource:
    """按配置组装。"""
    share = settings.backfill_rate_share
    limiters = {
        "candles": bucket(CANDLE_REQUESTS_PER_S, share),
        "funding": bucket(FUNDING_REQUESTS_PER_S, share),
    }
    return OkxHistory(HistoryHttp("okx", limiters=limiters, proxy=settings.http_proxy))
