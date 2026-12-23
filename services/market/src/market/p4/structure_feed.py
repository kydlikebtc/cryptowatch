"""`p2.*` 序列的线上写入：每个整点写一格，决定「什么时候写、什么时候放弃」。

抽取本身在 `structure_points.py`（长回放共用）。这里守住一条：**写下去的必须是「数据恰好到整点 H」
那一步的结果，且面板算完 H 之后不再补写**——否则事后用库里的数据重算，会和当时落库的面板对不上。

一格的过程（H 为本轮所在的整点，`settle` 为 `MARKET_P4_PANEL_SETTLE_S`）：

1. 各序列 H 前一小时的 1m 条到齐、P2 这一步没有失败的部分 → 立刻写；
2. 没到齐、还没过 `H + settle` → 等下一轮；
3. 过了 `H + settle`（面板就在这一轮算）→ 只要主序列齐了就写，落后序列影响到的助推因子不写；
4. 主序列或 P2 本身还没好 → 继续等，直到 `H + settle + write_window`，或面板已经落库 → 放弃这一格。

写过或放弃的格记在 `p4_kv` 的 `structure_feed.cursor`，重启不重复处理。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, cast

from common.logging import get_logger
from market.domain import Venue
from market.p4.api import CycleCtx
from market.p4.storage import P4Store
from market.p4.structure_points import (
    BOOSTER_IDS_FED,
    GridInputs,
    SeriesKey,
    booster_series,
    structure_points,
)
from market.ports import Store
from market.rules.structure_model import StructureRules
from quant.series import HOUR_MS, MINUTE_MS, TF_MS, SeriesReader

__all__ = ["CURSOR_KEY", "StructureFeed", "StructureTiming"]

_log = get_logger(__name__)

CURSOR_KEY: Final = "structure_feed.cursor"
"""最近一个处理完（写了或放弃了）的整点，UTC 毫秒。"""
_QUARTERS: Final = HOUR_MS // TF_MS["15m"]


@dataclass(frozen=True, slots=True)
class StructureTiming:
    """时机参数，毫秒：`settle_ms` 为面板延迟，`window_ms` 为之后还愿意等多久。"""

    settle_ms: int
    window_ms: int


class StructureFeed:
    """线上每轮调用一次；只在计算线程里用。"""

    def __init__(
        self, store: Store, p4: P4Store, rules: StructureRules, timing: StructureTiming
    ) -> None:
        self._store = store
        self._p4 = p4
        self._rules = rules
        self._timing = timing
        self._cursor: int | None = None
        self._primed = False
        primary: SeriesKey = (rules.primary.venue, rules.primary.market)
        needed = {key for booster in BOOSTER_IDS_FED for key in booster_series(booster, rules)}
        self._primary = primary
        self._series = (primary, *sorted(needed - {primary}))

    def run(self, ctx: CycleCtx, reader: SeriesReader) -> int:
        """处理本轮所在的整点，返回写入的点数（没轮到、在等、放弃都是 0）。"""
        grid_ms = ctx.now_ms // HOUR_MS * HOUR_MS
        if self._last_settled() >= grid_ms:
            return 0
        late_ms = ctx.now_ms - grid_ms
        if late_ms >= self._timing.settle_ms + self._timing.window_ms:
            return self._give_up(grid_ms, "too_late", ctx)
        if (self._p4.latest_factor_ts() or 0) >= grid_ms:
            return self._give_up(grid_ms, "panel_already_stored", ctx)
        lagging = self._lagging(reader, grid_ms)
        unready = ctx.step is None or self._primary in lagging
        partial = bool(lagging) or (ctx.step is not None and bool(ctx.step.failed))
        if unready or (partial and late_ms < self._timing.settle_ms):
            _log.debug("structure_feed_waiting", grid_ms=grid_ms, late_ms=late_ms,
                       step=ctx.step is not None, lagging=_names(lagging))  # fmt: skip
            return 0
        return self._write(ctx, reader, grid_ms, lagging)

    def _write(
        self, ctx: CycleCtx, reader: SeriesReader, grid_ms: int, lagging: frozenset[SeriesKey]
    ) -> int:
        if ctx.step is None:
            return 0
        grid = GridInputs(self._price(reader, grid_ms), self._oi(reader, grid_ms), lagging)
        points = structure_points(ctx.step, grid_ms, grid, self._rules)
        written = self._p4.insert_points(points)
        self._settle(grid_ms, ctx.now_ms)
        _log.info("structure_feed_written", grid_ms=grid_ms, step_ms=ctx.step.now_ms,
                  series=len(points), written=written, lagging=_names(lagging),
                  step_failed=list(ctx.step.failed), oi_venues=sorted(grid.oi_base))  # fmt: skip
        return written

    def _give_up(self, grid_ms: int, reason: str, ctx: CycleCtx) -> int:
        """这一格不写了：缺口留在序列里，不拿之后的状态顶替。"""
        self._settle(grid_ms, ctx.now_ms)
        _log.warning("structure_feed_skipped", grid_ms=grid_ms, reason=reason, now_ms=ctx.now_ms,
                     step=ctx.step is not None)  # fmt: skip
        return 0

    # ------------------------------------------------------------ 游标
    def _last_settled(self) -> int:
        if not self._primed:
            stored = self._p4.kv_get(CURSOR_KEY)
            self._cursor = None if stored is None else int(stored)
            self._primed = True
        return -1 if self._cursor is None else self._cursor

    def _settle(self, grid_ms: int, now_ms: int) -> None:
        previous = self._cursor
        self._p4.kv_set(CURSOR_KEY, str(grid_ms), now_ms)
        self._cursor = grid_ms
        if previous is not None and grid_ms - previous > HOUR_MS:
            _log.warning("structure_feed_gap", previous_ms=previous, grid_ms=grid_ms,
                         missed=(grid_ms - previous) // HOUR_MS - 1)  # fmt: skip

    # ------------------------------------------------------------ 取数
    def _lagging(self, reader: SeriesReader, grid_ms: int) -> frozenset[SeriesKey]:
        """最后一小时还没入库（或缺得太多）的序列：P2 这一步不可能用到它们收盘在 H 的那根 K 线。"""
        out: set[SeriesKey] = set()
        for venue, market in self._series:
            bounds = self._store.bar_1m_bounds(venue, market, reader.symbol)
            last_open = grid_ms - MINUTE_MS
            if bounds is None or bounds[1] < last_open:
                out.add((venue, market))
                continue
            # 看 15m 条的覆盖度：1h 会退到场所的高周期 K 线，而 P2 的这一步只用 1m 聚合
            quarters = reader.bars(venue, market, "15m", grid_ms - HOUR_MS, grid_ms)
            if sum(bar.coverage for bar in quarters) < self._rules.bars.min_coverage * _QUARTERS:
                out.add((venue, market))
        return frozenset(out)

    def _price(self, reader: SeriesReader, grid_ms: int) -> float | None:
        bars = reader.bars(*self._primary, "15m", grid_ms - TF_MS["15m"], grid_ms)
        return bars[-1].close if bars else None

    def _oi(self, reader: SeriesReader, grid_ms: int) -> dict[Venue, float]:
        """套单各所在 H 的 OI：不晚于 H、在规则容差（含端点）内的最近一次快照，同套单计算器。"""
        start_ms = grid_ms - round(self._rules.traps.oi_tolerance_min * MINUTE_MS) - 1
        found: dict[Venue, float] = {}
        for venue in self._rules.traps.venues:
            points = reader.points(f"oi_base:{venue}", start_ms, grid_ms)
            if points:
                found[venue] = cast(float, points[-1].value)
        return found


def _names(series: frozenset[SeriesKey]) -> list[str]:
    return sorted(f"{venue}.{market}" for venue, market in series)
