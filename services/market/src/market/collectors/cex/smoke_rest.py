"""冒烟脚本（不进 CI）：真实各跑一遍四所 REST 采集器支持的能力，输出结构化摘要。

    uv run python -m market.collectors.cex.smoke_rest

只访问币安 / Bybit / OKX / Coinbase 的公开只读行情，每所十来个请求；需要代理时设置
`MARKET_HTTP_PROXY`。其余配置取 `market.config.Settings` 的默认值（脚本不需要中继密钥）。
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict
from typing import Any, Final

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from market.collectors.cex.common_rest import MINUTE_MS
from market.collectors.cex.factory_rest import build_cex_rest_collectors
from market.config import Settings
from market.domain import Bar1m, BookSnap
from market.ports import (
    BookSource,
    Collector,
    FundingSource,
    Klines1mSource,
    KlinesHtfSource,
    OiSource,
    PriceSource,
)

__all__ = ["main", "run_smoke"]

_log = get_logger(__name__)
_RECENT_MINUTES: Final = 5
_PROBE_MINUTES: Final = 5
_DAY_MS: Final = 86_400_000
_HTF_BARS: Final = 3
_USD_M: Final = 1e6
_TOP_WALLS: Final = 3

Probe = Callable[[], Awaitable[Any]]


def _bars_summary(bars: Sequence[Bar1m]) -> dict[str, Any]:
    return {
        "bars": len(bars),
        "first_open_ms": bars[0].open_ms if bars else None,
        "last_close": bars[-1].close if bars else None,
        "vol_base": round(sum(bar.vol_base for bar in bars), 4),
        "with_taker_buy": sum(1 for bar in bars if bar.buy_base is not None),
    }


def _book_summary(book: BookSnap) -> dict[str, Any]:
    def side(levels: Sequence[Any]) -> dict[str, Any]:
        top = sorted(levels, key=lambda level: level.qty_base, reverse=True)[:_TOP_WALLS]
        return {
            "levels": len(levels),
            "qty_base": round(sum(level.qty_base for level in levels), 3),
            "largest": [(level.price, round(level.qty_base, 3)) for level in top],
        }

    return {
        "depth_pct": book.depth_pct,
        "covered_pct": round(book.covered_pct, 4),
        "best_bid": book.bids[0].price if book.bids else None,
        "best_ask": book.asks[0].price if book.asks else None,
        "bids": side(book.bids),
        "asks": side(book.asks),
    }


def _kline_probes(
    source: Klines1mSource, symbol: str, now_ms: int, backfill_days: int
) -> dict[str, Probe]:
    last_closed = (now_ms // MINUTE_MS) * MINUTE_MS
    old_start = last_closed - backfill_days * _DAY_MS
    probes: dict[str, Probe] = {}
    for market in sorted(source.kline_markets):

        async def recent(market: Any = market) -> dict[str, Any]:
            start = last_closed - _RECENT_MINUTES * MINUTE_MS
            return _bars_summary(await source.fetch_klines_1m(market, symbol, start, last_closed))

        async def history(market: Any = market) -> dict[str, Any]:
            end = old_start + _PROBE_MINUTES * MINUTE_MS
            return _bars_summary(await source.fetch_klines_1m(market, symbol, old_start, end))

        probes[f"klines_1m_{market}"] = recent
        probes[f"klines_1m_{market}_{backfill_days}d_ago"] = history
    return probes


def _snapshot_probes(collector: Collector, symbol: str, depth_pct: float) -> dict[str, Probe]:
    probes: dict[str, Probe] = {}
    if isinstance(collector, KlinesHtfSource):
        htf = collector

        async def daily() -> list[tuple[int, float]]:
            bars = await htf.fetch_klines_htf("perp", symbol, "1d", _HTF_BARS)
            return [(bar.open_ms, bar.close) for bar in bars]

        probes["klines_1d_perp"] = daily
    if isinstance(collector, OiSource):
        oi_source = collector

        async def oi() -> dict[str, Any]:
            snap = await oi_source.fetch_oi(symbol)
            return {"oi_base": round(snap.oi_base, 3), "oi_usd_m": round(snap.oi_usd / _USD_M, 2)}

        probes["oi"] = oi
    if isinstance(collector, FundingSource):
        funding_source = collector

        async def funding() -> dict[str, Any]:
            snap = await funding_source.fetch_funding(symbol)
            return {**asdict(snap), "rate_8h_pct": snap.rate_8h_pct}

        probes["funding"] = funding
    if isinstance(collector, PriceSource):
        price_source = collector

        async def prices() -> dict[str, Any]:
            return asdict(await price_source.fetch_prices(symbol))

        probes["prices"] = prices
    if isinstance(collector, BookSource):
        book_source = collector

        async def book() -> dict[str, Any]:
            return _book_summary(await book_source.fetch_book("spot", symbol, depth_pct))

        probes["book_spot"] = book
    return probes


async def run_smoke(
    collector: Collector,
    *,
    symbol: str,
    clock: Clock,
    depth_pct: float,
    backfill_days: int,
) -> dict[str, Any]:
    """对一个采集器把它实现的能力各跑一次；单项失败写进摘要的 `errors`，不抛出。"""
    probes: dict[str, Probe] = {}
    if isinstance(collector, Klines1mSource):
        probes.update(_kline_probes(collector, symbol, clock.now_ms(), backfill_days))
    probes.update(_snapshot_probes(collector, symbol, depth_pct))
    results: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name, probe in probes.items():
        try:
            results[name] = await probe()
        except Exception as exc:  # 冒烟脚本：失败原因写进摘要，继续跑下一项。
            _log.exception("smoke_probe_failed", venue=collector.venue, probe=name)
            errors[name] = f"{type(exc).__name__}: {exc}"
    return {
        "venue": collector.venue,
        "ok": not errors,
        "results": results,
        "errors": errors,
        "health": asdict(collector.health()),
    }


def _smoke_settings(env: Mapping[str, str]) -> Settings:
    """全部取默认值，只认代理变量；不校验（也不需要）中继密钥。"""
    return Settings.model_construct(http_proxy=env.get("MARKET_HTTP_PROXY") or None)


async def _main_async() -> int:
    settings = _smoke_settings(os.environ)
    clock = SystemClock()
    collectors = build_cex_rest_collectors(settings, clock=clock)
    try:
        summaries = await asyncio.gather(
            *(
                run_smoke(
                    collector,
                    symbol=settings.symbol,
                    clock=clock,
                    depth_pct=settings.book_depth_pct,
                    backfill_days=settings.backfill_days,
                )
                for collector in collectors
            )
        )
    finally:
        await asyncio.gather(*(collector.aclose() for collector in collectors))
    for summary in summaries:
        _log.info("smoke_summary", **summary)
    return 0 if all(summary["ok"] for summary in summaries) else 1


def main() -> int:
    configure("market-cex-rest-smoke", stream=sys.stdout)
    return asyncio.run(_main_async())


if __name__ == "__main__":
    sys.exit(main())
