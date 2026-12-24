"""运行时：把配置、数据库、认证、块存储、最新价、广播器装配成一个对象，两个应用共享它。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from common.clock import Clock, SystemClock
from common.logging import get_logger
from relay.auth import AuthService
from relay.blocks import BlockStore
from relay.broadcast import Broadcaster
from relay.config import Settings, load_settings
from relay.counters import IngestStats, LoginStats, RequestStats
from relay.db import Database
from relay.hooks import BlockObserver
from relay.netutil import Network, parse_networks
from relay.opsalert.status import OpsStatus
from relay.prices import PriceBoard
from relay.ratelimit import LoginRateLimiter
from relay.replayguard import ReplayGuard

_log = get_logger(__name__)
_MS: Final = 1000


@dataclass(frozen=True, slots=True)
class Runtime:
    settings: Settings
    clock: Clock
    db: Database
    auth: AuthService
    blocks: BlockStore
    broadcaster: Broadcaster
    trusted_proxies: tuple[Network, ...]
    ingest_allow: tuple[Network, ...]
    replay_guard: ReplayGuard
    prices: PriceBoard
    price_replay_guard: ReplayGuard
    # 可变计数不参与比较与哈希。
    request_stats: RequestStats = field(compare=False)
    login_stats: LoginStats = field(compare=False)
    ingest_stats: IngestStats = field(compare=False)
    # 块被接受后的旁路通知（归档、规则版本记录）；装配约定见 `relay.hooks`。
    observers: tuple[BlockObserver, ...] = ()
    # 运维告警的后台线程写、管理后台读。
    ops_status: OpsStatus = field(default_factory=OpsStatus, compare=False)

    def close(self) -> None:
        self.db.close()


def _log_ready(settings: Settings, loaded: Sequence[str]) -> None:
    _log.info(
        "runtime_ready",
        data_dir=str(settings.data_dir),
        blocks_loaded=list(loaded),
        eviction_policy=settings.eviction_policy.value,
        cookie_secure=settings.cookie_secure,
        trusted_proxies=list(settings.trusted_proxies),
        ingest_allow_ips=list(settings.ingest_allow_ips),
        static_dir=None if settings.static_dir is None else str(settings.static_dir),
    )


def build_runtime(settings: Settings, clock: Clock | None = None) -> Runtime:
    """建库、建表、从盘加载块。

    Raises:
        DatabaseError: 数据库初始化失败。
    """
    used_clock: Clock = clock if clock is not None else SystemClock()
    db = Database(settings.db_url)
    limiter = LoginRateLimiter(
        ip_limit=settings.login_ip_limit,
        global_limit=settings.login_global_limit,
        reserved_limit=settings.login_reserved_limit,
        window_s=settings.login_window_s,
    )
    login_stats = LoginStats()
    blocks = BlockStore(settings.data_dir)
    started_ms = used_clock.now_ms()
    loaded = blocks.load_from_disk(started_ms)
    runtime = Runtime(
        settings=settings,
        clock=used_clock,
        db=db,
        auth=AuthService(db, settings, used_clock, limiter, login_stats),
        blocks=blocks,
        broadcaster=Broadcaster(
            queue_size=settings.sse_queue_size,
            max_subscribers=settings.sse_max_subscribers,
            max_per_key=settings.sse_max_per_session,
        ),
        trusted_proxies=parse_networks(settings.trusted_proxies),
        ingest_allow=parse_networks(settings.ingest_allow_ips),
        # 签名在时间窗两侧各有效 window 秒：记够 2×window 就不会有「忘了但仍能验签」的请求。
        replay_guard=ReplayGuard(
            ttl_ms=2 * settings.ingest_window_s * _MS,
            max_entries=settings.ingest_replay_cache_size,
        ),
        prices=PriceBoard(max_symbols=settings.price_max_symbols),
        # 实时价每秒一条：单独一个缓存，过了 2×window 的签名随写入清掉，不挤占块的名额。
        price_replay_guard=ReplayGuard(
            ttl_ms=2 * settings.ingest_window_s * _MS,
            max_entries=settings.ingest_price_replay_cache_size,
        ),
        request_stats=RequestStats(started_ms=started_ms),
        login_stats=login_stats,
        ingest_stats=IngestStats(started_ms=started_ms),
    )
    _log_ready(settings, loaded)
    return runtime


# `uvicorn relay.public:app` / `relay.ingest:app` 用的进程级默认运行时（惰性创建）。
_DEFAULT_KEY: Final = "default"
_default: dict[str, Runtime] = {}


def get_default_runtime() -> Runtime:
    """按环境变量创建（只创建一次）进程级运行时。

    Raises:
        ConfigError: 配置缺失或非法。
        DatabaseError: 数据库初始化失败。
    """
    existing = _default.get(_DEFAULT_KEY)
    if existing is not None:
        return existing
    runtime = build_runtime(load_settings())
    _default[_DEFAULT_KEY] = runtime
    return runtime


def reset_default_runtime() -> None:
    """关闭并丢弃默认运行时（测试用）。"""
    runtime = _default.pop(_DEFAULT_KEY, None)
    if runtime is not None:
        runtime.close()
