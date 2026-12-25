"""唯一的装配点：数据源、存储、计算部件、发布与推送在这里接起来，其他文件不直接构造它们。

单个数据源构造失败只少它自己：记日志、按「没有这个源」继续。规则文件与数据库打不开则直接报错。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import httpx

from chain.collectors import cex as cex_sources
from chain.collectors import hl as hl_sources
from chain.config import Settings
from chain.marketdb import open_market_reader
from chain.ports import ChainStore, MarketReader
from chain.profile import ProfileService
from chain.rules import ChainRules
from chain.runtime.big_trades import BigTradeIngest
from chain.runtime.budget_log import BudgetLog
from chain.runtime.cex_feed import CexFeed
from chain.runtime.cex_part import CexPart, grace_ms
from chain.runtime.health import HealthBoard
from chain.runtime.hl_buffer import HlWriteBuffer
from chain.runtime.hl_liq import LiqWatcher
from chain.runtime.hl_moves import MovesTracker
from chain.runtime.hl_part import HlPart
from chain.runtime.hl_sink import HlSink
from chain.runtime.liq_calibrator import LiqCalibrator
from chain.runtime.liq_gate import ConfirmGate
from chain.runtime.liq_part import LiqPart
from chain.runtime.maintenance import Maintenance
from chain.runtime.metrics import HourlyMetrics
from chain.runtime.notify_ops import NotifyRunner, undelivered_events
from chain.runtime.outbox import Outbox, PublisherLike
from chain.runtime.outcomes_part import OutcomesPart
from chain.runtime.panorama_part import PanoramaPart
from chain.runtime.parts import Board, HlSources, Sources
from chain.runtime.prune_watch import PruneWatch
from chain.runtime.sentinel_context import MarketContext
from chain.runtime.sentinel_part import SentinelPart
from chain.runtime.service import Cadence, Parts, Service
from chain.runtime.tuning import S_MS, Tuning
from chain.sentinel import default_registry
from chain.universe import UniverseRunner, WeightBudget
from common.clock import Clock
from common.logging import get_logger
from publish import PublishConfig, Publisher
from quant.outcomes import OutcomeRules

__all__ = [
    "App",
    "build_app",
    "build_hl_sources",
    "build_http_client",
    "build_notify",
    "build_publisher",
    "build_sources",
    "close_sources",
]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class App:
    """装配好的服务；生命周期由 `chain.runtime.serve` 管。"""

    rules: ChainRules
    tuning: Tuning
    clock: Clock
    sources: Sources
    store: ChainStore
    service: Service
    feed: CexFeed
    maintenance: Maintenance
    notify: NotifyRunner | None
    calibrator: LiqCalibrator | None = None


# ---------------------------------------------------------------- 数据源
def _guarded[T](name: str, build: Callable[[], T]) -> T | None:
    try:
        return build()
    except Exception as exc:
        _log.exception("source_build_failed", source=name, error=type(exc).__name__)
        return None


def build_hl_sources(settings: Settings, rules: ChainRules, clock: Clock) -> HlSources:
    """Hyperliquid 四件套，共用一个权重预算。"""
    budget = WeightBudget(rules.universe.budget, clock)
    return HlSources(
        budget=budget,
        info=hl_sources.build_info_source(settings, budget, rules.universe.budget.weights, clock),
        stream=hl_sources.build_stream(settings, clock),
        leaderboard=hl_sources.build_leaderboard_source(settings, clock),
    )


def build_sources(settings: Settings, rules: ChainRules, clock: Clock) -> Sources:
    """按配置构造全部数据源；不发请求。每所单独构造，一所有问题不影响别的所。"""
    hl = None
    if settings.hl_enabled:
        hl = _guarded("hyperliquid", lambda: build_hl_sources(settings, rules, clock))
    one = [settings.model_copy(update={"cex_venues": (venue,)}) for venue in settings.cex_venues]
    rest = [
        _guarded(
            f"{item.cex_venues[0]}.rest",
            partial(cex_sources.build_cex_collectors, item, rules.cex, clock),
        )
        for item in one
    ]
    big = [
        _guarded(
            f"{item.cex_venues[0]}.big",
            partial(cex_sources.build_big_trade_streams, item, rules.panorama.big, clock),
        )
        for item in one
    ]
    return Sources(
        hl=hl,
        cex=tuple(source for found in rest for source in found or ()),
        big=tuple(source for found in big for source in found or ()),
        market=open_market_reader(settings.market_db_url, clock),
    )


async def close_sources(sources: Sources, *, step_s: float) -> None:
    """并发关闭全部数据源；单个关不掉只记日志。"""
    hl = sources.hl
    closers = {
        **({} if hl is None else {
            "hl.info": hl.info.aclose, "hl.stream": hl.stream.aclose,
            "hl.leaderboard": hl.leaderboard.aclose,
        }),
        **{f"{collector.venue}.rest": collector.aclose for collector in sources.cex},
        **{f"{stream.venue}.big": stream.aclose for stream in sources.big},
    }  # fmt: skip
    results = await asyncio.gather(
        *(asyncio.wait_for(close(), step_s) for close in closers.values()), return_exceptions=True
    )
    for name, result in zip(closers, results, strict=True):
        if isinstance(result, Exception):
            _log.warning("source_close_failed", source=name, error=type(result).__name__)
    sources.market.close()


# ---------------------------------------------------------------- 发布与推送
def build_http_client(settings: Settings) -> httpx.AsyncClient:
    """发布用的 HTTP 客户端：不读环境里的代理设置（中继在内网，不该走出站代理）。"""
    return httpx.AsyncClient(timeout=settings.publish_timeout_s, trust_env=False)


def build_publisher(settings: Settings, client: httpx.AsyncClient, clock: Clock) -> Publisher:
    """带签名与重试的发布器。"""
    cfg = PublishConfig(
        base_url=settings.relay_ingest_url,
        secret=settings.relay_ingest_secret.get_secret_value(),
        retries=settings.publish_retries,
        backoff_s=settings.publish_backoff_s,
    )
    return Publisher(client, cfg, clock)


def build_notify(
    settings: Settings, rules: ChainRules, store: ChainStore, clock: Clock, tuning: Tuning
) -> tuple[NotifyRunner, tuple[str, ...]] | None:
    """推送的看护与渠道名；一个渠道都没配、或构造失败时为 None（整体不推送）。"""
    cfg = rules.sentinels
    try:
        from sentinelkit.notify.channels import build_channels  # 别的命令不必加载各渠道的实现
        from sentinelkit.notify.dispatcher import Dispatcher

        channels = build_channels(settings, cfg)
        if not channels:
            _log.info("notify_disabled", reason="没有配置任何推送渠道")
            return None
        dispatcher = Dispatcher(
            channels, store, cfg, settings.notify_min_severity,
            now_ms=clock.now_ms, sleep=asyncio.sleep,
        )  # fmt: skip
    except Exception as exc:  # 推送装不起来不许拖垮主循环
        _log.exception("notify_build_failed", error=type(exc).__name__)
        return None
    names = tuple(str(channel.name) for channel in channels)
    window_ms = round(cfg.notify.redeliver_window_s * S_MS)
    _log.info("notify_enabled", channels=names)
    runner = NotifyRunner(
        dispatcher,
        restart_s=tuning.notify_restart_s,
        close_s=tuning.notify_close_s,
        recover=lambda: undelivered_events(
            store, names, now_ms=clock.now_ms(), window_ms=window_ms
        ),
    )
    return runner, names


# ---------------------------------------------------------------- 计算部件
def _build_hl(
    symbol: str, sources: HlSources, rules: ChainRules, store: ChainStore, clock: Clock,
    tuning: Tuning,
) -> HlPart:  # fmt: skip
    buffer = HlWriteBuffer(store, max_rows=tuning.buffer_max_rows)
    moves = MovesTracker(
        symbol=symbol, rules=rules.profiles, window_h=rules.hl_calc.events.window_h,
        settle_ms=tuning.moves_settle_ms, adopt_ms=tuning.moves_adopt_ms,
    )  # fmt: skip
    gate = ConfirmGate(
        rules.universe.budget, sources.budget.state, share=tuning.liq_confirm_event_share
    )
    liq = LiqWatcher(
        sources.info, save=buffer.add_liq_event, save_change=buffer.add_change,
        max_attempts=tuning.liq_confirm_attempts, parallel=tuning.liq_confirm_parallel,
        retry_gap_s=tuning.liq_confirm_gap_s, gate=gate.take,
    )  # fmt: skip
    sink = HlSink(
        rules=rules.hl_calc, buffer=buffer, moves=moves, liq=liq, clock=clock,
        profiles=ProfileService(info=sources.info, store=store, rules=rules.profiles, clock=clock),
    )  # fmt: skip
    universe = UniverseRunner(
        symbol=symbol, info=sources.info, stream=sources.stream, leaderboard=sources.leaderboard,
        store=store, budget=sources.budget, rules=rules.universe, profile_rules=rules.profiles,
        clock=clock, sink=sink,
    )  # fmt: skip
    sink.bind(universe)
    return HlPart(symbol, store, rules, tuning, universe, sink, buffer, moves, liq)


def _build_sentinels(
    settings: Settings, rules: ChainRules, tuning: Tuning, market: MarketReader, store: ChainStore,
    notify: tuple[NotifyRunner, tuple[str, ...]] | None, hl_part: HlPart | None,
) -> SentinelPart:  # fmt: skip
    runner, channels = notify if notify is not None else (None, ())
    return SentinelPart(
        store, rules.sentinels, default_registry(), symbol=settings.symbol,
        big_settle_ms=round(tuning.big_settle_s * S_MS),
        # 与「慢车道的块多久没更新就不再用」、回放判断断档是同一个界
        round_gap_ms=round(tuning.block_stale_cycles * settings.interval_s * S_MS),
        fill_spans=dict if hl_part is None else lambda: hl_part.liq.fill_spans,
        channels=channels,
        submit=(lambda _events: None) if runner is None else runner.submit,
        context=MarketContext(market, settings.context_max_age_s * S_MS).line,
    )  # fmt: skip


def _build_parts(
    settings: Settings, rules: ChainRules, outcome_rules: OutcomeRules, tuning: Tuning,
    clock: Clock, sources: Sources, store: ChainStore,
    notify: tuple[NotifyRunner, tuple[str, ...]] | None, halted: Callable[[], bool], persist: bool,
) -> Parts:  # fmt: skip
    symbol, venues, market, hl = settings.symbol, settings.cex_venues, sources.market, sources.hl
    hl_part = None if hl is None else _guarded(
        "hl_positions", lambda: _build_hl(symbol, hl, rules, store, clock, tuning)
    )  # fmt: skip
    versions = {"hl": rules.hl_calc.rule_version, "cex": rules.cex.rule_version}
    return Parts(
        hl=hl_part,
        cex=CexPart(symbol, venues, store, market, rules.cex, tuning, halted, persist),
        liq_est=LiqPart(
            symbol, venues, store, market, rules.liq_est, tuning, grace_ms(rules.cex, tuning),
            halted, persist,
        ),
        panorama=PanoramaPart(
            symbol, venues, store, market, rules.panorama, tuning, settings.hl_enabled
        ),
        ladder=rules.ladder,
        sentinels=_guarded(
            "chain_sentinels",
            lambda: _build_sentinels(settings, rules, tuning, market, store, notify, hl_part),
        ),
        big=BigTradeIngest(store, symbol, max_rows=tuning.buffer_max_rows),
        budget=None if hl is None else BudgetLog(hl.budget, store),
        # 周期调得比宽限还长时，也要保证整点后的第一轮赶得上
        metrics=HourlyMetrics(
            store, symbol, versions,
            grace_ms=round(max(tuning.metric_grace_s, 2 * settings.interval_s) * S_MS),
            lots_grace_ms=round(
                max(tuning.metric_lots_grace_s, 2 * settings.cex_interval_s) * S_MS
            ),
        ),
        outcomes=OutcomesPart(
            store, market, outcome_rules, symbol=symbol,
            sentinel_version=rules.sentinels.rule_version,
            giveup_hold_ms=round(tuning.outcome_giveup_hold_s * S_MS), halted=halted,
        ),
    )  # fmt: skip


def _build_feed(
    settings: Settings, rules: ChainRules, tuning: Tuning, clock: Clock, sources: Sources,
    store: ChainStore,
) -> CexFeed:  # fmt: skip
    return CexFeed(
        sources.cex, store, symbol=settings.symbol, rules=rules.cex,
        mmr_refresh_h=rules.liq_est.mmr_refresh_h, interval_s=settings.cex_interval_s,
        repair_interval_s=tuning.cex_repair_interval_s, clock=clock,
        error_chars=tuning.error_chars, poll_limit_s=tuning.cex_poll_limit_s,
        first_repair_s=tuning.cex_first_repair_s, taker_ready_s=tuning.taker_ready_s,
    )  # fmt: skip


def _build_calibrator(
    settings: Settings, rules: ChainRules, tuning: Tuning, clock: Clock, sources: Sources,
    store: ChainStore, halted: Callable[[], bool],
) -> LiqCalibrator | None:  # fmt: skip
    """自动校准；间隔设为 0 时整个关掉，手动命令照样能用。"""
    if settings.liq_calibrate_interval_s == 0:
        _log.info("liq_calibration_disabled", reason="CHAIN_LIQ_CALIBRATE_INTERVAL_S=0")
        return None
    return LiqCalibrator(
        sources.market, store, settings.cex_venues, settings.symbol, rules.liq_est, tuning, clock,
        interval_ms=settings.liq_calibrate_interval_s * S_MS, halted=halted,
    )  # fmt: skip


def build_app(
    settings: Settings,
    rules: ChainRules,
    *,
    outcome_rules: OutcomeRules,
    tuning: Tuning,
    clock: Clock,
    sources: Sources,
    store: ChainStore,
    publisher: PublisherLike,
    with_notify: bool = True,
    halted: Callable[[], bool] = lambda: False,
    persist: bool = True,
) -> App:
    """把全部部件接起来；不发请求、不读写库。

    Args:
        outcome_rules: 哨兵事后表现的规则，见 `chain.rules.outcomes`。
        persist: CEX 两个状态机推进后要不要存库；`once` 没有补历史，只在内存里算。
    """
    notify = build_notify(settings, rules, store, clock, tuning) if with_notify else None
    parts = _build_parts(
        settings, rules, outcome_rules, tuning, clock, sources, store, notify, halted, persist
    )
    feed = _build_feed(settings, rules, tuning, clock, sources, store)
    outbox = Outbox(publisher, clock)
    runner = None if notify is None else notify[0]
    watch = PruneWatch(
        store, clock, interval_s=tuning.prune_interval_s, first_s=tuning.prune_first_s
    )
    health = HealthBoard(
        sources=sources,
        market_configured=settings.market_db_url is not None,
        cex_errors=lambda: feed.errors,
        extra=lambda: (*outbox.health(), *watch.health(), *(runner.health() if runner else ())),
    )
    service = Service(
        parts=parts, health=health, outbox=outbox, board=Board(),
        cadence=Cadence(settings.interval_s, settings.cex_interval_s), tuning=tuning, clock=clock,
        hl_enabled=settings.hl_enabled, status_path=settings.status_path,
    )  # fmt: skip
    maintenance = Maintenance(store, rules, parts.hl, clock, settings.retention_days, watch)
    calibrator = _build_calibrator(settings, rules, tuning, clock, sources, store, halted)
    return App(
        rules, tuning, clock, sources, store, service, feed, maintenance, runner, calibrator
    )  # fmt: skip
