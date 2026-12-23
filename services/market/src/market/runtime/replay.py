"""回放：用 `tests/fixtures/contract/` 的样例直接发布九个块与一串实时价，不连交易所。

九个块 = P1 六个 + P2 三个（range / pivots / sentinels）。

前端联调与 e2e 用。默认把样例里的时刻整体平移到「现在」（前端不会判成过期）；
`age_s` 把生成时刻与价格时刻再倒退若干秒，用来构造「数据延迟 / 价格延迟」。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from common.clock import Clock
from common.logging import get_logger
from contract import (
    BLOCK_SPECS,
    BlockEnvelope,
    ContractError,
    PriceTick,
    build_envelope,
    parse_envelope,
    sentinel_event_id,
)
from market.runtime.tuning import DAY_MS
from publish import Publisher

__all__ = [
    "PRICE_FIXTURE",
    "REPLAY_BLOCKS",
    "ReplayError",
    "ReplayPlan",
    "load_fixture_envelopes",
    "load_fixture_price",
    "price_path",
    "replay",
    "restamp",
]

_log = get_logger(__name__)

REPLAY_BLOCKS: Final = (
    "market", "derivatives", "structure", "options", "ladder", "macro",
    "range", "pivots", "sentinels",
)  # fmt: skip
"""回放的块：P1 的六个加 P2 的三个（顺序同 `contract.samples` 的 TERMINAL_BLOCKS + P2_BLOCKS）。"""
PRICE_FIXTURE: Final = "price.tick.json"
# 表示「时刻」的键；latency_ms 是时长，不平移。后一行是 P2 三个块与梯度图 1.1 的时刻键。
_TIMESTAMP_KEYS: Final = frozenset(
    {
        "ts_ms", "as_of_ms", "last_ok_ms",
        "start_ms", "end_ms", "brk_ms", "extreme_ms", "confirmed_ms", "ms", "time_ms",
    }
)  # fmt: skip
# 哨兵事件的 id 由 dedup_key 与 ts_ms 算出：时刻平移后必须重算，否则过不了契约校验。
_EVENT_KEYS: Final = frozenset({"id", "dedup_key", "ts_ms"})
# 周期起点必须留在 UTC 零点上：只按整天平移。
_DAY_ALIGNED_KEYS: Final = frozenset({"period_start_ms"})
# 价格序列的形状（单位：步长的倍数）：小幅来回，前端能看到现价行在动。
_PRICE_WAVE: Final = (0, 1, 2, 1, 0, -1, -2, -1)
_BPS: Final = 10_000
_MS_PER_S: Final = 1000
Sleep = Callable[[float], Awaitable[None]]


class ReplayError(Exception):
    """夹具缺失或不符合契约。"""


@dataclass(frozen=True, slots=True)
class ReplayPlan:
    """回放参数。

    Attributes:
        age_s: 把生成时刻 / 价格时刻设为多少秒之前。
        keep_times: 不平移样例 payload 里的时刻（只更新信封的 `generated_ms`）。
        prices: 推多少条实时价；0 表示不推。
        price_interval_s: 相邻两条价格的间隔（不低于中继的每秒一次）。
        price_step_bps: 价格序列的步长，基点。
    """

    age_s: int = 0
    keep_times: bool = False
    prices: int = 5
    price_interval_s: float = 1.0
    price_step_bps: float = 1.0


def load_fixture_envelopes(fixtures_dir: Path) -> tuple[BlockEnvelope[Any], ...]:
    """读取并完整校验（模型 + content_hash）`REPLAY_BLOCKS` 各块的样例信封。

    Raises:
        ReplayError: 文件读不到或校验不过。
    """
    envelopes: list[BlockEnvelope[Any]] = []
    for block in REPLAY_BLOCKS:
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


def load_fixture_price(fixtures_dir: Path) -> PriceTick:
    """读取实时价样例。

    Raises:
        ReplayError: 文件读不到或不符合 `PriceTick`。
    """
    path = fixtures_dir / PRICE_FIXTURE
    try:
        return PriceTick.model_validate_json(path.read_bytes())
    except OSError as exc:
        _log.error("replay_fixture_unreadable", path=str(path), error=str(exc))
        raise ReplayError(f"读不到夹具 {path}: {exc}") from exc
    except ValidationError as exc:
        _log.error("replay_fixture_invalid", path=str(path), errors=exc.error_count())
        raise ReplayError(f"夹具 {path} 不符合 PriceTick") from exc


def _is_event(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.keys() >= _EVENT_KEYS
        and isinstance(value["dedup_key"], str)
        and isinstance(value["ts_ms"], int)
    )


def _shift(value: Any, delta_ms: int) -> Any:
    """返回把所有时刻键平移后的新结构（不改入参）。

    哨兵事件平移后重算 `id`；一串事件再按契约要求的顺序（`ts_ms` 降序、同刻 `id` 升序）排好。
    """
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key in _TIMESTAMP_KEYS and isinstance(item, int):
                out[key] = item + delta_ms
            elif key in _DAY_ALIGNED_KEYS and isinstance(item, int):
                out[key] = item + delta_ms // DAY_MS * DAY_MS
            else:
                out[key] = _shift(item, delta_ms)
        if _is_event(out):
            out["id"] = sentinel_event_id(out["dedup_key"], out["ts_ms"])
        return out
    if isinstance(value, list):
        items = [_shift(item, delta_ms) for item in value]
        if items and all(_is_event(item) for item in items):
            items.sort(key=lambda event: (-event["ts_ms"], event["id"]))
        return items
    return value


def restamp(
    envelope: BlockEnvelope[Any], *, now_ms: int, keep_times: bool = False
) -> BlockEnvelope[Any]:
    """用给定时刻重建信封（重算 content_hash）；默认把 payload 内的时刻一并平移。"""
    payload = envelope.payload
    if not keep_times:
        shifted = _shift(
            payload.model_dump(mode="json", by_alias=True), now_ms - envelope.generated_ms
        )
        payload = BLOCK_SPECS[envelope.block].payload_type.model_validate(shifted)
    return build_envelope(
        envelope.block, payload, generated_ms=now_ms, cadence_s=envelope.cadence_s
    )


def price_path(base: float, count: int, step_bps: float) -> tuple[float, ...]:
    """围绕 `base` 小幅来回的 `count` 个价格（确定性的，e2e 可断言）。"""
    return tuple(
        round(base * (1 + _PRICE_WAVE[i % len(_PRICE_WAVE)] * step_bps / _BPS), 2)
        for i in range(count)
    )


async def replay(
    fixtures_dir: Path,
    publisher: Publisher,
    clock: Clock,
    plan: ReplayPlan,
    *,
    sleep: Sleep = asyncio.sleep,
) -> bool:
    """发布 `REPLAY_BLOCKS` 各块，再推一串价格；全部成功返回 True。

    Raises:
        ReplayError: 夹具读不到或不符合契约（此时什么都不发）。
    """
    envelopes = load_fixture_envelopes(fixtures_dir)
    seed = load_fixture_price(fixtures_dir) if plan.prices > 0 else None
    age_ms = plan.age_s * _MS_PER_S
    now_ms = clock.now_ms() - age_ms
    fresh = [restamp(e, now_ms=now_ms, keep_times=plan.keep_times) for e in envelopes]
    blocks_ok = await publisher.publish_all(fresh)
    pushed = 0
    if seed is not None:
        for index, price in enumerate(price_path(seed.price, plan.prices, plan.price_step_bps)):
            if index:
                await sleep(plan.price_interval_s)
            tick = PriceTick(symbol=seed.symbol, price=price, ts_ms=clock.now_ms() - age_ms)
            pushed += await publisher.publish_price(tick)
    prices_ok = pushed == plan.prices
    _log.info(
        "replay_done",
        fixtures=str(fixtures_dir),
        blocks=[e.block for e in fresh],
        age_s=plan.age_s,
        keep_times=plan.keep_times,
        blocks_published=blocks_ok,
        prices=plan.prices,
        prices_pushed=pushed,
    )
    return blocks_ok and prices_ok
