"""发布器（规格 4.4）：把一轮扫描的块组装成信封；签名推送的实现在共享包 `publish`。

`Publisher` / `PublishConfig` 从 `publish` 原样再导出，行为不变：
`POST {RELAY_INGEST_URL}/ingest/blocks/{name}`，失败重试并记日志，不抛异常。
"""

from __future__ import annotations

from contract import BlockEnvelope, CoreBlock, SqueezeBlock, build_envelope
from publish import PublishConfig, Publisher, Sleep
from squeeze.scan import ScanResult

__all__ = ["PublishConfig", "Publisher", "Sleep", "build_core_envelope", "build_envelopes"]


def build_core_envelope(
    core: CoreBlock, *, generated_ms: int, cadence_s: int
) -> BlockEnvelope[CoreBlock]:
    """只有数据源状态可发时（一所都没采到）单独用它。"""
    return build_envelope("core", core, generated_ms=generated_ms, cadence_s=cadence_s)


def build_envelopes(
    result: ScanResult, *, generated_ms: int, cadence_s: int
) -> tuple[BlockEnvelope[SqueezeBlock], BlockEnvelope[CoreBlock]]:
    """把一轮扫描的两个 payload 组装成信封（哈希由契约包计算）。"""
    return (
        build_envelope("squeeze", result.squeeze, generated_ms=generated_ms, cadence_s=cadence_s),
        build_core_envelope(result.core, generated_ms=generated_ms, cadence_s=cadence_s),
    )
