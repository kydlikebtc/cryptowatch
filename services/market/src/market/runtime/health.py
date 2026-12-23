"""把各采集器自报的健康与本轮运行时观察到的失败汇成 market 块的 `data_health`。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from common.logging import get_logger
from market.domain import SourceHealth
from market.runtime.sources import Sources

__all__ = ["gather_health"]

_log = get_logger(__name__)


def _own_health(item: object, fallback_source: str, error_chars: int) -> SourceHealth:
    """采集器自报的健康；`health()` 本身出错也算该数据源不可用。"""
    try:
        health = item.health()  # type: ignore[attr-defined]
    except Exception as exc:
        _log.exception("health_read_failed", source=fallback_source)
        reason = f"读取健康状态失败: {type(exc).__name__}"[:error_chars]
        return SourceHealth(source=fallback_source, ok=False, error=reason)
    return health if isinstance(health, SourceHealth) else SourceHealth(
        source=fallback_source, ok=False, error="health() 返回了非法类型"
    )  # fmt: skip


def gather_health(
    sources: Sources,
    round_errors: Mapping[str, str],
    extra: Sequence[SourceHealth] = (),
    *,
    error_chars: int = 200,
) -> tuple[SourceHealth, ...]:
    """全部数据源的健康，顺序稳定：REST → HL → 期权 → 宏观 → 成交流 → 价格流 → 强平流。

    Args:
        round_errors: 本轮采集中失败的场所 → 原因。采集器自报正常但本轮确实失败了
            （超时被取消、返回格式不对、落库失败），以本轮结果为准标成不可用。
        extra: 运行时自己产生的条目（如「价格流已退回 REST 轮询」）；与采集器自报的
            同名条目冲突时覆盖它。
    """
    merged: dict[str, SourceHealth] = {}
    rest_like: tuple[object | None, ...] = (
        *sources.rest,
        sources.hl,
        sources.options,
        sources.macro,
    )
    for item in rest_like:
        if item is None:
            continue
        venue = str(getattr(item, "venue", type(item).__name__))
        health = _own_health(item, f"{venue}.rest", error_chars)
        failure = round_errors.get(venue)
        if failure is not None and health.ok:
            health = replace(health, ok=False, error=failure[:error_chars])
        merged[health.source] = health
    streams: tuple[object | None, ...] = (
        *sources.trade_streams,
        sources.price_stream,
        *sources.liq_streams,
    )
    for stream in streams:
        if stream is None:
            continue
        venue = str(getattr(stream, "venue", type(stream).__name__))
        health = _own_health(stream, f"{venue}.ws", error_chars)
        merged[health.source] = health
    for item_health in extra:
        merged[item_health.source] = item_health
    return tuple(merged.values())
