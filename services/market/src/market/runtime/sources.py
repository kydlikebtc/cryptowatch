"""本服务用到的全部采集器，按能力归类；以及统一的关闭。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from common.logging import get_logger
from market.ports import (
    BookSource,
    Collector,
    FundingSource,
    HlCollector,
    Klines1mSource,
    KlinesHtfSource,
    LiqStream,
    MacroCollector,
    OiSource,
    OptionsCollector,
    PriceSource,
    PriceStream,
    TradeStream,
)

__all__ = ["Sources", "classify", "close_sources"]

_log = get_logger(__name__)
_REST_CAPABILITIES = (
    Klines1mSource,
    KlinesHtfSource,
    OiSource,
    FundingSource,
    PriceSource,
    BookSource,
)


@dataclass(frozen=True, slots=True)
class Sources:
    """采集器集合。任何一类都可以为空 / None：缺的数据源对应字段输出 null，并进健康。

    Attributes:
        rest: 按场所的 REST 采集器（各自实现若干 `*Source` 能力）。
        trade_streams: 成交流（Bybit / OKX 永续、Coinbase 现货）。
        price_stream: 实时价流（币安 U 本位）。
        options / hl / macro: Deribit、Hyperliquid、DefiLlama。
        liq_streams: 强平流（P2；币安、Bybit 的 U 本位永续）。
    """

    rest: tuple[Collector, ...] = ()
    trade_streams: tuple[TradeStream, ...] = ()
    price_stream: PriceStream | None = None
    options: OptionsCollector | None = None
    hl: HlCollector | None = None
    macro: MacroCollector | None = None
    liq_streams: tuple[LiqStream, ...] = ()

    def closables(self) -> tuple[object, ...]:
        """全部需要 `aclose()` 的对象（同一对象只出现一次）。"""
        everything: tuple[object | None, ...] = (
            *self.rest,
            self.hl,
            self.options,
            self.macro,
            *self.trade_streams,
            self.price_stream,
            *self.liq_streams,
        )
        unique: dict[int, object] = {id(item): item for item in everything if item is not None}
        return tuple(unique.values())


def classify(objects: Iterable[object]) -> Sources:
    """把工厂产出的对象按它们实现的 Protocol 归类（一个对象可以同时属于几类）。"""
    rest: list[Collector] = []
    trades: list[TradeStream] = []
    price: PriceStream | None = None
    options: OptionsCollector | None = None
    hl: HlCollector | None = None
    macro: MacroCollector | None = None
    liq: list[LiqStream] = []
    for item in objects:
        if isinstance(item, OptionsCollector):
            options = item
        elif isinstance(item, HlCollector):
            hl = item
        elif isinstance(item, MacroCollector):
            macro = item
        elif isinstance(item, Collector) and isinstance(item, _REST_CAPABILITIES):
            rest.append(item)
        # 成交流比强平流多一个 `market` 属性：先判成交流，剩下有 `buckets` 的才是强平流
        if isinstance(item, TradeStream):
            trades.append(item)
        elif isinstance(item, LiqStream):
            liq.append(item)
        elif isinstance(item, PriceStream):
            price = item
    return Sources(tuple(rest), tuple(trades), price, options, hl, macro, tuple(liq))


async def close_sources(sources: Sources) -> None:
    """关闭全部采集器与流；单个失败只记日志，不影响其余。"""
    for item in sources.closables():
        try:
            await item.aclose()  # type: ignore[attr-defined]
        except Exception:
            _log.exception("source_close_failed", source=type(item).__name__)
