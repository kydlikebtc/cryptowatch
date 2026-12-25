"""把当前的 4H 箱体上下文句写到行情库里给链上服务读的位置（P6 规格 2.4）。

位置是键值表 `p4_kv` 的 `sentinel.context` 键，值恒为 `{"ts_ms": 毫秒整数, "line": 字符串或 null}`。
这是两个服务之间的约定，形状由两边各一条测试守住。每轮覆盖同一行；停机时不清空，过没过期由读的
一方按 `ts_ms` 判断。

写不成只记日志：这句话是给别人用的附注，不许拖累本轮出块。没启用 P4 时表都不存在，这不是故障。
"""

from __future__ import annotations

import json
from typing import Final

from sqlalchemy import inspect

from common.logging import get_logger
from market.p4.models import KvRow, p4_table
from market.p4.storage import P4Store
from market.ports import Store
from market.storage.repo import MarketRepo

__all__ = ["CONTEXT_KEY", "ContextNote"]

_log = get_logger(__name__)
CONTEXT_KEY: Final = "sentinel.context"


def _payload(ts_ms: int, line: str | None) -> str:
    return json.dumps({"ts_ms": ts_ms, "line": line}, ensure_ascii=False, separators=(",", ":"))


class ContextNote:
    """每轮写一次；只记着上一次写成没有，免得一直写不成时每轮刷一条日志。"""

    def __init__(self, store: Store, symbol: str) -> None:
        # 键值表与行情在同一个库；测试里的替身存储没有这张表，当作没启用 P4
        self._kv = P4Store(store._db, symbol) if isinstance(store, MarketRepo) else None
        self._has_table = False
        self._failing = False

    def _ready(self, kv: P4Store) -> bool:
        if not self._has_table:
            name = p4_table(KvRow).name
            self._has_table = kv._db.read(
                "p4_table_exists", lambda conn: inspect(conn).has_table(name)
            )
        return self._has_table

    def write(self, ts_ms: int, line: str | None) -> None:
        """记下 `ts_ms` 这一轮的上下文句（没有为 None）。不抛异常。"""
        if self._kv is None:
            return
        try:
            if not self._ready(self._kv):
                return
            self._kv.kv_set(CONTEXT_KEY, _payload(ts_ms, line), ts_ms)
        except Exception as exc:  # 附注写不成不许影响出块
            if not self._failing:
                _log.warning("sentinel_context_note_failed", ts_ms=ts_ms,
                             error=type(exc).__name__, detail=str(exc))  # fmt: skip
            self._failing = True
            return
        if self._failing:
            _log.info("sentinel_context_note_recovered", ts_ms=ts_ms)
        self._failing = False
