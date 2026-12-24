"""回放（规格 4.4）：用夹具目录里的信封生成并发布，不连交易所。

夹具目录需要有 `squeeze.envelope.json` 与 `core.envelope.json`（即 `tests/fixtures/contract/`）。
默认把夹具里的所有时间戳整体平移到「现在」，这样前端不会把回放数据判成过期；
`keep_times=True` 时只更新信封的 `generated_ms`。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

from common.logging import get_logger
from contract import BLOCK_SPECS, BlockEnvelope, ContractError, build_envelope, parse_envelope

_log = get_logger(__name__)

FIXTURE_BLOCKS: Final = ("squeeze", "core")
# 表示「时刻」的键；duration_ms / latency_ms 是时长，不平移。
_TIMESTAMP_KEYS: Final = frozenset(
    {
        "started_ms", "finished_ms", "updated_ms", "triggered_ms", "filled_ms", "last_ok_ms",
        "stage_entered_ms",
    }
)  # fmt: skip


class ReplayError(Exception):
    """夹具缺失或不符合契约。"""


def load_fixture_envelopes(fixtures_dir: Path) -> tuple[BlockEnvelope[Any], ...]:
    """读取并完整校验（模型 + content_hash）夹具信封。

    Raises:
        ReplayError: 文件读不到或校验不过。
    """
    envelopes: list[BlockEnvelope[Any]] = []
    for block in FIXTURE_BLOCKS:
        path = fixtures_dir / f"{block}.envelope.json"
        try:
            envelopes.append(parse_envelope(block, path.read_bytes()))
        except OSError as exc:
            _log.error("replay_fixture_unreadable", path=str(path), error=str(exc))
            raise ReplayError(f"读不到夹具 {path}: {exc}") from exc
        except ContractError as exc:
            _log.error("replay_fixture_invalid", path=str(path), error=str(exc))
            raise ReplayError(f"夹具 {path} 不符合契约: {exc}") from exc
    return tuple(envelopes)


def _shift(value: Any, delta_ms: int) -> Any:
    """返回把所有时刻键平移 `delta_ms` 后的新结构（不改入参）。"""
    if isinstance(value, dict):
        return {
            key: item + delta_ms
            if key in _TIMESTAMP_KEYS and isinstance(item, int)
            else _shift(item, delta_ms)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_shift(item, delta_ms) for item in value]
    return value


def restamp(
    envelope: BlockEnvelope[Any], *, now_ms: int, keep_times: bool = False
) -> BlockEnvelope[Any]:
    """用当前时刻重建信封（重算 content_hash）；默认把 payload 内的时刻一并平移。"""
    payload = envelope.payload
    if not keep_times:
        shifted = _shift(
            payload.model_dump(mode="json", by_alias=True), now_ms - envelope.generated_ms
        )
        payload = BLOCK_SPECS[envelope.block].payload_type.model_validate(shifted)
    return build_envelope(
        envelope.block, payload, generated_ms=now_ms, cadence_s=envelope.cadence_s
    )
