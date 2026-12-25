"""进程装配：按配置创建采集器、仓储、发布器。只有 `python -m squeeze` 用它。"""

from __future__ import annotations

import asyncio

import httpx

from common.clock import Clock
from common.logging import get_logger
from contract import SignalRules
from publish import read_vitals
from squeeze.app import App, ArchiveConfig
from squeeze.attribution import BackfillConfig
from squeeze.budget import check_scan_budget, check_stage_gap
from squeeze.collecting import ScanBudget
from squeeze.config import Settings
from squeeze.domain import ExchangeCollector
from squeeze.publisher import PublishConfig, Publisher
from squeeze.rules import load_rules
from squeeze.status import StatusFile
from squeeze.storage import SqueezeRepo, create_db_engine

_log = get_logger(__name__)
_HOUR_MS = 3_600_000
_DAY_MS = 24 * _HOUR_MS


def build_collectors(clock: Clock) -> tuple[ExchangeCollector, ...]:
    """创建币安（BinanceCollector）与 OKX（OkxCollector）采集器。

    延迟导入：评分 / 回放 / 测试不需要加载采集器及其 HTTP 依赖。
    用采集器包提供的工厂函数装配（它们负责限流桶、重试策略与 HTTP 客户端）；
    代理、限流、重试等参数由 `squeeze.collectors.CollectorSettings` 读环境变量。
    """
    from squeeze.collectors import (
        CollectorSettings,
        build_binance_collector,
        build_okx_collector,
    )

    settings = CollectorSettings()
    return (
        build_binance_collector(settings, clock=clock),
        build_okx_collector(settings, clock=clock),
    )


def build_http_client(settings: Settings) -> httpx.AsyncClient:
    """发布用的 HTTP 客户端：不读环境里的代理设置（中继在内网，不该走出站代理）。"""
    return httpx.AsyncClient(timeout=settings.publish_timeout_s, trust_env=False)


def build_publisher(settings: Settings, client: httpx.AsyncClient, clock: Clock) -> Publisher:
    cfg = PublishConfig(
        base_url=settings.relay_ingest_url,
        secret=settings.relay_ingest_secret.get_secret_value(),
        retries=settings.publish_retries,
        backoff_s=settings.publish_backoff_s,
    )
    return Publisher(client, cfg, clock)


def build_app(
    settings: Settings,
    collectors: tuple[ExchangeCollector, ...],
    client: httpx.AsyncClient,
    clock: Clock,
) -> App:
    """按配置装配一轮扫描的依赖（规则加载、启动自检或数据库初始化失败会直接抛出）。"""
    rules = load_rules(settings.rules_path)  # 先验规则与配置：失败时还没打开数据库，无需清理
    check_stage_gap(settings, rules.signals)
    check_scan_budget(collectors, settings, rules)
    publisher = build_publisher(settings, client, clock)
    return App(
        collectors=collectors,
        repo=SqueezeRepo(create_db_engine(settings.db_url)),
        rules=rules,
        clock=clock,
        publisher=publisher,
        cadence_s=settings.interval_s,
        backfill=BackfillConfig(
            give_up_h=settings.backfill_give_up_h,
            max_signals=settings.backfill_max_signals,
            budget_s=settings.interval_s * settings.backfill_budget_ratio,
            max_consecutive_failures=settings.backfill_max_consecutive_failures,
        ),
        scan_budget=ScanBudget(exchange_s=settings.interval_s * settings.scan_budget_ratio),
        retention_ms=retention_ms(settings, rules.signals),
        archive=archive_config(settings, rules.signals),
        status=StatusFile(settings.status_path, vitals=lambda: read_vitals(publisher.counts)),
    )


def _backfill_span_ms(settings: Settings, signals: SignalRules) -> int:
    """归因回填最远还会用到多久以前的信号（毫秒），另加一天余量。"""
    longest_h = max(signals.windows_h)
    return int((longest_h + 2 * max(settings.backfill_give_up_h, longest_h)) * _HOUR_MS) + _DAY_MS


def archive_config(settings: Settings, signals: SignalRules) -> ArchiveConfig:
    """留存配置：每一轮的价格留到不会再有信号要用它算同期基准为止。"""
    return ArchiveConfig(
        inputs_interval_s=settings.inputs_interval_s,
        inputs_keep_ms=settings.inputs_days * _DAY_MS,
        prices_keep_ms=_backfill_span_ms(settings, signals),
    )


def retention_ms(settings: Settings, signals: SignalRules) -> int:
    """保留期（毫秒）：取配置值，但不低于阶段统计、阶段表现与归因回填还要用到的最长回看期。"""
    recent_ms = max(signals.stats_days * _DAY_MS + _DAY_MS, _backfill_span_ms(settings, signals))
    floor_ms = max(recent_ms, max(signals.perf_periods_d, default=0) * _DAY_MS)
    wanted_ms = int(settings.retention_days * _DAY_MS)
    if wanted_ms < floor_ms:
        _log.warning(
            "retention_raised_to_floor",
            configured_days=settings.retention_days,
            floor_days=round(floor_ms / _DAY_MS, 2),
        )
    return max(wanted_ms, floor_ms)


async def close_collectors(collectors: tuple[ExchangeCollector, ...]) -> None:
    """关闭采集器持有的连接；协议没规定 `aclose`，有就调，单个失败不影响其余。"""
    for collector in collectors:
        aclose = getattr(collector, "aclose", None)
        if aclose is None:
            continue
        try:
            result = aclose()
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            _log.exception("collector_close_failed", exchange=collector.name)
