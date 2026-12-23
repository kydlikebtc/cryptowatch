"""其他数据源采集器：Hyperliquid、Deribit、DefiLlama。

用法（运行时）::

    from market.collectors.alt import (
        build_defillama_collector, build_deribit_collector, build_hyperliquid_collector,
    )

    hl = build_hyperliquid_collector(settings)          # ports.HlCollector
    deribit = build_deribit_collector(settings)         # ports.OptionsCollector
    llama = build_defillama_collector(settings)         # ports.MacroCollector

三个 `build_*` 按 `Settings` 组装好限流（`settings.limit_for(<venue>)`）、重试、代理与健康统计；
采集器在 `aclose()` 时关闭自己的连接。端点依据与未核实项见同目录 README.md。
"""

from __future__ import annotations

import asyncio

from common.clock import Clock, SystemClock
from market.collectors.alt import deribit as _deribit
from market.collectors.alt import hyperliquid as _hyperliquid
from market.collectors.alt.defillama import GROUP_PUBLIC as _LLAMA_PUBLIC
from market.collectors.alt.defillama import DefiLlamaCollector
from market.collectors.alt.deribit import DeribitCollector
from market.collectors.alt.hyperliquid import HyperliquidCollector
from market.collectors.alt.transport import Sleep, build_http
from market.config import Settings
from netkit import TokenBucket

__all__ = [
    "DefiLlamaCollector",
    "DeribitCollector",
    "HyperliquidCollector",
    "build_defillama_collector",
    "build_deribit_collector",
    "build_hyperliquid_collector",
]


def build_hyperliquid_collector(
    settings: Settings, *, clock: Clock | None = None, sleep: Sleep = asyncio.sleep
) -> HyperliquidCollector:
    """组装 Hyperliquid 采集器；速率不超过官方限流折算出的 `hyperliquid.MAX_RPS`。"""
    resolved = clock if clock is not None else SystemClock()
    limit = settings.limit_for("hyperliquid")
    rps = min(limit.rps, _hyperliquid.MAX_RPS)
    http = build_http(
        settings,
        resolved,
        source="hyperliquid.rest",
        limiters={_hyperliquid.GROUP_INFO: TokenBucket(rps, limit.burst, sleep=sleep)},
        max_concurrency=limit.max_concurrency,
        cycle_s=settings.interval_s,
        sleep=sleep,
        post_json=True,
    )
    return HyperliquidCollector(http, resolved)


def build_deribit_collector(
    settings: Settings, *, clock: Clock | None = None, sleep: Sleep = asyncio.sleep
) -> DeribitCollector:
    """组装 Deribit 采集器；`get_instruments` 单独一个限流分组（官方上限 1 次 / 秒）。"""
    resolved = clock if clock is not None else SystemClock()
    limit = settings.limit_for("deribit")
    instruments_rps = min(limit.rps, _deribit.INSTRUMENTS_MAX_RPS)
    http = build_http(
        settings,
        resolved,
        source="deribit.rest",
        limiters={
            _deribit.GROUP_PUBLIC: TokenBucket(limit.rps, limit.burst, sleep=sleep),
            _deribit.GROUP_INSTRUMENTS: TokenBucket(
                instruments_rps, _deribit.INSTRUMENTS_MAX_RPS, sleep=sleep
            ),
        },
        max_concurrency=limit.max_concurrency,
        cycle_s=settings.options_interval_s,
        sleep=sleep,
    )
    return DeribitCollector(http, resolved)


def build_defillama_collector(
    settings: Settings, *, clock: Clock | None = None, sleep: Sleep = asyncio.sleep
) -> DefiLlamaCollector:
    """组装 DefiLlama 采集器。"""
    resolved = clock if clock is not None else SystemClock()
    limit = settings.limit_for("defillama")
    http = build_http(
        settings,
        resolved,
        source="defillama.rest",
        limiters={_LLAMA_PUBLIC: TokenBucket(limit.rps, limit.burst, sleep=sleep)},
        max_concurrency=limit.max_concurrency,
        cycle_s=settings.macro_interval_s,
        sleep=sleep,
    )
    return DefiLlamaCollector(http, resolved)
