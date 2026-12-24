"""近期成功登录过的来源网段：全局登录名额用满时，这些来源改用预留名额（规格 09 第 6 节）。

名单从 `login_audit` 里成功的行得来，只在内存里，按 `network_key`（IPv4 /24、IPv6 /48）归并。
只有全局名额用满时才会来问，那多半是有人在刷登录，所以查库次数不能跟着请求量走：
最多 `RELOAD_MS` 查一次，每次最多读 `MAX_ROWS` 行，读不出来也要等到下一个间隔才重试。

网段是敏感信息：日志里只有个数，也不提供给任何接口。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from typing import Final

from common.logging import get_logger
from relay.db import Database, DatabaseError
from relay.netutil import is_ip, network_key

__all__ = ["KNOWN_DAYS", "KNOWN_FOR_MS", "KnownNetworks"]

_log = get_logger(__name__)

KNOWN_DAYS: Final = 30
KNOWN_FOR_MS: Final = KNOWN_DAYS * 86_400_000
"""多久以内登录过才算。审计保留得更短（`RELAY_AUDIT_RETENTION_DAYS`）时以保留期为准。"""
RELOAD_MS: Final = 60_000
MAX_ROWS: Final = 50_000
"""一次最多读多少条成功登录，从新到旧。超出的部分不认，免得一次查询拖得太久。"""
_MS: Final = 1000


class KnownNetworks:
    """线程安全（登录在线程池里执行）。"""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._last_login: Mapping[str, int] = {}  # 网段 -> 最近一次成功登录的时刻
        self._loaded_ms: int | None = None
        self._lock = threading.Lock()

    def contains(self, ip: str, now_ms: int) -> bool:
        """这个来源所在的网段近期有没有成功登录过；不是合法地址的一律没有。"""
        if not is_ip(ip):
            return False
        with self._lock:
            if self._is_due(now_ms):
                self._loaded_ms = now_ms  # 先记下：读不出来也不能让每个请求都去重试
                self._last_login = self._load(now_ms)
            last_ms = self._last_login.get(network_key(ip))
        return last_ms is not None and now_ms - last_ms <= KNOWN_FOR_MS

    def remember(self, ip: str, now_ms: int) -> None:
        """刚刚登录成功：不等下一次读库就生效。"""
        if not is_ip(ip):
            return
        network = network_key(ip)
        with self._lock:
            if self._loaded_ms is None:
                return  # 还没读过库，第一次读的时候自然会带上
            latest = max(now_ms, self._last_login.get(network, now_ms))
            self._last_login = {**self._last_login, network: latest}

    def _is_due(self, now_ms: int) -> bool:
        """时钟往回跳过的话立即重读，否则要等它追上来才会刷新。"""
        loaded_ms = self._loaded_ms
        return loaded_ms is None or not 0 <= now_ms - loaded_ms < RELOAD_MS

    def _load(self, now_ms: int) -> Mapping[str, int]:
        """读不出来时沿用上一份：宁可名单旧一点，也不能把老用户挡在外面。"""
        started = time.perf_counter()
        try:
            with self._db.read() as repo:
                rows = repo.recent_login_sources(now_ms - KNOWN_FOR_MS, MAX_ROWS)
        except DatabaseError as exc:
            _log.error("known_networks_load_failed", error=str(exc), kept=len(self._last_login))
            return self._last_login
        if len(rows) >= MAX_ROWS:
            _log.warning("known_networks_truncated", rows=len(rows), oldest_ms=rows[-1][1])
        # 从新到旧：倒过来写，同一个网段留下的就是最近的那次。
        found = {network_key(ip): at for ip, at in reversed(rows) if is_ip(ip)}
        _log.info(
            "known_networks_loaded",
            logins=len(rows),
            networks=len(found),
            elapsed_ms=round((time.perf_counter() - started) * _MS, 1),
        )
        return found
