"""冒烟脚本（不进 CI）：真实各拉一次 Hyperliquid / Deribit / DefiLlama，输出结构化摘要。

    RELAY_INGEST_SECRET=<任意非占位值> uv run python -m market.collectors.alt.smoke

只访问公开只读接口，共 5 个请求；需要代理时设置 `MARKET_HTTP_PROXY`。
配置沿用 `market.config.load_settings()`，所以和服务一样要求 `RELAY_INGEST_SECRET` 存在
（脚本不使用它）。
"""

from __future__ import annotations

import asyncio
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Final

from common.clock import Clock
from common.logging import configure, get_logger
from market.collectors.alt import (
    build_defillama_collector,
    build_deribit_collector,
    build_hyperliquid_collector,
)
from market.config import ConfigError, Settings, load_settings
from market.domain import OptionChain, StablecoinCap
from market.ports import Collector, HlCollector, MacroCollector, OptionsCollector

__all__ = ["main", "run_smoke", "smoke_defillama", "smoke_deribit", "smoke_hyperliquid"]

_log = get_logger(__name__)
_USD_BN: Final = 1e9
_PCT: Final = 100.0
_WEEK_POINTS: Final = 8  # 相隔 7 天的两个日度点
_EXIT_CONFIG: Final = 2

Probe = Callable[[], Awaitable[dict[str, Any]]]


def _day(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, UTC).strftime("%Y-%m-%d")


async def smoke_hyperliquid(collector: HlCollector, symbol: str) -> dict[str, Any]:
    ctx = await collector.fetch_asset_ctx(symbol)
    funding, oi = ctx.to_funding(), ctx.to_oi()
    return {
        "symbol": ctx.symbol,
        "mark_price": ctx.mark_price,
        "oracle_price": ctx.oracle_price,
        "mid_price": ctx.mid_price,
        "oi_base": round(ctx.oi_base, 2),
        "oi_usd_bn": round(oi.oi_usd / _USD_BN, 3),
        "funding_1h_pct": ctx.funding_rate_pct,
        "funding_8h_pct": funding.rate_8h_pct,
    }


def _chain_summary(chain: OptionChain) -> dict[str, Any]:
    per_expiry = Counter(_day(quote.expiry_ms) for quote in chain.quotes)
    ivs = [quote.mark_iv for quote in chain.quotes if quote.mark_iv is not None]
    return {
        "index_price": chain.index_price,
        "quotes": len(chain.quotes),
        "expiries": len(per_expiry),
        "nearest_expiry": min(per_expiry),
        "farthest_expiry": max(per_expiry),
        "oi_base": round(sum(quote.oi_base for quote in chain.quotes), 1),
        "contract_sizes": sorted({quote.contract_size for quote in chain.quotes}),
        "mark_iv_range": [min(ivs), max(ivs)] if ivs else None,
        "without_iv": len(chain.quotes) - len(ivs),
        "without_underlying": sum(1 for q in chain.quotes if q.underlying_price is None),
    }


async def smoke_deribit(collector: OptionsCollector, symbol: str) -> dict[str, Any]:
    chain = await collector.fetch_chain(symbol)
    dvol = await collector.fetch_dvol(symbol)
    return {
        **_chain_summary(chain),
        "dvol": dvol.value,
        "dvol_age_s": (chain.ts_ms - dvol.ts_ms) // 1000,
    }


def _change_7d_pct(caps: Sequence[StablecoinCap]) -> float | None:
    if len(caps) < _WEEK_POINTS:
        return None
    return round((caps[-1].total_usd / caps[-_WEEK_POINTS].total_usd - 1) * _PCT, 3)


async def smoke_defillama(collector: MacroCollector, days: int) -> dict[str, Any]:
    caps = await collector.fetch_stablecoin_caps(days)
    return {
        "points": len(caps),
        "first_day": _day(caps[0].ts_ms),
        "last_day": _day(caps[-1].ts_ms),
        "total_usd_bn": round(caps[-1].total_usd / _USD_BN, 2),
        "change_7d_pct": _change_7d_pct(caps),
    }


async def run_smoke(collector: Collector, probe: Probe) -> dict[str, Any]:
    """跑一个数据源的探测，返回摘要；任何异常都收进摘要而不抛出。"""
    summary: dict[str, Any] = {"venue": collector.venue, "ok": False}
    try:
        summary = {**summary, **await probe(), "ok": True}
    except Exception as exc:  # 冒烟脚本：把失败原因写进摘要，继续跑下一个数据源。
        _log.exception("smoke_failed", venue=collector.venue)
        summary = {**summary, "error": f"{type(exc).__name__}: {exc}"}
    return {**summary, "health": asdict(collector.health())}


async def run_all(settings: Settings, *, clock: Clock | None = None) -> list[dict[str, Any]]:
    """并发探测三个数据源并关闭连接；`clock` 缺省为系统时钟（测试注入固定时钟）。"""
    hl = build_hyperliquid_collector(settings, clock=clock)
    deribit = build_deribit_collector(settings, clock=clock)
    llama = build_defillama_collector(settings, clock=clock)
    targets: tuple[tuple[Collector, Probe], ...] = (
        (hl, lambda: smoke_hyperliquid(hl, settings.symbol)),
        (deribit, lambda: smoke_deribit(deribit, settings.symbol)),
        (llama, lambda: smoke_defillama(llama, settings.stablecoin_days)),
    )
    try:
        return list(await asyncio.gather(*(run_smoke(c, probe) for c, probe in targets)))
    finally:
        await asyncio.gather(*(collector.aclose() for collector, _ in targets))


def main(*, clock: Clock | None = None) -> int:
    configure("market-alt-smoke", stream=sys.stdout)
    try:
        settings = load_settings()
    except ConfigError:
        return _EXIT_CONFIG
    summaries = asyncio.run(run_all(settings, clock=clock))
    for summary in summaries:
        _log.info("smoke_summary", **summary)
    return 0 if all(summary["ok"] for summary in summaries) else 1


if __name__ == "__main__":
    sys.exit(main())
