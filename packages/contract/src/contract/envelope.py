"""信封：规范 JSON、content_hash、构建与解析的**唯一实现**（规格 2.1）。

发布器用 `build_envelope` + `dump_envelope`；中继用 `parse_envelope`（校验模型并重算哈希）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Any, Final, cast

from pydantic import BaseModel, Field, ValidationError

from common.logging import get_logger
from contract.base import FrozenModel, Ms
from contract.cex_positions import CexPositionsBlock
from contract.core import CoreBlock
from contract.derivatives import DerivativesBlock
from contract.errors import (
    ContentHashMismatchError,
    ContractError,
    EnvelopeValidationError,
    UnknownBlockError,
)
from contract.hl_positions import HlPositionsBlock
from contract.ladder import LadderBlock
from contract.liq_est import LiqEstBlock
from contract.macro import MacroBlock
from contract.market import MarketBlock
from contract.options import OptionsBlock
from contract.panorama import PanoramaBlock
from contract.pivots import PivotsBlock
from contract.range import RangeBlock
from contract.score import ScoreBlock
from contract.sentinel_stats import SentinelStatsBlock
from contract.sentinels import SentinelsBlock
from contract.squeeze import SqueezeBlock
from contract.structure import StructureBlock

_log = get_logger(__name__)

type JsonValue = Mapping[str, "JsonValue"] | Sequence["JsonValue"] | str | int | float | bool | None
type RawEnvelope = bytes | str | Mapping[str, Any]

_MAX_ERRORS_SHOWN: Final = 5


class BlockEnvelope[PayloadT: BaseModel](FrozenModel):
    """所有块共用的信封。"""

    block: str = Field(min_length=1, description='块名，见 BLOCK_SPECS，如 "squeeze"')
    schema_version: str = Field(min_length=1, description='如 "squeeze-1.0"')
    generated_ms: Ms = Field(description="计算节点生成时刻")
    cadence_s: Annotated[int, Field(gt=0)] = Field(description="预期更新间隔，秒")
    content_hash: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="sha256(payload 的规范 JSON)，用作 ETag"
    )
    payload: PayloadT


@dataclass(frozen=True, slots=True)
class BlockSpec:
    """一个块的注册信息。

    `default_cadence_s` 是规格给的预期更新间隔；信封里实际的 `cadence_s` 仍由发布方传入
    （各服务的 `*_INTERVAL_S` 配置），两者通常相等。
    """

    name: str
    schema_version: str
    payload_type: type[BaseModel]
    envelope_type: type[BlockEnvelope[Any]]
    default_cadence_s: int


def _specs(*specs: BlockSpec) -> Mapping[str, BlockSpec]:
    return MappingProxyType({spec.name: spec for spec in specs})


BLOCK_SPECS: Final[Mapping[str, BlockSpec]] = _specs(
    BlockSpec("squeeze", "squeeze-1.1", SqueezeBlock, BlockEnvelope[SqueezeBlock], 600),
    BlockSpec("core", "core-1.0", CoreBlock, BlockEnvelope[CoreBlock], 600),
    BlockSpec("market", "market-1.0", MarketBlock, BlockEnvelope[MarketBlock], 60),
    BlockSpec(
        "derivatives", "derivatives-1.1", DerivativesBlock, BlockEnvelope[DerivativesBlock], 60
    ),
    BlockSpec("structure", "structure-1.0", StructureBlock, BlockEnvelope[StructureBlock], 60),
    BlockSpec("options", "options-1.0", OptionsBlock, BlockEnvelope[OptionsBlock], 300),
    BlockSpec("ladder", "ladder-1.2", LadderBlock, BlockEnvelope[LadderBlock], 60),
    BlockSpec("macro", "macro-1.1", MacroBlock, BlockEnvelope[MacroBlock], 3600),
    BlockSpec("range", "range-1.0", RangeBlock, BlockEnvelope[RangeBlock], 60),
    BlockSpec("pivots", "pivots-1.1", PivotsBlock, BlockEnvelope[PivotsBlock], 900),
    BlockSpec("sentinels", "sentinels-1.1", SentinelsBlock, BlockEnvelope[SentinelsBlock], 60),
    BlockSpec(
        "hl_positions", "hl_positions-1.0", HlPositionsBlock, BlockEnvelope[HlPositionsBlock], 60
    ),
    BlockSpec(
        "cex_positions", "cex_positions-1.0", CexPositionsBlock,
        BlockEnvelope[CexPositionsBlock], 300,
    ),
    BlockSpec("liq_est", "liq_est-1.0", LiqEstBlock, BlockEnvelope[LiqEstBlock], 300),
    BlockSpec("panorama", "panorama-1.0", PanoramaBlock, BlockEnvelope[PanoramaBlock], 60),
    # 下面两块的 payload 复用既有模型：与 market 服务的 ladder / sentinels 块各发各的，由前端合并。
    BlockSpec("chain_ladder", "chain_ladder-1.1", LadderBlock, BlockEnvelope[LadderBlock], 60),
    BlockSpec(
        "chain_sentinels", "chain_sentinels-1.1", SentinelsBlock, BlockEnvelope[SentinelsBlock], 60
    ),
    BlockSpec("score", "score-1.0", ScoreBlock, BlockEnvelope[ScoreBlock], 3600),
    BlockSpec(
        "sentinel_stats",
        "sentinel_stats-1.0",
        SentinelStatsBlock,
        BlockEnvelope[SentinelStatsBlock],
        900,
    ),
    # 链上哨兵的事后表现由 chain 服务发布：同一个块由两个进程发会互相覆盖，所以单独成块。
    BlockSpec(
        "chain_sentinel_stats",
        "chain_sentinel_stats-1.0",
        SentinelStatsBlock,
        BlockEnvelope[SentinelStatsBlock],
        900,
    ),
)  # fmt: skip


def _spec(block: str) -> BlockSpec:
    spec = BLOCK_SPECS.get(block)
    if spec is None:
        raise UnknownBlockError(block, tuple(BLOCK_SPECS))
    return spec


def canonical_json(value: BaseModel | JsonValue) -> str:
    """规范 JSON：键排序、无空白、保留非 ASCII；模型按 JSON 模式与别名导出。

    Raises:
        ContractError: 含 NaN / Infinity 或不可序列化的值。
    """
    data = value.model_dump(mode="json", by_alias=True) if isinstance(value, BaseModel) else value
    try:
        return json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise ContractError(f"无法生成规范 JSON: {exc}") from exc


def content_hash(payload: BaseModel | JsonValue) -> str:
    """payload 规范 JSON 的 SHA-256（UTF-8 编码），小写十六进制。"""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def build_envelope[PayloadT: BaseModel](
    block: str, payload: PayloadT, *, generated_ms: int, cadence_s: int
) -> BlockEnvelope[PayloadT]:
    """用注册表里的 schema_version 与重算的 content_hash 组装信封。

    Raises:
        UnknownBlockError: 块名未注册。
        ContractError: payload 类型与块不匹配。
        pydantic.ValidationError: generated_ms / cadence_s 非法。
    """
    spec = _spec(block)
    if not isinstance(payload, spec.payload_type):
        raise ContractError(
            f"块 {block!r} 的 payload 应为 {spec.payload_type.__name__}，"
            f"实际为 {type(payload).__name__}"
        )
    envelope = spec.envelope_type(
        block=block,
        schema_version=spec.schema_version,
        generated_ms=generated_ms,
        cadence_s=cadence_s,
        content_hash=content_hash(payload),
        payload=payload,
    )
    return cast("BlockEnvelope[PayloadT]", envelope)


def verify_content_hash(envelope: BlockEnvelope[Any]) -> bool:
    """信封的 content_hash 是否等于按 payload 重算的值。"""
    return bool(envelope.content_hash == content_hash(envelope.payload))


def dump_envelope(envelope: BlockEnvelope[Any]) -> bytes:
    """信封的线上表示：整个信封的规范 JSON，UTF-8 字节。"""
    return canonical_json(envelope).encode("utf-8")


def _load(spec: BlockSpec, raw: RawEnvelope) -> Mapping[str, Any]:
    if isinstance(raw, Mapping):
        return raw
    try:
        data = json.loads(raw)
    except ValueError as exc:  # JSONDecodeError 与 UnicodeDecodeError 都是 ValueError
        _log.warning("envelope_not_json", block=spec.name, error=str(exc))
        raise EnvelopeValidationError(f"块 {spec.name!r} 的信封不是合法 JSON: {exc}") from exc
    if not isinstance(data, dict):
        _log.warning("envelope_not_object", block=spec.name, json_type=type(data).__name__)
        raise EnvelopeValidationError(f"块 {spec.name!r} 的信封必须是 JSON 对象")
    return data


def _check_identity(spec: BlockSpec, data: Mapping[str, Any]) -> None:
    """先核对块名与版本，再做完整校验：发错块时报错信息才看得懂。"""
    for field_name, expected in (("block", spec.name), ("schema_version", spec.schema_version)):
        actual = data.get(field_name)
        if actual != expected:
            _log.warning("envelope_mismatch", field=field_name, expected=expected, actual=actual)
            raise EnvelopeValidationError(
                f"信封的 {field_name} 应为 {expected!r}，实际为 {actual!r}"
            )


def _validate(spec: BlockSpec, data: Mapping[str, Any]) -> BlockEnvelope[Any]:
    try:
        return spec.envelope_type.model_validate(data)
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        shown = errors[:_MAX_ERRORS_SHOWN]
        _log.warning("envelope_invalid", block=spec.name, error_count=len(errors), errors=shown)
        raise EnvelopeValidationError(
            f"块 {spec.name!r} 的信封不符合契约（共 {len(errors)} 处）: {'; '.join(shown)}"
        ) from exc


def parse_envelope(block: str, raw: RawEnvelope) -> BlockEnvelope[Any]:
    """解析并完整校验一个信封：块名、schema_version、模型、content_hash。

    版本必须与本包注册的**完全一致**，不做跨版本兼容：哪怕新版 payload 模型能读旧版内容（如
    ladder-1.2 之于 1.1），旧版信封在这里也会被拒收。发送方与接收方要同时升级。

    Args:
        block: 期望的块名（中继取自 URL 路径）。
        raw: JSON 字节 / 字符串，或已解析的字典。

    Raises:
        UnknownBlockError: 块名未注册。
        EnvelopeValidationError: JSON 非法、字段不符合契约、块名或版本不一致。
        ContentHashMismatchError: content_hash 与重算值不一致。
    """
    spec = _spec(block)
    data = _load(spec, raw)
    _check_identity(spec, data)
    envelope = _validate(spec, data)
    expected_hash = content_hash(envelope.payload)
    if envelope.content_hash != expected_hash:
        _log.warning(
            "envelope_hash_mismatch",
            block=block,
            expected=expected_hash,
            actual=envelope.content_hash,
        )
        raise ContentHashMismatchError(block, expected_hash, envelope.content_hash)
    return envelope


def parse_squeeze_envelope(raw: RawEnvelope) -> BlockEnvelope[SqueezeBlock]:
    """`parse_envelope("squeeze", raw)` 的带类型版本。"""
    return cast("BlockEnvelope[SqueezeBlock]", parse_envelope("squeeze", raw))


def parse_core_envelope(raw: RawEnvelope) -> BlockEnvelope[CoreBlock]:
    """`parse_envelope("core", raw)` 的带类型版本。"""
    return cast("BlockEnvelope[CoreBlock]", parse_envelope("core", raw))
