"""Hyperliquid 采集：info 接口客户端、WS 会话、排行榜文件、冒烟（规格 2.1）。

运行时只用这里的工厂函数，返回值按 `chain.ports` 的协议使用。
单独跑冒烟：`python -m chain.collectors.hl`（见 `__main__`）。

- `info` / `transport` / `parse_info`：`POST /info` 三个查询，每次出网先过权重预算；
- `stream` / `channel` / `ws_session` / `ws_transport` / `parse_ws` / `trade_feed`：三种订阅；
- `leaderboard` / `leaderboard_parse`：排行榜的条件请求与流式解析；
- `probe`：冒烟检查。
"""

from __future__ import annotations

from typing import Final

from chain.collectors.hl.info import DEFAULT_BASE_URL, HlInfoClient
from chain.collectors.hl.leaderboard import DEFAULT_LEADERBOARD_URL, HlLeaderboardClient
from chain.collectors.hl.probe import run_checks
from chain.collectors.hl.stream import DEFAULT_WS_URL, HlWsStream
from chain.collectors.hl.transport import InfoHealth, build_info_http
from chain.collectors.hl.ws_transport import WsConfig, websockets_connect
from chain.collectors.http_client import build_async_client
from chain.config import Settings
from chain.domain import SRC_HL_LEADERBOARD, SmokeResult
from chain.ports import HlBudget, HlInfoSource, HlLeaderboardSource, HlStream
from chain.rules import load_chain_rules
from chain.rules.hl_universe import WeightRules
from common.clock import Clock
from netkit import HealthTracker, RetryPolicy

__all__ = ["build_info_source", "build_leaderboard_source", "build_stream", "smoke"]

_INFO_IN_FLIGHT: Final = 10
"""同时处理的 info 请求数。单次约 0.2–0.5 秒，稳态 7 次 / 秒，10 个足够。"""
_LEADERBOARD_CYCLE_S: Final = 3600
"""排行榜约每小时请求一次；健康「过旧」按它的倍数算。"""
_SMOKE_TIMEOUT_S: Final = 45.0


def build_info_source(
    settings: Settings, budget: HlBudget, weights: WeightRules, clock: Clock
) -> HlInfoSource:
    """info 客户端；全部请求经 `budget`。`fetch_account` 只保留 `settings.symbol` 的仓位。"""
    health = InfoHealth(
        fail_threshold=settings.http_health_fail_threshold,
        stale_after_ms=settings.health_stale_ms(),
    )
    return HlInfoClient(
        build_info_http(settings, budget, clock, health, max_connections=_INFO_IN_FLIGHT),
        budget,
        weights,
        clock,
        health,
        symbol=settings.symbol,
        max_in_flight=_INFO_IN_FLIGHT,
        base_url=settings.hl_base_url or DEFAULT_BASE_URL,
    )


def build_stream(settings: Settings, clock: Clock) -> HlStream:
    """WS 会话；三种订阅怎么复用连接由实现决定，总数要远低于每 IP 10 条的文档上限。"""
    config = WsConfig.from_settings(settings)
    return HlWsStream(
        url=settings.hl_ws_url or DEFAULT_WS_URL,
        connect=websockets_connect(config),
        config=config,
        clock=clock,
        symbol=settings.symbol,
    )


def build_leaderboard_source(settings: Settings, clock: Clock) -> HlLeaderboardSource:
    """排行榜文件的条件请求与流式解析。"""
    return _leaderboard_client(settings, clock)


def _leaderboard_client(settings: Settings, clock: Clock) -> HlLeaderboardClient:
    return HlLeaderboardClient(
        build_async_client(
            proxy=settings.http_proxy,
            timeout_s=settings.http_timeout_s,
            max_connections=1,
            user_agent=settings.http_user_agent,
        ),
        policy=RetryPolicy.from_settings(settings),
        health=HealthTracker(
            SRC_HL_LEADERBOARD,
            fail_threshold=settings.http_health_fail_threshold,
            stale_after_ms=settings.health_stale_ms(_LEADERBOARD_CYCLE_S),
        ),
        clock=clock,
        url=settings.hl_leaderboard_url or DEFAULT_LEADERBOARD_URL,
    )


async def smoke(settings: Settings, budget: HlBudget, clock: Clock) -> tuple[SmokeResult, ...]:
    """对每个 HL 接口各发一次最小请求并校验解析；单项失败不影响其他项，不抛异常。"""
    weights = load_chain_rules(settings.rules_dir).universe.budget.weights
    info = build_info_source(settings, budget, weights, clock)
    stream = build_stream(settings, clock)
    leaderboard = _leaderboard_client(settings, clock)
    try:
        return await run_checks(
            info,
            stream,
            leaderboard,
            symbol=settings.symbol,
            clock=clock,
            timeout_s=_SMOKE_TIMEOUT_S,
        )
    finally:
        await stream.aclose()
        await info.aclose()
        await leaderboard.aclose()
