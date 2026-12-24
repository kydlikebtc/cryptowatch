"""压测结果写成 Markdown 表格与 JSON。只有数字与机器规格，没有路径、主机名与密钥。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any, Final

from relay.loadtest.metrics import DeliveryStats, Latency
from relay.loadtest.runner import FetchStats, LevelResult, Report

__all__ = ["render_table", "to_json"]

_NONE: Final = "—"


def _num(value: float | None, unit: str = "") -> str:
    return _NONE if value is None else f"{value:,.10g}{unit}"


def _latency(found: Latency) -> str:
    if found.count == 0:
        return _NONE
    return " / ".join(_num(value) for value in (found.p50, found.p95, found.p99, found.max))


def _lost(stats: DeliveryStats) -> str:
    return f"{stats.lost:,} / {stats.expected:,}"


def _fetch(found: FetchStats | None, pick: Callable[[FetchStats], str]) -> str:
    return _NONE if found is None else pick(found)


_ROWS: Final[tuple[tuple[str, Callable[[LevelResult], str]], ...]] = (
    ("连上 / 目标", lambda r: f"{r.connected:,} / {r.target:,}"),
    ("没连上", lambda r: f"{r.refused:,}"),
    ("中途被断开", lambda r: f"{r.cut:,}"),
    ("加到这一级用时（秒）", lambda r: _num(r.connect_s)),
    ("实时价延迟 p50 / p95 / p99 / 最大（毫秒）", lambda r: _latency(r.price.latency)),
    ("实时价没收到 / 应收", lambda r: _lost(r.price)),
    ("块通知延迟 p50 / p95 / p99 / 最大（毫秒）", lambda r: _latency(r.blocks.latency)),
    ("块通知没收到 / 应收", lambda r: _lost(r.blocks)),
    ("普通接口延迟 p50 / p95 / p99 / 最大（毫秒）", lambda r: _latency(r.api)),
    (
        "取块延迟 p50 / p95 / p99 / 最大（毫秒）",
        lambda r: _fetch(r.fetch, lambda f: _latency(f.latency)),
    ),
    (
        "取块失败 / 成功",
        lambda r: _fetch(r.fetch, lambda f: f"{f.failed:,} / {f.latency.count:,}"),
    ),
    (
        "取块流量（MiB）",
        lambda r: _fetch(r.fetch, lambda f: _num(f.mib) + ("" if f.drained else "（没取完）")),
    ),
    ("中继内存（MiB，最大）", lambda r: _num(r.rss_mib)),
    ("中继 CPU（单核 = 100%，平均）", lambda r: _num(r.cpu_pct, "%")),
    ("压测端自身延迟 p99（毫秒）", lambda r: _num(r.generator_lag.p99)),
)


def _load(values: tuple[float, float, float]) -> str:
    return " ".join(f"{value:.1f}" for value in values)


def render_table(report: Report) -> str:
    env = report.environment
    header = ["", *(f"{level.target:,} 路" for level in report.levels)]
    lines = [
        f"环境：{env.system}，{env.cpus} 核，Python {env.python}；"
        f"系统负载（1 / 5 / 15 分钟）开始 {_load(env.load_before)}，结束 {_load(env.load_after)}",
        f"流量：实时价每秒一条；每 60 秒接连推 {report.blocks} 个块"
        f"（共 {report.block_bytes:,} 字节）；"
        f"每级保持 {_num(report.levels[0].hold_s if report.levels else None)} 秒；"
        f"空载内存 {_num(report.idle_rss_mib)} MiB",
        "",
        "| " + " | ".join(header) + " |",
        "|" + " --- |" * len(header),
        *(
            "| " + " | ".join([name, *(cell(level) for level in report.levels)]) + " |"
            for name, cell in _ROWS
        ),
        "",
        "被测中继的告警与错误日志："
        + ("、".join(f"{name}×{count}" for name, count in report.log_warnings) or "没有"),
    ]
    return "\n".join(lines)


def to_json(report: Report) -> dict[str, Any]:
    """`lost` 是算出来的，补进去，免得读的人再算一遍。"""
    body = asdict(report)
    for level, raw in zip(report.levels, body["levels"], strict=True):
        raw["price"]["lost"], raw["blocks"]["lost"] = level.price.lost, level.blocks.lost
    return body
