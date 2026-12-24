"""未平仓量历史回补：用交易所的历史接口补上停机时（或刚装好时）缺的快照。

不补的话，4 小时、24 小时变化率要等实时快照重新攒够才有。

- 只补断档：最近约一天按 5 分钟网格、更早到一个月按 1 小时网格，某个网格时刻附近一条快照都没有
  才算缺。只写缺的那些时刻，已有的点（实时的、以前补的）一概不动。
- 写之前先核对口径：取时间最接近的一对（历史点, 实时点），币数量与美元都要在 `oi_seed_max_dev_pct`
  以内，否则这一家整批不要。各所两套接口的单位、单双边都可能不同，宁可缺着也不能混进另一种口径。
  补进来的点都落在整 5 分钟上，实时点的时刻精确到毫秒、几乎不会，据此区分，补的点不能给自己作证。
- 对不上的、交易所也没有的，`backfill_gap_retry_h` 小时内不再请求（只记在内存里）。

没有历史接口的场所（Hyperliquid）不参与。各所并发，限流在各自的采集器里。
"""

from __future__ import annotations

import asyncio
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.domain import OiSnap, Venue
from market.ports import Collector, OiHistorySource, Store
from market.ports_p5 import OI_PERIOD_MS, OiPeriod
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, Tuning

__all__ = ["OiFilled", "OiSeeder"]

_log = get_logger(__name__)
_FIVE_MIN: Final[OiPeriod] = "5m"
_HOURLY: Final[OiPeriod] = "1h"
_S: Final = 1000
_PCT: Final = 100.0

OiFilled = Callable[[Venue, Sequence[int]], None]
"""一家刚补写了哪些时刻的未平仓量。"""


@dataclass(frozen=True, slots=True)
class _Pair:
    """时间最接近的一对（历史点, 实时点）。"""

    gap_ms: int
    deviation_pct: float


@dataclass(frozen=True, slots=True)
class _Memory:
    """一家场所不必再请求的部分。`lost` 是交易所也没有的时刻 → 何时可以再试。"""

    rejected_until_ms: int = 0
    lost: Mapping[int, int] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class _Plan:
    """一家场所这一遍要补的时刻（按粒度分；没有要补的粒度不出现）。"""

    now_ms: int
    missing: Mapping[OiPeriod, tuple[int, ...]]
    memory: _Memory

    def wanted(self) -> frozenset[int]:
        return frozenset(ts for points in self.missing.values() for ts in points)


