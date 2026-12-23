"""CEX 采集：OI 历史、多空统计、主动买卖量、强平单、保证金档位、大额成交流（规格 2.2–2.4）。

运行时只用这里的工厂函数与 `chain.collectors.cex.backfill`，返回值按 `chain.ports` 的协议使用
（能力用 `isinstance` 判断）。每所一个独立的客户端：限流、重试、封禁与健康互不影响。

| 文件 | 职责 |
|---|---|
| `binance` / `bybit` / `okx`（+ `okx_api`、`okx_parse`） | 三所 REST，接口依据见各自的模块说明 |
| `rest_base` / `grid` / `parsing` | 按页切窗的历史序列、时间网格、取值校验 |
| `big_codecs` / `big_agg` / `big_stream` | 成交流协议、母单合并与分档、`BigTradeStream` 实现 |
| `ws_session` / `ws_transport` | 建连、心跳、空闲超时、退避重连 |
| `factory` / `smoke` / `backfill` | 组装、冒烟、可续传的历史回补（规格 3.3） |
"""

from __future__ import annotations

import asyncio
from typing import Final

from chain.collectors.cex.factory import Wiring, build_big_stream, build_rest
from chain.collectors.cex.smoke import rest_checks, run_checks, ws_check
from chain.collectors.cex.ws_transport import WsConfig, websockets_connect
from chain.config import Settings
from chain.domain import CexVenue, SmokeResult
from chain.ports import BigTradeStream, CexCollector
from chain.rules import CexRules
from chain.rules.panorama import BigRules, load_panorama_rules
from common.clock import Clock

__all__ = ["build_big_trade_streams", "build_cex_collectors", "smoke"]

_SMOKE_WS_TIMEOUT_S: Final = 20.0


def build_cex_collectors(
    settings: Settings, rules: CexRules, clock: Clock
) -> tuple[CexCollector, ...]:
    """`settings.cex_venues` 里每所一个 REST 采集器，顺序相同。

    OI 按 `rules.oi_side_factor` 换算成单边后返回。
    """
    wiring = Wiring(settings, clock)
    return tuple(build_rest(venue, wiring, rules) for venue in settings.cex_venues)


def build_big_trade_streams(
    settings: Settings, rules: BigRules, clock: Clock
) -> tuple[BigTradeStream, ...]:
    """`settings.cex_venues` 里每所一个大额成交流；档位与落库桶宽取自 `rules`。"""
    wiring = Wiring(settings, clock)
    return tuple(build_big_stream(venue, wiring, rules) for venue in settings.cex_venues)


async def smoke(settings: Settings, rules: CexRules, clock: Clock) -> tuple[SmokeResult, ...]:
    """对每个启用场所的每个接口各发一次最小请求并校验解析；单项失败不影响其他项，不抛异常。"""
    wiring = Wiring(settings, clock)
    per_venue = await asyncio.gather(
        *(_smoke_venue(venue, wiring, rules) for venue in settings.cex_venues)
    )
    return tuple(result for results in per_venue for result in results)


async def _smoke_venue(venue: CexVenue, wiring: Wiring, rules: CexRules) -> tuple[SmokeResult, ...]:
    collector = build_rest(venue, wiring, rules)
    stream = build_big_stream(venue, wiring, load_panorama_rules().big)
    config = WsConfig.from_settings(wiring.settings, app_heartbeat=False)
    try:
        checks = (
            *rest_checks(collector, wiring.settings.symbol, wiring.clock.now_ms()),
            ws_check(
                stream,
                wiring.settings.symbol,
                connect=wiring.connect or websockets_connect(config),
                config=config,
                clock=wiring.clock,
                timeout_s=_SMOKE_WS_TIMEOUT_S,
            ),
        )
        return await run_checks(checks, wiring.clock)
    finally:
        await collector.aclose()
        await stream.aclose()
