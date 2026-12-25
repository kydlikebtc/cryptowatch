"""审计写入的两道闸：限速拒绝的尝试合并落库、登录时按保留期顺带清理（有最小间隔）。纯内存，线程安全。

规格 5.1 要求「所有尝试写 login_audit」。被限速拒绝的尝试是例外：它们不需要验码、
未登录即可无限触发，逐条落库等于把数据库写入口交给攻击者（写满数据卷后块文件也写不了）。
所以同一个限速桶在一个窗口内只落一条 `rate_limited`，其余只打日志并计数。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

__all__ = ["GateDecision", "PruneSchedule", "RateLimitedAuditGate"]


@dataclass(frozen=True, slots=True)
class GateDecision:
    """这次被限速的尝试要不要落库；`suppressed` 是该桶本窗口内已被合并掉的次数。"""

    write: bool
    suppressed: int = 0


class RateLimitedAuditGate:
    def __init__(self, *, window_ms: int, max_keys: int) -> None:
        if window_ms <= 0 or max_keys <= 0:
            raise ValueError("window_ms / max_keys 必须为正")
        self._window_ms = window_ms
        self._max_keys = max_keys
        self._seen: dict[str, tuple[int, int]] = {}  # key -> (窗口起点, 已合并次数)
        self._lock = threading.Lock()

    def check(self, key: str, now_ms: int) -> GateDecision:
        """每个桶每个窗口放行第一条；桶数达到上限后新桶也不放行（防止换 IP 刷行数）。"""
        with self._lock:
            cutoff = now_ms - self._window_ms
            self._seen = {k: v for k, v in self._seen.items() if v[0] > cutoff}
            entry = self._seen.get(key)
            if entry is not None:
                suppressed = entry[1] + 1
                self._seen[key] = (entry[0], suppressed)
                return GateDecision(False, suppressed)
            if len(self._seen) >= self._max_keys:
                return GateDecision(False)
            self._seen[key] = (now_ms, 0)
            return GateDecision(True)


class PruneSchedule:
    """「距上次清理是否已满间隔」的判断；进程启动后的第一次调用总是到期。"""

    def __init__(self, *, interval_ms: int) -> None:
        if interval_ms <= 0:
            raise ValueError("interval_ms 必须为正")
        self._interval_ms = interval_ms
        self._last_ms: int | None = None
        self._lock = threading.Lock()

    def due(self, now_ms: int) -> bool:
        """到期则返回 True 并把「上次清理」记为现在（同一时刻只有一个调用方拿到 True）。"""
        with self._lock:
            if self._last_ms is not None and now_ms - self._last_ms < self._interval_ms:
                return False
            self._last_ms = now_ms
            return True
