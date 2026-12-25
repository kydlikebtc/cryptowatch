"""行情侧最近一轮的上下文句（P6 规格 2.4 / 4.3）：附在链上哨兵事件后面的一句话。

行情服务每轮把它写进键值表 `p4_kv`，值是 `{"ts_ms": 毫秒整数, "line": 字符串或 null}`。这句话是
附带的：表、键不存在、内容坏了、库读不到，一律当作没有，不影响其他读法，也不影响哨兵触发。

读法单独成一个协议而不加进 `chain.ports.MarketReader`：端口在地基阶段已经定稿。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

__all__ = ["ContextNote", "ContextReader", "parse_context"]


@dataclass(frozen=True, slots=True)
class ContextNote:
    """行情侧某一轮的上下文。

    Attributes:
        ts_ms: 那一轮的时刻；过没过期由使用方判断。
        line: 一句话；那一轮说不出来（结构数据不可用）为 None。
    """

    ts_ms: int
    line: str | None


@runtime_checkable
class ContextReader(Protocol):
    """能读上下文句的行情库读取器。"""

    def sentinel_context(self) -> ContextNote | None:
        """行情侧最近一轮的上下文；没有或读不到为 None，从不抛异常。"""
        ...


def _is_ms(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def parse_context(value: str) -> ContextNote | None:
    """按约定的形状解析；不合形状的返回 None（由读取器记日志），多出来的键忽略。"""
    try:
        data = json.loads(value)
    except ValueError:
        data = None
    if isinstance(data, dict) and _is_ms(data.get("ts_ms")) and "line" in data:
        line = data["line"]
        if line is None or isinstance(line, str):
            return ContextNote(data["ts_ms"], line)
    return None
