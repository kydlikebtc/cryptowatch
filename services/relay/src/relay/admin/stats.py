"""数据健康：每个块的新旧、数据源、SSE 连接数、写入口计数、用户端请求统计、归档体量。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from contract import BLOCK_SPECS
from relay.admin.archivestats import ArchiveStats
from relay.admin.facts import SCHEMA_KEY, FactsCache
from relay.blocks import StoredBlock
from relay.runtime import Runtime

__all__ = ["LoopCounters", "health_view", "read_loop_counters"]

_MS: Final = 1000


@dataclass(frozen=True, slots=True)
class LoopCounters:
    """只能在事件循环线程里读的计数（广播器与写入口计数都由那个线程改）。"""

    streams: int
    accepted: Mapping[str, int]
    rejected: Mapping[tuple[int, str], int]


def read_loop_counters(runtime: Runtime) -> LoopCounters:
    return LoopCounters(
        streams=runtime.broadcaster.subscriber_count,
        accepted=dict(runtime.ingest_stats.accepted),
        rejected=dict(runtime.ingest_stats.rejected),
    )


def _missing_row(name: str) -> dict[str, Any]:
    spec = BLOCK_SPECS[name]
    return {
        "name": name,
        "present": False,
        "schema_version": spec.schema_version,
        "generated_ms": None,
        "received_ms": None,
        "cadence_s": spec.default_cadence_s,
        "age_ms": None,
        "lag_ratio": None,
        "content_hash": None,
        "bytes": None,
    }


def _block_row(block: StoredBlock, facts: FactsCache, now_ms: int) -> dict[str, Any]:
    found = facts.get(block)
    cadence_s = found.cadence_s or BLOCK_SPECS[block.name].default_cadence_s
    age_ms = now_ms - block.generated_ms
    return {
        "name": block.name,
        "present": True,
        "schema_version": found.version_of(SCHEMA_KEY),
        "generated_ms": block.generated_ms,
        "received_ms": block.received_ms,
        "cadence_s": cadence_s,
        "age_ms": age_ms,
        "lag_ratio": round(age_ms / (cadence_s * _MS), 2),
        "content_hash": block.content_hash,
        "bytes": len(block.body),
    }


def _source_rows(blocks: Mapping[str, StoredBlock], facts: FactsCache) -> list[dict[str, Any]]:
    return [
        {"block": name, **source}
        for name in BLOCK_SPECS
        if name in blocks
        for source in facts.get(blocks[name]).sources
    ]


def _requests(runtime: Runtime, now_ms: int) -> dict[str, Any]:
    summary = runtime.request_stats.summary(now_ms)
    return {
        "window_min": summary.window_min,
        "since_ms": summary.since_ms,
        "rows": [
            {"route": row.route, "status": row.status, "count": row.count} for row in summary.rows
        ],
    }


def health_view(
    runtime: Runtime, facts: FactsCache, archive: ArchiveStats, counters: LoopCounters
) -> dict[str, Any]:
    """`received_ms` 对重启时从磁盘恢复的块来说是重启时刻，不是当初收到的时刻。"""
    now_ms = runtime.clock.now_ms()
    blocks = {block.name: block for block in runtime.blocks.snapshot()}
    rows = [
        _block_row(blocks[name], facts, now_ms) if name in blocks else _missing_row(name)
        for name in BLOCK_SPECS
    ]
    return {
        "now_ms": now_ms,
        "blocks": rows,
        "sources": _source_rows(blocks, facts),
        "sse": {"streams": counters.streams, "max_streams": runtime.settings.sse_max_subscribers},
        "ingest": {
            "accepted": [
                {"block": name, "count": count} for name, count in sorted(counters.accepted.items())
            ],
            "rejected": [
                {"status": status, "error": error, "count": count}
                for (status, error), count in sorted(counters.rejected.items())
            ],
        },
        "requests": _requests(runtime, now_ms),
        "archive": archive.to_json(),
    }
