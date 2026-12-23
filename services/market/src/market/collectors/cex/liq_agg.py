"""强平事件 → 1 分钟多空强平额桶（`LiqBucket`）的聚合，纯函数，与场所和传输无关。

状态 `LiqAggState` 不可变，每个函数都是「旧状态 + 输入 → 新状态」，时间全部由调用方传入。
规则与成交聚合（`trade_agg`）一致，对应 `market.ports.LiqStream.buckets` 的约定：

- 按**强平成交时间**归桶；一分钟走完再过 `grace_ms` 才产出，没有强平的分钟也产出（金额为 0）。
- 桶只有在「整分钟连接在线、没有解码失败」时才 `complete=True`；断线期间与订阅后的第一个
  不完整分钟照常产出但 `complete=False`——那时的金额只是已知的下界，不许当成完整的 0。
- 已产出的分钟在 `revise_minutes` 内又来了迟到的强平、或事后才发现缺口，会**重发**一个
  `complete=False` 的修订桶（`Store.upsert_liq_buckets` 幂等，后写覆盖先写）；再早的只能丢弃并计数。
- 同一分钟内按 `event_id` 去重（同一条报文被重复送达时不重复计）。

强平流没有连续序号，缺口只能按「断线区间」判定。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from common.logging import get_logger
from market.collectors.cex.trade_agg import MINUTE_MS, minute_floor
from market.domain import Venue
from market.domain_p2 import LiqBucket

__all__ = [
    "LiqAggConfig",
    "LiqAggState",
    "LiqEvent",
    "LiqMeta",
    "LiqStats",
    "add",
    "drain",
    "init_state",
    "mark_gap",
    "set_offline",
    "set_online",
]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class LiqEvent:
    """归一化后的一条强平。

    Attributes:
        event_id: 同一分钟内唯一的标识（各所强平流都不带 id，由编解码器用报文字段拼出），去重用。
        ts_ms: 强平成交时间，UTC 毫秒。
        usd: 名义金额，美元，必须为正。
        long_side: True 表示**多头被强平**（强平单是卖单），False 表示空头被强平。
    """

    event_id: str
    ts_ms: int
    usd: float
    long_side: bool

    def __post_init__(self) -> None:
        if not self.usd > 0:
            raise ValueError(f"usd 必须为正: {self.usd}")


@dataclass(frozen=True, slots=True)
class LiqAggConfig:
    """聚合参数（自定基线，可按场所覆盖）。

    Attributes:
        grace_ms: 一分钟结束后再等多久才产出。币安的强平流按 1 秒快照推送，实录里
            成交时间到收到报文相隔约 1.1 秒，默认留 3 秒。
        revise_minutes: 已产出的分钟保留多少个，用于迟到强平 / 事后缺口的修订重发。
    """

    grace_ms: int = 3_000
    revise_minutes: int = 2

    def __post_init__(self) -> None:
        if self.grace_ms < 0 or self.revise_minutes < 0:
            raise ValueError(f"聚合参数不能为负: {self}")


@dataclass(frozen=True, slots=True)
class LiqMeta:
    """桶上的固定标注：场所、标的、该所的流是否只是下限估计。"""

    venue: Venue
    symbol: str
    lower_bound: bool


@dataclass(frozen=True, slots=True)
class LiqStats:
    """累计计数，供日志与测试观察。"""

    events: int = 0
    duplicates: int = 0
    late_dropped: int = 0
    revised: int = 0


@dataclass(frozen=True, slots=True)
class _Minute:
    """一分钟的累计。"""

    long_usd: float = 0.0
    short_usd: float = 0.0
    events: int = 0
    ids: frozenset[str] = frozenset()


_NO_MINUTES: Mapping[int, _Minute] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class LiqAggState:
    """聚合状态（不可变）。

    Attributes:
        first_open: 启动时刻所在的分钟；更早的强平不属于本次聚合。
        next_open: 下一个待产出的分钟。
        offline_from: 从这一刻起连接不在线；在线为 None。启动时即为启动时刻（还没订阅上）。
        minutes: 仍可修订的分钟的累计。
        flagged: 不完整的分钟。
        dirty: 已产出、需要修订重发的分钟。
    """

    first_open: int
    next_open: int
    offline_from: int | None
    minutes: Mapping[int, _Minute] = field(default_factory=lambda: _NO_MINUTES)
    flagged: frozenset[int] = frozenset()
    dirty: frozenset[int] = frozenset()
    stats: LiqStats = LiqStats()


def init_state(start_ms: int) -> LiqAggState:
    """从 `start_ms` 开始聚合；此刻尚未订阅，所以启动所在的分钟必然不完整。"""
    first_open = minute_floor(start_ms)
    return LiqAggState(first_open=first_open, next_open=first_open, offline_from=start_ms)


def _retained_from(state: LiqAggState, cfg: LiqAggConfig) -> int:
    """仍可修订的最早分钟：更早的累计已丢弃。"""
    return max(state.first_open, state.next_open - cfg.revise_minutes * MINUTE_MS)


def _mark(state: LiqAggState, from_ms: int, to_ms: int, cfg: LiqAggConfig) -> LiqAggState:
    """把 `[from_ms, to_ms]` 涉及的分钟标为不完整；已按完整产出过的排队重发。"""
    first = max(minute_floor(from_ms), _retained_from(state, cfg))
    span = range(first, minute_floor(to_ms) + 1, MINUTE_MS)
    fresh = frozenset(open_ms for open_ms in span if open_ms not in state.flagged)
    if not fresh:
        return state
    emitted = frozenset(open_ms for open_ms in fresh if open_ms < state.next_open)
    return replace(state, flagged=state.flagged | fresh, dirty=state.dirty | emitted)


def set_offline(state: LiqAggState, from_ms: int, cfg: LiqAggConfig) -> LiqAggState:
    """从 `from_ms`（最后一次确定收到报文的时刻）起数据不可信；重复调用保留最早的起点。

    `from_ms` 落在已产出的分钟里时，那些分钟排队修订重发；还没产出的在产出时再判定。
    """
    if state.offline_from is not None:
        return state
    marked = _mark(state, from_ms, state.next_open - 1, cfg)
    return replace(marked, offline_from=from_ms)


def set_online(state: LiqAggState, now_ms: int, cfg: LiqAggConfig) -> LiqAggState:
    """订阅确认：把断线区间 `[offline_from, now_ms]` 涉及的分钟标成不完整。"""
    if state.offline_from is None:
        return state
    marked = _mark(state, state.offline_from, now_ms, cfg)
    return replace(marked, offline_from=None)


def mark_gap(state: LiqAggState, from_ms: int, to_ms: int, cfg: LiqAggConfig) -> LiqAggState:
    """`[from_ms, to_ms]` 内可能丢了强平（报文解不出来等）：涉及的分钟一律不完整。"""
    return _mark(state, from_ms, to_ms, cfg)


def add(state: LiqAggState, event: LiqEvent, cfg: LiqAggConfig) -> LiqAggState:
    """计入一条强平：去重后归入它成交时间所在的分钟。"""
    open_ms = minute_floor(event.ts_ms)
    if open_ms < state.first_open:
        return state
    stats = state.stats
    if open_ms < _retained_from(state, cfg):
        _log.debug("liq_late_dropped", event_id=event.event_id, ts_ms=event.ts_ms)
        return replace(state, stats=replace(stats, late_dropped=stats.late_dropped + 1))
    minute = state.minutes.get(open_ms, _Minute())
    if event.event_id in minute.ids:
        return replace(state, stats=replace(stats, duplicates=stats.duplicates + 1))
    updated = _Minute(
        long_usd=minute.long_usd + (event.usd if event.long_side else 0.0),
        short_usd=minute.short_usd + (0.0 if event.long_side else event.usd),
        events=minute.events + 1,
        ids=minute.ids | {event.event_id},
    )
    late = frozenset({open_ms}) if open_ms < state.next_open else frozenset()
    return replace(
        state,
        minutes=MappingProxyType({**state.minutes, open_ms: updated}),
        flagged=state.flagged | late,
        dirty=state.dirty | late,
        stats=replace(stats, events=stats.events + 1),
    )


def drain(
    state: LiqAggState, now_ms: int, cfg: LiqAggConfig, meta: LiqMeta
) -> tuple[LiqAggState, tuple[LiqBucket, ...]]:
    """产出所有已走完（含宽限）的分钟，外加需要修订重发的已产出分钟；先修订、后新出，各按时间升序。"""
    next_open, flagged, closed = state.next_open, state.flagged, []
    while next_open + MINUTE_MS + cfg.grace_ms <= now_ms:
        if state.offline_from is not None and state.offline_from < next_open + MINUTE_MS:
            flagged = flagged | {next_open}
        closed.append(next_open)
        next_open += MINUTE_MS
    revising = sorted(state.dirty - frozenset(closed))
    buckets = tuple(_bucket(state, open_ms, flagged, meta) for open_ms in (*revising, *closed))
    if revising:
        _log.warning("liq_buckets_revised", venue=meta.venue, symbol=meta.symbol, open_ms=revising)
    stats = replace(state.stats, revised=state.stats.revised + len(revising))
    advanced = replace(state, next_open=next_open, flagged=flagged, dirty=frozenset(), stats=stats)
    return _prune(advanced, cfg), buckets


def _bucket(state: LiqAggState, open_ms: int, flagged: frozenset[int], meta: LiqMeta) -> LiqBucket:
    minute = state.minutes.get(open_ms, _Minute())
    return LiqBucket(
        venue=meta.venue,
        symbol=meta.symbol,
        open_ms=open_ms,
        long_usd=minute.long_usd,
        short_usd=minute.short_usd,
        events=minute.events,
        complete=open_ms not in flagged,
        lower_bound=meta.lower_bound,
    )


def _prune(state: LiqAggState, cfg: LiqAggConfig) -> LiqAggState:
    """丢掉已不可修订的分钟，状态大小与运行时长无关。"""
    keep_from = _retained_from(state, cfg)
    minutes = {open_ms: acc for open_ms, acc in state.minutes.items() if open_ms >= keep_from}
    flagged = frozenset(open_ms for open_ms in state.flagged if open_ms >= keep_from)
    return replace(state, minutes=MappingProxyType(minutes), flagged=flagged)
