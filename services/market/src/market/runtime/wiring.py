"""进程装配：按配置创建采集器、仓储、发布器、实时价泵与一轮编排。只有命令行入口用它。"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import httpx

from common.clock import Clock
from common.logging import get_logger
from market.config import Settings
from market.ports import PriceSource, Store
from market.rules import MarketRules
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.cycle import Cadences, Service, retention_ms
from market.runtime.inputs import structure_start_ms
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.p2.calcs import Calcs, default_calcs
from market.runtime.p2.ledger import pause_limit_ms
from market.runtime.p2.live import LiveFrames, LiveParams
from market.runtime.p2.pipeline import P2Pipeline
from market.runtime.p2.pivot_contexts import LIVE_SETTLE_MS, PivotContexts
from market.runtime.p2.runner import Runner
from market.runtime.p2.service import P2Service, Submit
from market.runtime.price import PriceConfig, PricePump
from market.runtime.sources import Sources, classify
from market.runtime.tuning import PRIMARY_VENUE, Tuning
from market.sentinel.types import EngineCfg
from publish import PublishConfig, Publisher

if TYPE_CHECKING:
    from market.notify.dispatcher import Dispatcher

__all__ = [
    "COLLECTOR_FACTORIES",
    "P2_COLLECTOR_FACTORIES",
    "Factory",
    "P2Rules",
    "build_dispatcher",
    "build_http_client",
    "build_p2",
    "build_price_pump",
    "build_publisher",
    "build_service",
    "build_sources",
    "load_p2_rules",
]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Factory:
    """一个采集器工厂的位置与调用方式。

    Attributes:
        module / name: 工厂函数所在模块与函数名。
        clock_keyword: True 表示 `factory(settings, clock=clock)`，
            False 表示 `factory(settings, clock)`。
    """

    module: str
    name: str
    clock_keyword: bool


COLLECTOR_FACTORIES: Final[tuple[Factory, ...]] = (
    Factory("market.collectors.cex.factory_rest", "build_cex_rest_collectors", True),
    Factory("market.collectors.cex.binance_ws", "binance_price_stream", False),
    Factory("market.collectors.cex.bybit_ws", "bybit_trade_stream", False),
    Factory("market.collectors.cex.okx_ws", "okx_trade_stream", False),
    Factory("market.collectors.cex.coinbase_ws", "coinbase_trade_stream", False),
    Factory("market.collectors.alt", "build_hyperliquid_collector", True),
    Factory("market.collectors.alt", "build_deribit_collector", True),
    Factory("market.collectors.alt", "build_defillama_collector", True),
)
"""真实采集器的工厂（由采集器实现方提供）。它们改名或搬家时只改这张表。"""

P2_COLLECTOR_FACTORIES: Final[tuple[Factory, ...]] = (
    Factory("market.collectors.cex.binance_liq_ws", "binance_liq_stream", False),
    Factory("market.collectors.cex.bybit_liq_ws", "bybit_liq_stream", False),
)
"""P2 的强平流工厂（规格：币安、Bybit）。**可选**：模块或函数还不存在时只记一条 warning、
照常启动（`liq_burst` 规则因没有强平数据自动跳过）。它们落地时名字若不同，只改这张表。"""


def _build(factory: Factory, settings: Settings, clock: Clock) -> tuple[object, ...]:
    """调用一个工厂；导入或构造失败只记日志（缺的数据源对应字段输出 null）。"""
    try:
        function = getattr(importlib.import_module(factory.module), factory.name)
        built = (
            function(settings, clock=clock) if factory.clock_keyword else function(settings, clock)
        )
    except Exception:
        _log.exception("collector_build_failed", module=factory.module, factory=factory.name)
        return ()
    return tuple(built) if isinstance(built, tuple | list) else (built,)


def _available(factory: Factory) -> bool:
    """可选工厂是否已经落地（模块能导入且有那个函数）；没有只记 warning。"""
    try:
        present = hasattr(importlib.import_module(factory.module), factory.name)
    except ImportError:
        present = False
    if not present:
        _log.warning("optional_collector_missing", module=factory.module, factory=factory.name)
    return present


def build_sources(
    settings: Settings,
    clock: Clock,
    factories: Sequence[Factory] = COLLECTOR_FACTORIES,
    optional: Sequence[Factory] = (),
) -> Sources:
    """创建全部采集器与流。

    延迟导入：回放 / 测试不需要加载采集器及其网络依赖。工厂返回一个对象或一组对象，
    这里按它们实现的 Protocol 归类（`sources.classify`），不依赖具体类名。
    `optional` 里的工厂还没落地就跳过（P2 的强平流）。
    """
    usable = (*factories, *(factory for factory in optional if _available(factory)))
    objects = [item for factory in usable for item in _build(factory, settings, clock)]
    sources = classify(objects)
    _log.info(
        "sources_built",
        rest=[str(c.venue) for c in sources.rest],
        trade_streams=[f"{s.venue}.{s.market}" for s in sources.trade_streams],
        liq_streams=[str(s.venue) for s in sources.liq_streams],
        price_stream=sources.price_stream is not None,
        options=sources.options is not None,
        hl=sources.hl is not None,
        macro=sources.macro is not None,
    )
    return sources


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


def _price_fallback(sources: Sources) -> PriceSource | None:
    for collector in sources.rest:
        if collector.venue == PRIMARY_VENUE and isinstance(collector, PriceSource):
            return collector
    return None


def build_price_pump(
    settings: Settings, sources: Sources, publisher: Publisher, clock: Clock, tuning: Tuning
) -> PricePump:
    cfg = PriceConfig(
        symbol=settings.symbol,
        push_interval_s=settings.price_push_interval_s,
        stale_s=settings.price_ws_stale_s,
        poll_interval_s=settings.price_poll_interval_s,
        restart_s=tuning.stream_restart_s,
    )
    return PricePump(sources.price_stream, _price_fallback(sources), publisher, clock, cfg)


@dataclass(frozen=True, slots=True)
class P2Rules:
    """P2 的规则：结构引擎、哨兵，以及宏观事件哨兵（自己的文件与版本；None 表示不跑）。"""

    structure: StructureRules
    sentinels: EngineCfg
    macro: EngineCfg | None = None


def load_p2_rules(settings: Settings) -> P2Rules:
    """读取 P2 规则（路径取配置，缺省用包内文件）。

    Raises:
        market.rules.RulesError: 文件读不到或内容有误。
    """
    from market.rules.macro_sentinels import load_macro_sentinel_rules
    from market.rules.p2 import load_sentinel_rules, load_structure_rules

    sentinels = load_sentinel_rules(settings.sentinel_rules_path)
    return P2Rules(
        load_structure_rules(settings.structure_rules_path),
        sentinels,
        load_macro_sentinel_rules(sentinels, settings.macro_sentinel_rules_path),
    )


def build_dispatcher(
    settings: Settings, store: Store, cfg: EngineCfg, clock: Clock
) -> Dispatcher | None:
    """按环境变量构造推送调度器；一个渠道都没配、或构造失败时返回 None（推送整体禁用）。

    延迟导入推送模块：回放夹具等命令不必加载各渠道的实现。
    """
    try:
        from market.notify.dispatcher import Dispatcher, build_channels

        channels = build_channels(settings)
        if not channels:
            _log.info("notify_disabled", reason="没有配置任何推送渠道")
            return None
        dispatcher = Dispatcher(
            channels, store, cfg, settings.notify_min_severity,
            now_ms=clock.now_ms, sleep=asyncio.sleep,
        )  # fmt: skip
    except Exception as exc:  # 推送装不起来不许拖垮行情服务
        _log.exception("notify_build_failed", error=type(exc).__name__)
        return None
    _log.info("notify_enabled", channels=[str(channel.name) for channel in channels])
    return dispatcher


def build_p2(
    settings: Settings,
    rules: MarketRules,
    p2_rules: P2Rules,
    store: Store,
    tuning: Tuning,
    bars: BarCache,
    submit: Submit | None = None,
    calcs: Calcs | None = None,
) -> P2Service:
    """装配 P2：线上流水线与状态准备器各用一个 `Runner`（助推因子缓存互不干扰）。

    宏观哨兵只接在线上流水线上：重建按历史时刻重走，而经济日历没有历史。拐点的盘面两边都补，
    走同一段代码；线上要等刚确认那几分钟的数据落定才定下来。

    Args:
        bars: 与 P1 结构块共用的 1m 条缓存。
        submit: 推送入队函数；None 表示不推送。
        calcs: 计算器与哨兵引擎入口；缺省用真实实现（测试里换成替身）。
    """
    calcs = calcs if calcs is not None else default_calcs()
    symbol, structure, cfg = settings.symbol, p2_rules.structure, p2_rules.sentinels
    params = LiveParams(
        perp_start_ms=lambda now_ms: structure_start_ms(now_ms, rules),
        side_window_days=tuning.p2_side_window_days,
        htf_limits={"1d": tuning.p2_htf_1d_limit, "1w": tuning.p2_htf_1w_limit},
        dvol_stale_ms=int(tuning.options_stale_cycles * settings.options_interval_s * 1000),
    )
    settled = PivotContexts(store, structure, symbol)
    live = PivotContexts(store, structure, symbol, settle_ms=LIVE_SETTLE_MS)
    pipeline = P2Pipeline(
        Runner(calcs, structure, cfg, symbol, macro=p2_rules.macro, contexts=live),
        store,
        LiveFrames(store, structure, symbol, bars, params),
        pause_ms=pause_limit_ms(tuning, settings.interval_s),
    )
    bootstrap = Bootstrap(Runner(calcs, structure, cfg, symbol, contexts=settled), store, tuning)
    return P2Service(pipeline, bootstrap, store, tuning, submit, cycle_s=settings.interval_s)


def build_service(
    settings: Settings,
    rules: MarketRules,
    sources: Sources,
    store: Store,
    publisher: Publisher,
    clock: Clock,
    tuning: Tuning,
    pump: PricePump | None = None,
    p2_rules: P2Rules | None = None,
    submit: Submit | None = None,
    calcs: Calcs | None = None,
) -> Service:
    """装配一轮编排；给了 `pump` 就把实时价与它的健康条目接进来，给了 `p2_rules` 就接上 P2。"""
    service = Service(
        sources=sources,
        store=store,
        rules=rules,
        clock=clock,
        publisher=publisher,
        cadences=Cadences(
            settings.interval_s,
            settings.options_interval_s,
            settings.macro_interval_s,
            settings.pivots_interval_s,
        ),
        symbol=settings.symbol,
        book_depth_pct=settings.book_depth_pct,
        stablecoin_days=settings.stablecoin_days,
        tuning=tuning,
        retention_ms=retention_ms(settings.retention_days, rules, settings.backfill_days),
        status_path=settings.status_path,
    )
    if pump is not None:
        service.live_price = pump.latest
        service.extra_health = pump.health
    if p2_rules is not None:
        service.p2 = build_p2(
            settings, rules, p2_rules, store, tuning, service.bar_cache(), submit, calcs
        )
        service.p2.wall_ms = clock.now_ms
    return service
