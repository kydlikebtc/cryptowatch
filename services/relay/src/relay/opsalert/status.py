"""运维告警此刻的状况：后台线程写、管理后台读。

每次更新都换一个新的不可变对象，读的一方不用加锁；只有后台线程那一个写的人。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from relay.opsalert.model import Alert

__all__ = ["OpsPulse", "OpsStatus"]


@dataclass(frozen=True, slots=True)
class OpsPulse:
    running: bool = False
    """后台线程在跑。关掉了、没能启动、已经停下时都是 False。"""
    started_ms: int | None = None
    round_ms: int | None = None
    """最近一次判断成功是什么时候开始的。"""
    failing: tuple[str, ...] = ()
    """最近一直发不出去的渠道。"""
    heartbeat_ok: bool | None = None
    """最近一次心跳成功没有；没配置、还没发过时是 None。"""
    open_alerts: tuple[Alert, ...] | None = None
    """没恢复的，数字是最近一轮的；None 表示启动后还没有判断过，要看库里上次停下时的。"""


class OpsStatus:
    def __init__(self) -> None:
        self._pulse = OpsPulse()

    def get(self) -> OpsPulse:
        return self._pulse

    def update(self, **changes: Any) -> None:
        self._pulse = replace(self._pulse, **changes)
