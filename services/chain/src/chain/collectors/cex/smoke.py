"""冒烟：对每个启用场所的每个接口各发一次最小请求并校验解析（真实联网，不进单测）。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import aclosing
from typing import Final

from chain.collectors.cex.big_codecs import Prints, Rejected
from chain.collectors.cex.big_stream import CexBigTradeStream
from chain.collectors.cex.grid import HOUR_MS
from chain.collectors.cex.ws_session import WsClosed, WsMessage, WsSession
from chain.collectors.cex.ws_transport import WsConfig, WsConnect
from chain.domain import CexVenue, SmokeResult
from chain.ports import (
    CexCollector,
    LiqOrderSource,
    MmrTierSource,
    OiHistorySource,
    RatioSource,
    TakerVolumeSource,
)
from common.clock import Clock
from common.logging import get_logger
from netkit import CollectorError, ResponseFormatError

__all__ = ["Check", "rest_checks", "run_checks", "ws_check"]

_log = get_logger(__name__)
_WINDOW_MS: Final = HOUR_MS
_RATIO_NAMES: Final = ("top_position", "top_account", "all_account")

Check = tuple[str, Callable[[], Awaitable[str]]]
"""(短名, 执行后返回一句话概括)；失败抛异常。"""


def rest_checks(collector: CexCollector, symbol: str, now_ms: int) -> tuple[Check, ...]:
    """一所支持的全部 REST 能力，各取最近一小时。"""
    venue, start_ms, end_ms = collector.venue, now_ms - _WINDOW_MS, now_ms
    checks: list[Check] = []
    if isinstance(collector, OiHistorySource):
        source = collector

        async def oi() -> str:
            points = await source.fetch_oi_history(symbol, start_ms, end_ms, "5m")
            last = _last(points, "OI 历史")
            return f"{len(points)} 点，最新单边 {last.oi_base:,.0f} {symbol}"

        checks.append((f"{venue}.oi_history", oi))
    if isinstance(collector, RatioSource):
        checks.extend(_ratio_checks(collector, venue, symbol, start_ms, end_ms))
    if isinstance(collector, TakerVolumeSource):
        taker_source = collector

        async def taker() -> str:
            points = await taker_source.fetch_taker(symbol, start_ms, end_ms, "5m")
            last = _last(points, "主动买卖量")
            return f"{len(points)} 点，最新买 {last.buy_base:,.1f} / 卖 {last.sell_base:,.1f}"

        checks.append((f"{venue}.taker_volume", taker))
    if isinstance(collector, LiqOrderSource):
        liq_source = collector

        async def liq() -> str:
            orders = await liq_source.fetch_liq_orders(symbol, start_ms)
            return f"近一小时 {len(orders)} 笔（没有也算正常）"

        checks.append((f"{venue}.liq_orders", liq))
    if isinstance(collector, MmrTierSource):
        tier_source = collector

        async def tiers() -> str:
            rows = await tier_source.fetch_mmr_tiers(symbol)
            first = _last(rows[:1], "保证金档位")
            return f"{len(rows)} 档，第 1 档 mmr {first.mmr:.2%}"

        checks.append((f"{venue}.position_tiers", tiers))
    return tuple(checks)


def _ratio_checks(
    source: RatioSource, venue: CexVenue, symbol: str, start_ms: int, end_ms: int
) -> tuple[Check, ...]:
    def one(kind: str) -> Check:
        async def ratio() -> str:
            points = await source.fetch_ratios(symbol, kind, start_ms, end_ms, "5m")
            return f"{len(points)} 点，最新多头占比 {_last(points, kind).long_share:.2%}"

        return f"{venue}.ratio_{kind}", ratio

    return tuple(one(kind) for kind in _RATIO_NAMES if kind in source.ratio_kinds)


def ws_check(
    stream: CexBigTradeStream,
    symbol: str,
    *,
    connect: WsConnect,
    config: WsConfig,
    clock: Clock,
    timeout_s: float,
) -> Check:
    """连上成交流并等到第一笔能解析的成交（不等一分钟，也不要求是大单）。"""

    async def first_print() -> str:
        codec = stream.codec
        session = WsSession(
            url=codec.url(symbol),
            connect=connect,
            config=config,
            clock=clock,
            source=f"{stream.venue}.big.smoke",
            subscribe=codec.subscribe_messages(symbol),
            heartbeat=codec.heartbeat,
            prepare=lambda: codec.prepare(symbol),
        )
        async with asyncio.timeout(timeout_s), aclosing(session.events()) as events:
            async for event in events:
                if isinstance(event, WsClosed):
                    raise CollectorError(event.reason)
                if not isinstance(event, WsMessage):
                    continue
                decoded = codec.decode(event.text, symbol)
                if isinstance(decoded, Rejected):
                    raise CollectorError(decoded.reason)
                if isinstance(decoded, Prints) and decoded.items:
                    first = decoded.items[0]
                    return f"首笔成交 {first.base:g} {symbol} @ {first.price:,.1f}"
        raise CollectorError("连接已关闭")  # pragma: no cover - events() 不会自行结束

    return f"{stream.venue}.big_trades_ws", first_print


async def run_checks(checks: Sequence[Check], clock: Clock) -> tuple[SmokeResult, ...]:
    """依次执行；单项失败不影响其他项，不抛异常。"""
    return tuple([await _run(name, action, clock) for name, action in checks])


async def _run(name: str, action: Callable[[], Awaitable[str]], clock: Clock) -> SmokeResult:
    started_ms = clock.now_ms()
    try:
        detail = await action()
    except Exception as exc:  # 冒烟的意义就是把任何问题变成一行结果
        reason = str(exc) or type(exc).__name__
        _log.warning("cex_smoke_failed", check=name, error=type(exc).__name__, detail=reason[:200])
        return SmokeResult(name, ok=False, detail=reason, latency_ms=clock.now_ms() - started_ms)
    latency_ms = clock.now_ms() - started_ms
    _log.info("cex_smoke_ok", check=name, detail=detail, latency_ms=latency_ms)
    return SmokeResult(name, ok=True, detail=detail, latency_ms=latency_ms)


def _last[T](rows: Sequence[T], what: str) -> T:
    if not rows:
        raise ResponseFormatError(f"{what}: 返回为空")
    return rows[-1]
