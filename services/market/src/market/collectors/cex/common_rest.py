"""四所 REST 采集器共用的解析小工具、K 线分页与订单簿截取。

这里的函数都与具体交易所无关；各所的字段映射在 `<venue>_parse_rest.py`。
约定：结构或数值不符合官方文档时一律抛 `ResponseFormatError`，不返回半截数据。
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from market.collectors.cex.oi_history_rest import OiQuery, OiWindowFetch, fetch_oi_pages
from market.collectors.cex.options_rest import CexRestOptions
from market.domain import Bar1m, BookLevel, BookSnap, MarketKind, OiSnap, SourceHealth, Venue
from netkit import CollectorError, HttpClient, ResponseFormatError

__all__ = [
    "MINUTE_MS",
    "PCT",
    "RawLevel",
    "RestBase",
    "as_list",
    "as_mapping",
    "build_bar_1m",
    "build_book",
    "closed_end_ms",
    "finalize_bars",
    "first_item",
    "minute_windows",
    "need_float",
    "need_int",
    "need_positive",
    "to_float",
    "to_int",
]

MINUTE_MS: Final = 60_000
PCT: Final = 100.0
"""小数 → 百分数的换算系数（0.0001 → 0.01%）。"""

RawLevel = tuple[float, float]
"""订单簿一档的原始值：(价格, 数量)。"""

_log = get_logger(__name__)


def to_float(value: object) -> float | None:
    """把交易所返回的数值（多为字符串）转成有限浮点数；空串、非数、NaN、无穷返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def to_int(value: object) -> int | None:
    """把毫秒时间戳等整数（可能是数字字符串）转成 int；其余返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def need_float(value: object, what: str) -> float:
    """必须是有限数值，否则抛 `ResponseFormatError`。"""
    number = to_float(value)
    if number is None:
        raise ResponseFormatError(f"{what}: 期望数值，实际是 {value!r}")
    return number


def need_positive(value: object, what: str) -> float:
    """必须是正的有限数值（价格、面值）。"""
    number = need_float(value, what)
    if number <= 0:
        raise ResponseFormatError(f"{what}: 期望正数，实际是 {value!r}")
    return number


def need_int(value: object, what: str) -> int:
    """必须是整数（毫秒时间戳），否则抛 `ResponseFormatError`。"""
    number = to_int(value)
    if number is None:
        raise ResponseFormatError(f"{what}: 期望整数，实际是 {value!r}")
    return number


def as_list(value: object, what: str) -> list[Any]:
    """断言 `value` 是 JSON 数组。"""
    if not isinstance(value, list):
        raise ResponseFormatError(f"{what}: 期望数组，实际是 {type(value).__name__}")
    return value


def as_mapping(value: object, what: str) -> Mapping[str, Any]:
    """断言 `value` 是 JSON 对象。"""
    if not isinstance(value, dict):
        raise ResponseFormatError(f"{what}: 期望对象，实际是 {type(value).__name__}")
    return value


def first_item(rows: object, what: str) -> Mapping[str, Any]:
    """取「只含一个对象的数组」里的那个对象（OKX / Bybit 的单合约查询都是这个形状）。"""
    items = as_list(rows, what)
    if not items:
        raise ResponseFormatError(f"{what}: 返回了空数组")
    return as_mapping(items[0], what)


def closed_end_ms(end_ms: int, now_ms: int, step_ms: int = MINUTE_MS, *, grace_ms: int = 0) -> int:
    """把窗口右端收紧到「最后一根已收盘的条的收盘时刻」。

    `open_ms + step_ms + grace_ms ≤ now_ms` 才算收盘。`grace_ms` 是给本机时钟误差与交易所
    结算延迟留的余量：收盘判定只能靠本机时钟，而已入库的分钟不会再重取，把还差几百毫秒才
    收盘的条写进去就是永久的错。
    """
    return min(end_ms, ((now_ms - grace_ms) // step_ms) * step_ms)


def minute_windows(start_ms: int, end_ms: int, page: int) -> Iterator[tuple[int, int]]:
    """把 `[start_ms, end_ms)` 切成每段至多 `page` 分钟的左闭右开小窗口（对齐到整分钟）。"""
    if page < 1:
        raise ValueError(f"page 必须 ≥ 1: {page}")
    cursor = -(-start_ms // MINUTE_MS) * MINUTE_MS
    span = page * MINUTE_MS
    while cursor < end_ms:
        upper = min(cursor + span, end_ms)
        yield cursor, upper
        cursor = upper


def build_bar_1m(
    venue: Venue,
    market: MarketKind,
    symbol: str,
    *,
    open_ms: object,
    ohlc: Sequence[object],
    vol_base: object,
    buy_base: object | None = None,
) -> Bar1m:
    """由原始字段组装一根 1m 条并做基本校验；`buy_base` 给了才填买卖量（卖 = 总量 − 买）。"""
    what = f"{venue} {market} 1m K 线"
    o, h, low, c = (need_positive(value, what) for value in ohlc)
    volume = need_float(vol_base, what)
    if volume < 0 or h < low:
        raise ResponseFormatError(f"{what}: 数值不合理 high={h} low={low} vol={volume}")
    buy = None if buy_base is None else min(max(need_float(buy_base, what), 0.0), volume)
    return Bar1m(
        venue=venue,
        market=market,
        symbol=symbol,
        open_ms=need_int(open_ms, what),
        open=o,
        high=h,
        low=low,
        close=c,
        vol_base=volume,
        buy_base=buy,
        sell_base=None if buy is None else volume - buy,
    )


def finalize_bars(bars: Iterable[Bar1m], start_ms: int, end_ms: int) -> list[Bar1m]:
    """只留 `open_ms ∈ [start_ms, end_ms)` 且落在整分钟上的条，去重后按时间升序。"""
    by_open = {
        bar.open_ms: bar
        for bar in bars
        if start_ms <= bar.open_ms < end_ms and bar.open_ms % MINUTE_MS == 0
    }
    return [by_open[key] for key in sorted(by_open)]


def _clean_side(levels: Iterable[RawLevel], *, descending: bool) -> list[RawLevel]:
    kept = [(price, qty) for price, qty in levels if price > 0 and qty > 0]
    return sorted(kept, key=lambda level: level[0], reverse=descending)


def _side_covered_pct(far_price: float, mid: float, depth_pct: float, *, exhausted: bool) -> float:
    """一侧实际覆盖到的范围：交易所给的最远一档没到边界、且不是订单簿本身到头，就是被档数截断了。"""
    distance_pct = abs(far_price - mid) / mid * PCT
    return depth_pct if exhausted or distance_pct >= depth_pct else distance_pct


def build_book(
    key: tuple[Venue, MarketKind, str],
    ts_ms: int,
    bids: Iterable[RawLevel],
    asks: Iterable[RawLevel],
    depth_pct: float,
    *,
    exhausted: tuple[bool, bool],
) -> BookSnap:
    """截取中间价 ±`depth_pct`% 以内的档位。

    Args:
        key: (场所, 市场, 标的)。
        bids / asks: 交易所返回的全部档位（顺序不限，数量 ≤ 0 的档被丢弃）。
        exhausted: (买侧, 卖侧) 交易所返回的是否已是该侧的全部挂单（没被档数上限截断）。
            被截断且最远一档仍在范围内时，`covered_pct` 如实填到那一档为止的距离。
    """
    venue, market, symbol = key
    if depth_pct <= 0:
        raise ValueError(f"depth_pct 必须为正: {depth_pct}")
    bid_side = _clean_side(bids, descending=True)
    ask_side = _clean_side(asks, descending=False)
    if not bid_side or not ask_side:
        raise ResponseFormatError(f"{venue} {market} 订单簿缺少买盘或卖盘")
    mid = (bid_side[0][0] + ask_side[0][0]) / 2.0
    lower, upper = mid * (1.0 - depth_pct / PCT), mid * (1.0 + depth_pct / PCT)
    covered = min(
        _side_covered_pct(bid_side[-1][0], mid, depth_pct, exhausted=exhausted[0]),
        _side_covered_pct(ask_side[-1][0], mid, depth_pct, exhausted=exhausted[1]),
    )
    return BookSnap(
        venue=venue,
        market=market,
        symbol=symbol,
        ts_ms=ts_ms,
        bids=tuple(BookLevel(price, qty) for price, qty in bid_side if price >= lower),
        asks=tuple(BookLevel(price, qty) for price, qty in ask_side if price <= upper),
        depth_pct=depth_pct,
        covered_pct=covered,
    )


WindowFetch = Callable[[int, int], Awaitable[Sequence[Bar1m]]]


class RestBase:
    """REST 采集器的公共部分：健康、关闭、市场检查、按窗口翻页的 1m K 线、可选子项。"""

    venue: Venue

    def __init__(self, http: HttpClient, clock: Clock, options: CexRestOptions) -> None:
        self._http = http
        self._clock = clock
        self._opt = options
        self._log = _log.bind(venue=self.venue)

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _require_market(self, market: MarketKind, supported: frozenset[MarketKind]) -> None:
        if market not in supported:
            raise ValueError(f"{self.venue} 不支持 {market!r} 市场（支持: {sorted(supported)}）")

    async def _paged_klines(
        self,
        market: MarketKind,
        symbol: str,
        window: tuple[int, int],
        page: int,
        fetch_window: WindowFetch,
    ) -> list[Bar1m]:
        """逐窗口顺序拉取 `[start_ms, end_ms)` 内已收盘的 1m 条（限流在 `HttpClient` 里）。"""
        start_ms, end_ms = window
        closed_end = closed_end_ms(
            end_ms, self._clock.now_ms(), grace_ms=self._opt.kline_close_grace_ms
        )
        collected: list[Bar1m] = []
        pages = 0
        for lower, upper in minute_windows(start_ms, closed_end, page):
            collected.extend(await fetch_window(lower, upper))
            pages += 1
        bars = finalize_bars(collected, start_ms, closed_end)
        self._log.info(
            "klines_1m_fetched",
            market=market,
            symbol=symbol,
            start_ms=start_ms,
            end_ms=end_ms,
            closed_end_ms=closed_end,
            pages=pages,
            bars=len(bars),
        )
        return bars

    async def _oi_history(
        self, symbol: str, query: OiQuery, fetch_window: OiWindowFetch
    ) -> list[OiSnap]:
        """逐页拉取一段未平仓量历史并记一条摘要日志。"""
        snaps, pages = await fetch_oi_pages(query, fetch_window)
        self._log.info(
            "oi_history_fetched",
            symbol=symbol,
            period=query.period,
            start_ms=query.start_ms,
            end_ms=query.end_ms,
            pages=pages,
            points=len(snaps),
        )
        return snaps

    async def _optional[T](self, part: str, pending: Awaitable[T]) -> T | None:
        """可缺的子项：失败记 warning 并返回 None，不影响同一快照里的其它字段。"""
        try:
            return await pending
        except CollectorError as exc:
            self._log.warning("optional_fetch_failed", part=part, reason=str(exc))
            return None

    def _require_any(self, what: str, *parts: object) -> None:
        """可缺子项全部失败时整体失败（否则会返回一份全空的快照）。"""
        if all(part is None for part in parts):
            raise CollectorError(f"{self.venue} {what}: 全部端点都失败了")