def _grid(start_ms: int, end_ms: int, step_ms: int) -> range:
    """`[start_ms, end_ms)` 里的整步时刻。"""
    return range(-(-start_ms // step_ms) * step_ms, end_ms, step_ms)


def _nearest_gap(times: Sequence[int], ts_ms: int) -> int | None:
    """升序的 `times` 里离 `ts_ms` 最近的有多远；空序列为 None。"""
    at = bisect_left(times, ts_ms)
    return min((abs(ts_ms - near) for near in times[max(at - 1, 0) : at + 1]), default=None)


def _uncovered(times: Sequence[int], grid: Iterable[int], near_ms: int) -> Iterator[int]:
    for ts_ms in grid:
        gap = _nearest_gap(times, ts_ms)
        if gap is None or gap > near_ms:
            yield ts_ms


def _closest_pair(history: Sequence[OiSnap], live: Sequence[OiSnap]) -> _Pair | None:
    """时间最接近的一对的时间差与偏差（币数量、美元取大的）；任一边没有点为 None。"""
    times = [snap.ts_ms for snap in live]
    best: tuple[int, OiSnap, OiSnap] | None = None
    for snap in history:
        at = bisect_left(times, snap.ts_ms)
        for near in live[max(at - 1, 0) : at + 1]:
            gap = abs(near.ts_ms - snap.ts_ms)
            if near.oi_base > 0 and near.oi_usd > 0 and (best is None or gap < best[0]):
                best = (gap, snap, near)
    if best is None:
        return None
    gap, snap, near = best
    ratios = (snap.oi_base / near.oi_base, snap.oi_usd / near.oi_usd)
    return _Pair(gap, max(abs(ratio - 1) for ratio in ratios) * _PCT)


class OiSeeder:
    """每次 `run()` 检查一遍全部场所的断档并补上；周期性调用，没有断档就不出网。"""

    def __init__(
        self,
        collectors: Sequence[Collector],
        store: Store,
        symbol: str,
        clock: Clock,
        tuning: Tuning,
        *,
        filled: OiFilled | None = None,
    ) -> None:
        """`filled` 在每家写库之后调用（事件循环线程）；没写进东西不调用。"""
        self._filled = filled
        self._sources: tuple[tuple[Venue, OiHistorySource], ...] = tuple(
            (item.venue, item) for item in collectors if isinstance(item, OiHistorySource)
        )
        self._store = store
        self._symbol = symbol
        self._clock = clock
        self._tuning = tuning
        self._memory: Mapping[Venue, _Memory] = MappingProxyType({})

    async def run(self) -> tuple[Venue, ...]:
        """补一遍，返回取数或读写库失败的场所（口径对不上的不算失败）。不抛异常（被取消除外）。"""
        results = await asyncio.gather(*(self._safely(*source) for source in self._sources))
        return tuple(venue for venue in results if venue is not None)

    async def _safely(self, venue: Venue, source: OiHistorySource) -> Venue | None:
        try:
            await self._fill(venue, source)
        except Exception as exc:  # 一家坏了不影响其余几家，下一遍再试
            _log.warning(
                "oi_history_failed", venue=venue, error=type(exc).__name__,
                detail=str(exc)[: self._tuning.error_chars],
            )  # fmt: skip
            return venue
        return None

    async def _fill(self, venue: Venue, source: OiHistorySource) -> None:
        now_ms = self._clock.now_ms()
        memory = self._recall(venue, now_ms)
        if now_ms < memory.rejected_until_ms:
            _log.debug("oi_history_on_hold", venue=venue, until_ms=memory.rejected_until_ms)
            return
        start_ms = now_ms - self._tuning.oi_seed_days * DAY_MS
        # 一个月的分钟级快照有几万行，读和查都放到线程里，别卡住事件循环
        have = await asyncio.to_thread(
            self._store.oi_snaps, venue, self._symbol, start_ms, now_ms + 1
        )
        plan = await asyncio.to_thread(self._plan, have, memory, start_ms, now_ms)
        if not plan.missing:
            return
        history = await self._fetch(source, plan)
        live = [snap for snap in have if snap.ts_ms % OI_PERIOD_MS[_FIVE_MIN]]
        pair = _closest_pair(history, live)
        if not self._agrees(venue, plan, pair):
            return
        wanted = plan.wanted()
        rows = tuple({s.ts_ms: s for s in history if s.ts_ms in wanted}.values())
        written = await asyncio.to_thread(self._store.insert_oi, rows) if rows else 0
        self._finish(venue, plan, pair, rows, written)
        if written and self._filled is not None:
            self._filled(venue, [snap.ts_ms for snap in rows])

    # ------------------------------------------------------------ 找断档、取数
    def _plan(self, have: Sequence[OiSnap], memory: _Memory, start_ms: int, now_ms: int) -> _Plan:
        tuning = self._tuning
        times = [snap.ts_ms for snap in have]
        recent_ms = now_ms - round(tuning.oi_seed_recent_h * HOUR_MS)
        spans = {
            _FIVE_MIN: _grid(recent_ms, now_ms + 1, OI_PERIOD_MS[_FIVE_MIN]),
            _HOURLY: _grid(start_ms, recent_ms, OI_PERIOD_MS[_HOURLY]),
        }
        missing = {
            period: tuple(
                ts
                for ts in _uncovered(times, grid, round(tuning.oi_seed_near_s * _S))
                if ts not in memory.lost
            )
            for period, grid in spans.items()
        }
        found = {period: points for period, points in missing.items() if points}
        return _Plan(now_ms, MappingProxyType(found), memory)

    async def _fetch(self, source: OiHistorySource, plan: _Plan) -> list[OiSnap]:
        """取断档所在的一段，两头各多取几个点好与实时点比对；近处总要取一段，理由相同。"""
        spans = {_FIVE_MIN: (plan.now_ms,), **plan.missing}
        found: list[OiSnap] = []
        for period, points in spans.items():
            margin_ms = self._tuning.oi_seed_margin_points * OI_PERIOD_MS[period]
            lo, hi = points[0] - margin_ms, min(points[-1] + margin_ms, plan.now_ms)
            found.extend(await source.fetch_oi_history(self._symbol, lo, hi + 1, period))
        return found

    # ------------------------------------------------------------ 口径比对
    def _agrees(self, venue: Venue, plan: _Plan, pair: _Pair | None) -> bool:
        """这一批能不能写。对不上时分两种：挨得很近还差这么多是口径问题，隔得远则说明不了什么。"""
        tuning = self._tuning
        if pair is None or pair.gap_ms > tuning.oi_seed_publish_lag_min * MINUTE_MS:
            _log.info("oi_history_unverified", venue=venue, reason="附近没有实时快照可以比对",
                      missing=len(plan.wanted()))  # fmt: skip
            return False
        if pair.deviation_pct <= tuning.oi_seed_max_dev_pct:
            return True
        detail = {
            "venue": venue, "deviation_pct": round(pair.deviation_pct, 3),
            "limit_pct": tuning.oi_seed_max_dev_pct, "pair_gap_s": pair.gap_ms / _S,
            "missing": len(plan.wanted()),
        }  # fmt: skip
        if pair.gap_ms > tuning.oi_seed_pair_s * _S:
            _log.info("oi_history_unverified", reason="最近的一对也隔得太远，下次再比", **detail)
            return False
        _log.warning("oi_history_rejected", retry_h=tuning.backfill_gap_retry_h, **detail)
        until_ms = self._retry_ms(plan.now_ms)
        self._remember(venue, replace(plan.memory, rejected_until_ms=until_ms))
        return False

    # ------------------------------------------------------------ 记忆与日志
    def _retry_ms(self, now_ms: int) -> int:
        return now_ms + round(self._tuning.backfill_gap_retry_h * HOUR_MS)

    def _recall(self, venue: Venue, now_ms: int) -> _Memory:
        """这一家还有效的记忆（到了重试时刻的已经去掉）。"""
        memory = self._memory.get(venue, _Memory())
        lost = {ts: until for ts, until in memory.lost.items() if now_ms < until}
        return replace(memory, lost=MappingProxyType(lost))

    def _remember(self, venue: Venue, memory: _Memory) -> None:
        self._memory = MappingProxyType({**self._memory, venue: memory})

    def _finish(
        self, venue: Venue, plan: _Plan, pair: _Pair | None, rows: Sequence[OiSnap], written: int
    ) -> None:
        """记住交易所也没有的时刻，并记一条摘要日志。"""
        wanted = plan.wanted()
        left = wanted - {snap.ts_ms for snap in rows}
        # 刚过去的几个点交易所可能还没发布，下一遍再要；更早的就是真没有
        settled_ms = plan.now_ms - round(self._tuning.oi_seed_publish_lag_min * MINUTE_MS)
        retry_ms = self._retry_ms(plan.now_ms)
        gone = {ts: retry_ms for ts in left if ts <= settled_ms}
        lost = MappingProxyType({**plan.memory.lost, **gone})
        self._remember(venue, replace(plan.memory, lost=lost))
        _log.info(
            "oi_history_filled", venue=venue, missing=len(wanted), written=written,
            still_missing=len(left), first_ms=min(wanted), last_ms=max(wanted),
            pair_gap_s=None if pair is None else pair.gap_ms / _S,
            deviation_pct=None if pair is None else round(pair.deviation_pct, 4),
        )  # fmt: skip
