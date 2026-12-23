"""只读市场库与 OI 历史的共用读法：现价、某个边界的数据是否已经到齐。"""

from __future__ import annotations

from chain.domain import CexVenue, MktBar1m, OiPoint
from chain.errors import MarketDbError
from chain.ports import CexStore, MarketReader
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, floor_to
from common.logging import get_logger

__all__ = [
    "PRICE_VENUE",
    "last_price",
    "market_ready",
    "oi_window",
    "read_bars",
    "settled_end",
]

_log = get_logger(__name__)
PRICE_VENUE: CexVenue = "binance"
"""CEX 各块的现价：币安 U 本位永续最近一根已收盘 1 分钟条（规格 9.2 / 9.3）。"""


def last_price(market: MarketReader, symbol: str, now_ms: int, max_age_min: int) -> float | None:
    """最近一根已收盘 1 分钟条的收盘价；`max_age_min` 分钟内没有、或库读不了都是 None。"""
    end_ms = floor_to(now_ms, MINUTE_MS)
    try:
        bars = market.bars_1m(PRICE_VENUE, "perp", symbol, end_ms - max_age_min * MINUTE_MS, end_ms)
    except MarketDbError as exc:
        _log.warning("market_price_failed", detail=str(exc)[:200])
        return None
    return bars[-1].close if bars else None


def market_ready(market: MarketReader, symbol: str) -> bool:
    """只读市场库现在能不能用（有没有数据可读，不管新不新）。"""
    try:
        return market.latest_bar_ms(PRICE_VENUE, "perp", symbol) is not None
    except MarketDbError:
        return False


def read_bars(
    market: MarketReader, venue: str, kind: str, symbol: str, start_ms: int, end_ms: int
) -> tuple[MktBar1m, ...]:
    """`[start_ms, end_ms)` 的 1 分钟条，升序；真的没有才返回空。

    只读市场库暂时打不开时，读取器按约定返回空：当成「这段没有条」的话，状态机会越过它、缓存会把
    空窗口记下来。所以空结果要再确认一次库是读得到的。

    Raises:
        chain.errors.MarketDbError: 查询失败，或库现在读不到。
    """
    rows = market.bars_1m(venue, kind, symbol, start_ms, end_ms)
    if rows or market.latest_bar_ms(venue, kind, symbol) is not None:
        return rows
    if not market_ready(market, symbol):
        raise MarketDbError(f"行情库现在读不到（{venue}.{kind}），这一段先不处理")
    return rows


def oi_window(
    store: CexStore, venue: CexVenue, symbol: str, start_ms: int, end_ms: int
) -> tuple[OiPoint, ...]:
    """`[start_ms, end_ms)` 的 OI 点，5 分钟与 1 小时混在一起按时刻升序（同刻 5 分钟在后）。"""
    hourly = store.oi_points(venue, symbol, "1h", start_ms, end_ms)
    fine = store.oi_points(venue, symbol, "5m", start_ms, end_ms)
    return tuple(sorted((*hourly, *fine), key=lambda p: (p.ts_ms, p.res)))


def settled_end(
    market: MarketReader,
    store: CexStore,
    venue: CexVenue,
    symbol: str,
    now_ms: int,
    *,
    step_ms: int,
    grace_ms: int,
) -> int:
    """该所数据已经到齐的最近一个 `step_ms` 边界；行情库里没有它的条时为 0。

    状态机只往前走，所以宁可晚几分钟也不能拿缺一半的数据推进：最新的 1 分钟条必须已经到边界，
    边界上的 OI 点要么已经到了，要么已经等过 `grace_ms`。区间**中间**缺不缺条不在这里看：那由
    `chain.runtime.receipts` 逐段清点。

    Raises:
        chain.errors.MarketDbError: 读行情库失败。
    """
    last_bar = market.latest_bar_ms(venue, "perp", symbol)
    if last_bar is None:
        return 0
    edge = floor_to(min(now_ms, last_bar + MINUTE_MS), step_ms)
    if now_ms >= edge + grace_ms:
        return edge
    points = store.oi_points(venue, symbol, "5m", edge, min(edge + HOUR_MS, now_ms + 1))
    return edge if points else edge - step_ms
