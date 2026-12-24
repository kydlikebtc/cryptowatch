"""一轮扫描之后采集器的状态：吞掉的零散错误、数据源健康（供 `squeeze.scan` 组块）。"""

from __future__ import annotations

from typing import Final

from common.logging import get_logger
from contract import DataHealth
from squeeze.domain import ExchangeCollector

_log = get_logger(__name__)
_MAX_ERROR_CHARS: Final = 200
_MAX_COLLECTOR_ERRORS: Final = 20  # 每所并入 run.errors 的采集器错误条数上限，其余只留在日志里


def describe_error(exc: BaseException) -> str:
    """异常的简短描述，供 `run.errors` 与数据源健康使用。"""
    return f"{type(exc).__name__}: {exc}"[:_MAX_ERROR_CHARS]


def drain_errors(collector: ExchangeCollector) -> tuple[str, ...]:
    """取走采集器本轮吞掉的单标的 / 单子项失败摘要（协议之外的 `pop_errors()`，没有就跳过）。"""
    pop = getattr(collector, "pop_errors", None)
    if pop is None:
        return ()
    try:
        raw = tuple(str(item)[:_MAX_ERROR_CHARS] for item in pop())
    except Exception:
        _log.exception("pop_errors_failed", exchange=collector.name)
        return ()
    if len(raw) <= _MAX_COLLECTOR_ERRORS:
        return raw
    rest = len(raw) - _MAX_COLLECTOR_ERRORS
    _log.warning(
        "collector_errors_truncated",
        exchange=collector.name,
        total=len(raw),
        kept=_MAX_COLLECTOR_ERRORS,
    )
    return (
        *raw[:_MAX_COLLECTOR_ERRORS],
        f"{collector.name}: 另有 {rest} 条采集错误未列出（见日志）",
    )


def source_health(collector: ExchangeCollector, failure: str | None) -> DataHealth:
    """采集器自报的健康，叠加本轮结果：该所整体失败时不管自报如何都判为不可用。

    采集器按「请求」统计，看不到 HTTP 之外的失败（响应结构变了、整所超时），
    一轮只失败一两个关键请求时也还没到它的连续失败阈值——但对用户来说这一所本轮就是没数据。

    Args:
        failure: 该所本轮整体失败的原因；没有整体失败为 None。
    """
    try:
        h = collector.health()
    except Exception as exc:
        _log.exception("health_failed", exchange=collector.name)
        return DataHealth(
            source=collector.name,
            ok=False,
            last_ok_ms=None,
            latency_ms=None,
            error=describe_error(exc),
        )
    if failure is not None and h.ok:
        _log.warning("health_overridden", source=h.source, failure=failure)
    ok = h.ok and failure is None
    error = None if ok else (failure or h.error)
    return DataHealth(
        source=h.source, ok=ok, last_ok_ms=h.last_ok_ms, latency_ms=h.latency_ms, error=error
    )
