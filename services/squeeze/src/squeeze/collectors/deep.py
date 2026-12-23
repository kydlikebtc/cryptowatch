"""深扫编排：受控并发、单项失败隔离、错误收集。两个交易所共用。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from common.logging import StructLogger, get_logger
from squeeze.collectors.errors import CollectorError
from squeeze.domain import DeepRow

__all__ = ["ErrorLog", "collect_parts", "describe", "guarded", "map_bounded", "scan_symbols"]

_log = get_logger(__name__)
_DETAIL_CHARS = 160


class ErrorLog:
    """一轮采集内的错误摘要，供引擎写进 `run.errors`；`pop()` 取走并清空。"""

    def __init__(self, *, limit: int) -> None:
        self._limit = limit
        self._items: tuple[str, ...] = ()
        self._dropped = 0

    @property
    def dropped(self) -> int:
        """自上次 `pop()` 以来因超过上限而丢弃的条数。"""
        return self._dropped

    def add(self, message: str) -> None:
        if len(self._items) >= self._limit:
            self._dropped += 1
            return
        self._items = (*self._items, message)

    def pop(self) -> tuple[str, ...]:
        items = self._items
        if self._dropped:
            _log.warning("error_log_truncated", kept=len(items), dropped=self._dropped)
        self._items = ()
        self._dropped = 0
        return items


def describe(exc: BaseException) -> str:
    """异常的简短描述：类型名 + 截断后的消息。"""
    return f"{type(exc).__name__} {str(exc)[:_DETAIL_CHARS]}".rstrip()


async def map_bounded[T, R](
    items: Sequence[T], fn: Callable[[T], Awaitable[R]], *, concurrency: int
) -> list[R]:
    """对每个元素并发执行 `fn`，同时在跑的不超过 `concurrency` 个；结果顺序与入参一致。"""
    if concurrency < 1:
        raise ValueError(f"concurrency 必须 ≥ 1: {concurrency}")
    semaphore = asyncio.Semaphore(concurrency)

    async def run(item: T) -> R:
        async with semaphore:
            return await fn(item)

    return list(await asyncio.gather(*(run(item) for item in items)))


async def guarded[T](
    awaitable: Awaitable[T], *, default: T, on_error: Callable[[CollectorError], None]
) -> T:
    """执行可选步骤：采集器可预期的错误换成 `default` 并回调，其余异常照常抛出。"""
    try:
        return await awaitable
    except CollectorError as exc:
        on_error(exc)
        return default


async def collect_parts(
    parts: Mapping[str, Awaitable[Any]],
) -> tuple[dict[str, Any], dict[str, CollectorError]]:
    """并发执行一个标的的各项子请求，互不影响。返回（成功项的值，失败项的错误）。"""
    failures: dict[str, CollectorError] = {}

    async def run(name: str, awaitable: Awaitable[Any]) -> tuple[str, Any, bool]:
        try:
            return name, await awaitable, True
        except CollectorError as exc:
            failures[name] = exc
            return name, None, False

    results = await asyncio.gather(*(run(name, aw) for name, aw in parts.items()))
    values = {name: value for name, value, ok in results if ok}
    return values, failures


async def scan_symbols(
    inst_ids: Sequence[str],
    scan_one: Callable[[str], Awaitable[tuple[DeepRow | None, Mapping[str, CollectorError]]]],
    *,
    exchange: str,
    concurrency: int,
    errors: ErrorLog,
    log: StructLogger,
) -> list[DeepRow]:
    """深扫一批标的：并发受控，单个标的失败只影响它自己。

    `scan_one` 返回（行或 None，各子项的错误）。行为 None 表示该标的全部子项失败，整行省略。
    """
    unique = tuple(dict.fromkeys(inst_ids))

    async def safe(inst_id: str) -> DeepRow | None:
        try:
            row, failures = await scan_one(inst_id)
        except Exception as exc:  # 兜底：任何意外都不能拖垮整轮。
            log.exception("deep_symbol_failed", inst_id=inst_id, reason="unexpected")
            errors.add(f"{exchange}:{inst_id}:unexpected:{describe(exc)}")
            return None
        if row is None:
            first = next(iter(failures.values()), None)
            reason = describe(first) if first is not None else "无数据"
            log.warning(
                "deep_symbol_failed", inst_id=inst_id, reason=reason, parts=sorted(failures)
            )
            errors.add(f"{exchange}:{inst_id}:all_parts_failed:{reason}")
            return None
        for part, failure in failures.items():
            log.warning("deep_part_failed", inst_id=inst_id, part=part, reason=describe(failure))
            errors.add(f"{exchange}:{inst_id}:{part}:{describe(failure)}")
        return row

    results = await map_bounded(unique, safe, concurrency=concurrency)
    rows = [row for row in results if row is not None]
    log.info(
        "deep_fetched",
        requested=len(unique),
        ok=len(rows),
        failed=len(unique) - len(rows),
        concurrency=concurrency,
    )
    return rows
