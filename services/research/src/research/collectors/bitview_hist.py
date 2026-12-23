"""链上日度历史（Bitview 公共接口）：净实现盈亏与币天销毁。

官方说明（bitview.space 的 api.json 与 terms 页，2026-12-23 核对）：`/api/series/bulk` 免密钥，
`index=day1`，`start` / `end` 接受日期；声明不限流（只是对方的说法，仍按每秒 2 次
跑），单次最多读 320,000 字节（约 4 万个日度值，一次取全量绰绰有余）。
数据许可 CC BY 4.0，可商用，**展示时须署名**「Bitview (bitview.space)，CC BY 4.0」。

`end` 不含（文档没写，实测）。响应的 `start` 是 `day1` 序号：自 2009-01-01 起的天数（实测 2020-01-01
对应 4017），用它核对返回的确实是要的那一段。当天是部分值，由可得时刻规则挡掉。
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any, Final

from netkit import Params, TokenBucket
from quant.series import DAY_MS, HOUR_MS
from research.collectors._daily import daily_page
from research.collectors._http import UNDOCUMENTED_RPS, HistoryHttp
from research.collectors._parse import need_float, need_int, need_list, need_map
from research.collectors.base import HistorySource, Page, PointSeries, SeriesKey
from research.config import Settings
from research.errors import BackfillError

__all__ = ["BitviewHistory", "build"]

BASE_URL: Final = "https://bitview.space"
PUBLISH_DELAY_MS: Final = 3 * HOUR_MS
"""日末之后多久才算可得（规格 2.1，自定基线）。"""
_PATH: Final = "/api/series/bulk"
_GROUP: Final = "public"
_EPOCH_MS: Final = 1_230_768_000_000
"""`day1` 序号 0 对应的日子：2009-01-01 UTC。"""
_SERIES: Final[Mapping[str, tuple[str, str]]] = {
    "onchain.nrpl_usd": ("net_realized_pnl", "Dollars"),
    "onchain.cdd": ("coindays_destroyed", "CoinDays"),
}
"""序列名 → （接口的序列名，应有的单位类型）；类型对不上说明对方改了口径。"""


class BitviewHistory:
    """`HistorySource` 的链上日度实现；只有 BTC。"""

    name: Final = "bitview"

    def __init__(self, http: HistoryHttp, *, base_url: str = BASE_URL) -> None:
        self._http = http
        self._url = f"{base_url}{_PATH}"

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """非 BTC 标的没有数据。"""
        return tuple(PointSeries(metric) for metric in _SERIES) if symbol == "BTC" else ()

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """见 `HistorySource.fetch`；一次取全量，永远只有一页。"""
        if not isinstance(series, PointSeries) or series.metric not in _SERIES:
            raise ValueError(f"链上来源没有这条序列: {series.key}")
        remote, unit = _SERIES[series.metric]
        first_day = max(0, (start_ms - _EPOCH_MS) // DAY_MS)
        last_day = (end_ms - _EPOCH_MS) // DAY_MS
        if first_day >= last_day:
            return Page((), (), None)
        params: Params = {
            "series": remote, "index": "day1", "start": _date(first_day), "end": _date(last_day),
        }  # fmt: skip
        body = await self._http.get(self._url, params, group=_GROUP)
        item = need_map(need_list(body, _PATH, min_len=1)[0], _PATH)
        values = _daily_values(item, series.metric, unit, first_day)
        return daily_page(values, start_ms=start_ms, end_ms=end_ms, delay_ms=PUBLISH_DELAY_MS)

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()


def _date(day: int) -> str:
    moment = dt.datetime.fromtimestamp((_EPOCH_MS + day * DAY_MS) / 1000, dt.UTC)
    return moment.date().isoformat()


def _daily_values(
    item: Mapping[str, Any], metric: str, unit: str, first_day: int
) -> dict[int, float]:
    """`{日起点: 值}`；空值跳过。序号或单位对不上直接报错，不猜。"""
    start, kind = need_int(item.get("start"), metric), item.get("type")
    if start != first_day or kind != unit:
        raise BackfillError(
            f"{metric}: 期望第 {first_day} 天起的 {unit}，实际是第 {start} 天起的 {kind!r}"
        )
    return {
        _EPOCH_MS + (start + offset) * DAY_MS: need_float(value, metric)
        for offset, value in enumerate(need_list(item.get("data"), metric))
        if value is not None
    }


def build(settings: Settings) -> HistorySource:
    """按配置组装。"""
    limiters = {_GROUP: TokenBucket(UNDOCUMENTED_RPS, 1)}
    return BitviewHistory(HistoryHttp("bitview", limiters=limiters, proxy=settings.http_proxy))
