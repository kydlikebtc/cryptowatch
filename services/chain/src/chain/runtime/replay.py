"""回放：把契约样例夹具里链上服务的各块直接发给中继，不连任何数据源（前端联调与 e2e 用）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

from chain.runtime.outbox import PublisherLike
from chain.runtime.tuning import HOUR_MS, S_MS, floor_to
from common.clock import Clock
from common.logging import get_logger
from contract import (
    BLOCK_SPECS,
    BlockEnvelope,
    ContractError,
    build_envelope,
    parse_envelope,
    sentinel_event_id,
)

__all__ = ["REPLAY_BLOCKS", "ReplayError", "load_fixtures", "replay", "restamp"]

_log = get_logger(__name__)

REPLAY_BLOCKS: Final = (
    "hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels",
    "chain_sentinel_stats",
)  # fmt: skip
_MOMENTS: Final = frozenset(
    {"ts_ms", "end_ms", "as_of_ms", "last_ok_ms", "since_ms", "time_ms", "last_try_ms"}
)
"""表示时刻的键：整体平移。`latency_ms` 是时长，不动。"""
_HOURS: Final = frozenset({"first_ms", "status_since_ms"})
"""落在整点上的时刻：只按整小时平移。"""
_EVENT_KEYS: Final = frozenset({"id", "dedup_key", "ts_ms"})
_BATCH_KEYS: Final = frozenset({"id", "side", "first_ms"})
_VIEW_KEYS: Final = frozenset({"col_ms", "start_ms", "candles"})


class ReplayError(Exception):
    """夹具缺失或不符合契约。"""


def load_fixtures(fixtures_dir: Path) -> tuple[BlockEnvelope[Any], ...]:
    """读取并完整校验 `REPLAY_BLOCKS` 各块的样例信封。

    Raises:
        ReplayError: 文件读不到或校验不过。
    """
    envelopes: list[BlockEnvelope[Any]] = []
    for block in REPLAY_BLOCKS:
        path = fixtures_dir / f"{block}.envelope.json"
        try:
            envelopes.append(parse_envelope(block, path.read_bytes()))
        except OSError as exc:
            raise ReplayError(f"读不到夹具 {path}: {exc}") from exc
        except ContractError as exc:
            raise ReplayError(f"夹具 {path} 不符合契约: {exc}") from exc
    return tuple(envelopes)


def _shift_view(view: dict[str, Any], delta_ms: int) -> dict[str, Any]:
    """全景图的一个视图：列的起点与 K 线（含未收盘的那一根）按列宽的整数倍平移，否则对不齐网格。"""
    step = floor_to(delta_ms, view["col_ms"])
    live = view["live_candle"]
    return {
        **{key: _shift(item, delta_ms) for key, item in view.items()},
        "start_ms": view["start_ms"] + step,
        "candles": [[candle[0] + step, *candle[1:]] for candle in view["candles"]],
        "live_candle": None if live is None else [live[0] + step, *live[1:]],
    }


def _shift_dict(value: dict[str, Any], delta_ms: int) -> dict[str, Any]:
    if value.keys() >= _VIEW_KEYS:
        return _shift_view(value, delta_ms)
    out: dict[str, Any] = {}
    for key, item in value.items():
        if key in _MOMENTS and isinstance(item, int):
            out[key] = item + delta_ms
        elif key in _HOURS and isinstance(item, int):
            out[key] = item + floor_to(delta_ms, HOUR_MS)
        else:
            out[key] = _shift(item, delta_ms)
    if out.keys() >= _EVENT_KEYS:
        out["id"] = sentinel_event_id(out["dedup_key"], out["ts_ms"])
    elif out.keys() >= _BATCH_KEYS:
        venue = str(out["id"]).split(":", 1)[0]
        out["id"] = f"{venue}:{out['side']}:{out['first_ms']}"
    return out


def _shift(value: Any, delta_ms: int) -> Any:
    """返回平移后的新结构；带时刻的 id 一并重算，事件重新按契约要求的顺序排好。"""
    if isinstance(value, dict):
        return _shift_dict(value, delta_ms)
    if isinstance(value, list):
        items = [_shift(item, delta_ms) for item in value]
        if items and all(isinstance(i, dict) and i.keys() >= _EVENT_KEYS for i in items):
            items = sorted(items, key=lambda event: (-event["ts_ms"], event["id"]))
        return items
    return value


def restamp(
    envelope: BlockEnvelope[Any], *, now_ms: int, keep_times: bool = False
) -> BlockEnvelope[Any]:
    """用给定时刻重建信封（重算摘要）；默认把 payload 里的时刻一并平移。"""
    payload = envelope.payload
    if not keep_times:
        shifted = _shift(payload.model_dump(mode="json"), now_ms - envelope.generated_ms)
        payload = BLOCK_SPECS[envelope.block].payload_type.model_validate(shifted)
    return build_envelope(
        envelope.block, payload, generated_ms=now_ms, cadence_s=envelope.cadence_s
    )


async def replay(
    fixtures_dir: Path,
    publisher: PublisherLike,
    clock: Clock,
    *,
    age_s: int = 0,
    keep_times: bool = False,
) -> bool:
    """发布 `REPLAY_BLOCKS` 各块，全部成功返回 True。

    Args:
        age_s: 把生成时刻设为多少秒之前（构造「数据延迟」）。
        keep_times: 不平移样例里的时刻，只更新信封的 `generated_ms`。

    Raises:
        ReplayError: 夹具读不到或不符合契约（此时什么都不发）。
    """
    envelopes = load_fixtures(fixtures_dir)
    now_ms = clock.now_ms() - age_s * S_MS
    fresh = [restamp(e, now_ms=now_ms, keep_times=keep_times) for e in envelopes]
    failed = [e.block for e in fresh if not await publisher.publish(e)]
    _log.info(
        "replay_done", fixtures=str(fixtures_dir), blocks=[e.block for e in fresh], failed=failed,
        age_s=age_s, keep_times=keep_times,
    )  # fmt: skip
    return not failed
