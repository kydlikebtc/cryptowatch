"""因子面板任务（规格 3.5）：每个整点后算一行，写 `p4_factor_values`。

**算哪几格**：正式格（UTC 0 / 4 / 8 / 12 / 16 / 20）与当前整点的预览。

- 正式格一轮到就记在账上（`owed_slots`），输入到齐了再算；电脑合着盖子时可能晚几个小时，过了这一格
  也照样补上。先欠的先算：后一格的标准化基线要用到前一格。
- 从头到尾一轮都没跑过的正式格不补：快照类序列当时没记下来，事后补出来的一行大半是缺口，留成缺格
  更诚实。预览错过了也不补。

**什么时候算**：过了 `MARKET_P4_PANEL_SETTLE_S`，并且这一格的输入到齐了——P2 已就绪（否则 1m 条
还在回补），结构序列也已经写到或放弃了这一格。正式值只算一次、不回头改，宁可晚一点。输入一直不来
也有个头：正式格等满 `patience` 轮，预览等到这个整点结束前两轮，那时缺什么就如实记缺什么。

落库的行就是基线与评分的依据。已经完整落库的格不重算：事后修订的 K 线不许改写当时的读数。

**算哪一版因子集**：固定算 `PANEL_FACTOR_SET`。它含有评分在用的每一版因子集的全部因子，线上与影子
评分各从这张表里拼自己绑定的那一行（见 `scorer_job`）。换到新一版的那一刻，当前这一格会重算一遍，但
只有库里还没有的（因子, 版本）写得进去：线上算过的格由 `upsert_factor_values` 保证不被改写。
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from common.logging import get_logger
from market.config import Settings
from market.p4.api import NOTHING, CycleCtx, JobResult, P4Deps
from market.p4.owed_slots import OwedSlots, owed_slots
from market.p4.storage import P4Store
from market.p4.structure_feed import CURSOR_KEY
from quant.asof import AsOf
from quant.factors.panel import PanelRow, build_row
from quant.factors.spec import FactorSet, FactorValue, load_factor_set_version
from quant.series import HOUR_MS, OFFICIAL_STEP_MS, is_official, official_grid

__all__ = [
    "PANEL_FACTOR_SET",
    "PanelJob",
    "PanelTiming",
    "build_job",
    "hour_grid",
    "load_factors",
    "official_of",
    "row_of",
    "stored_row",
]

_log = get_logger(__name__)
PANEL_FACTOR_SET: Final = "factors-v2"
"""面板算的因子集版本；也是页面因子表、基线回灌与面板导出用的版本。"""
_MS_PER_S: Final = 1000
_SPARE_CYCLES: Final = 2
"""整点结束前留几轮：一轮用来算，一轮以防这一轮失败。"""


@dataclass(frozen=True, slots=True)
class PanelTiming:
    """时机。

    Attributes:
        settle_ms: 整点之后多久开始算，毫秒。
        deadline_ms: 整点之后多久，预览就不再等输入，毫秒。
        patience: 正式格最多等几轮。
    """

    settle_ms: int
    deadline_ms: int
    patience: int


def hour_grid(now_ms: int) -> int:
    """`now_ms` 所在的整点。"""
    return now_ms // HOUR_MS * HOUR_MS


def official_of(grid_ms: int) -> int:
    """整点所属的正式格：正式格是它自己，其余整点取前一个。"""
    return grid_ms // OFFICIAL_STEP_MS * OFFICIAL_STEP_MS


def load_factors(rules_dir: Path | None) -> FactorSet:
    """读面板用的因子集 `PANEL_FACTOR_SET`。`rules_dir` 为 None 用包内文件。

    Raises:
        RulesError: 读不到或内容有误。
    """
    return load_factor_set_version(PANEL_FACTOR_SET, rules_dir=rules_dir)


def row_of(
    symbol: str,
    ts_ms: int,
    found: Sequence[FactorValue],
    factors: FactorSet,
    *,
    needed: Collection[str] | None = None,
) -> PanelRow | None:
    """从一格已落库的取值里拼出某一版因子集的面板行；缺一个就返回 None：残缺的行不能拿去打分。

    Args:
        found: 这一格上的全部取值，可以来自几个版本的因子集。
        needed: 只要求这些因子在，拼出来的行也只含它们；None 表示要求整套。
    """
    wanted = [spec for spec in factors.factors if needed is None or spec.id in needed]
    by_key = {(value.factor_id, value.version): value for value in found}
    values = tuple(by_key[key] for spec in wanted if (key := (spec.id, spec.version)) in by_key)
    if len(values) < len(wanted):
        return None
    return PanelRow(symbol, ts_ms, is_official(ts_ms), factors.factor_set_version, values)


def stored_row(store: P4Store, factors: FactorSet, ts_ms: int) -> PanelRow | None:
    """从库里拼回一格的面板，与当时 `build_row` 的结果逐值相同；没有完整落库返回 None。"""
    return row_of(store.symbol, ts_ms, store.factor_row(ts_ms), factors)


class PanelJob:
    """见模块说明。只在计算线程里用，不加锁。除了欠账，进度只在内存里：重启后按库里有没有那一格判断。"""

    name = "panel"

    def __init__(
        self,
        factors: FactorSet,
        timing: PanelTiming,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._factors = factors
        self._timing = timing
        self._monotonic = monotonic
        self._owed = OwedSlots(timing.patience)
        self._noticed: int | None = None
        self._cursor = -1

    def due(self, now_ms: int) -> bool:
        """有正式格欠着、刚轮到新的正式格，或者本小时的预览该算了。"""
        slot_ms = official_of(now_ms)
        if self._noticed != slot_ms or self._owed.slots(slot_ms):
            return True
        grid_ms = hour_grid(now_ms)
        return grid_ms > self._cursor and self._settled(grid_ms, now_ms)

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        """先算欠着的正式格，都清了再算当前整点；输入没到齐就等下一轮。面板本身不出块。"""
        now_ms, grid_ms = ctx.now_ms, hour_grid(ctx.now_ms)
        self._notice(deps.store, now_ms)
        self._owed.tick(official_of(now_ms))
        for slot_ms in self._owed.slots(official_of(now_ms)):
            if not self._official_ready(slot_ms, ctx, deps.store):
                return NOTHING
            self._pay(slot_ms, now_ms, deps)
        if self._settled(grid_ms, now_ms) and self._preview_ready(grid_ms, ctx, deps.store):
            self._fill(grid_ms, now_ms, deps)
            self._cursor = grid_ms
        return NOTHING

    def _notice(self, store: P4Store, now_ms: int) -> None:
        """刚轮到的正式格还没算过就记在账上；进程的第一轮先接上重启之前的欠账。"""
        slot_ms = official_of(now_ms)
        if self._noticed == slot_ms:
            return
        if self._noticed is None:
            self._owed.load(store)
        if stored_row(store, self._factors, slot_ms) is None:
            self._owed.add(store, slot_ms, now_ms)
        self._noticed = slot_ms
        if ahead := [owed_ms for owed_ms in owed_slots(store) if owed_ms > slot_ms]:
            _log.warning("panel_slots_ahead_of_clock", slot_ms=slot_ms, now_ms=now_ms, ahead=ahead)

    def _settled(self, ts_ms: int, now_ms: int) -> bool:
        return now_ms - ts_ms >= self._timing.settle_ms

    def _official_ready(self, slot_ms: int, ctx: CycleCtx, store: P4Store) -> bool:
        if not self._settled(slot_ms, ctx.now_ms):
            return False
        overdue = self._owed.overdue(slot_ms, ctx.now_ms)
        return self._ready(slot_ms, ctx, store, overdue, rounds=self._owed.rounds(slot_ms))

    def _preview_ready(self, grid_ms: int, ctx: CycleCtx, store: P4Store) -> bool:
        overdue = ctx.now_ms - grid_ms >= self._timing.deadline_ms
        return self._ready(grid_ms, ctx, store, overdue)

    def _ready(
        self, ts_ms: int, ctx: CycleCtx, store: P4Store, overdue: bool, **waited: int
    ) -> bool:
        """这一格的输入到齐了，或者不再等了。"""
        cursor = store.kv_get(CURSOR_KEY)
        if ctx.step is not None and cursor is not None and int(cursor) >= ts_ms:
            return True
        state = {"grid_ms": ts_ms, "late_ms": ctx.now_ms - ts_ms, "p2_ready": ctx.step is not None,
                 "structure_cursor": cursor, **waited}  # fmt: skip
        if overdue:
            _log.warning("panel_inputs_not_ready", **state)
        else:
            _log.debug("panel_waiting", **state)
        return overdue

    def _pay(self, slot_ms: int, now_ms: int, deps: P4Deps) -> None:
        """算一格欠账。怎么算都出错的，等满时限就划掉：不能让它挡住后面的格。"""
        try:
            self._fill(slot_ms, now_ms, deps)
        except Exception:
            if self._owed.overdue(slot_ms, now_ms):
                _log.error("panel_slot_dropped", slot_ms=slot_ms, now_ms=now_ms,
                           rounds=self._owed.rounds(slot_ms))  # fmt: skip
                self._owed.pay(deps.store, slot_ms, now_ms)
            raise
        self._owed.pay(deps.store, slot_ms, now_ms)

    def _fill(self, ts_ms: int, now_ms: int, deps: P4Deps) -> None:
        """还没落库就算。"""
        if stored_row(deps.store, self._factors, ts_ms) is None:
            self._report_gap(deps.store, official_of(ts_ms))
            self._compute(ts_ms, now_ms, deps)

    def _report_gap(self, store: P4Store, slot_ms: int) -> None:
        """上次算到现在之间错过的正式格：只记日志，不补。"""
        latest = store.latest_factor_ts()
        missed = () if latest is None else official_grid(latest, slot_ms - 1)
        if missed:
            _log.warning("panel_slots_missed", latest_ms=latest, slot_ms=slot_ms,
                         missed=len(missed))  # fmt: skip

    def _compute(self, ts_ms: int, now_ms: int, deps: P4Deps) -> None:
        started_s = self._monotonic()
        row = build_row(AsOf(deps.reader, ts_ms, strict=True), ts_ms, self._factors, deps.store)
        written = deps.store.upsert_factor_values(row.values, "live")
        missing = Counter(value.reason for value in row.values if value.reason is not None)
        _log.info(
            "panel_stored", ts_ms=ts_ms, official=row.official, late_ms=now_ms - ts_ms,
            factor_set_version=row.factor_set_version, factors=len(row.values), written=written,
            missing=dict(missing), took_ms=round((self._monotonic() - started_s) * _MS_PER_S),
        )  # fmt: skip


def build_job(settings: Settings, store: P4Store) -> PanelJob:
    """启动时调用一次：读因子集。

    抛出的异常只让这一个任务停用（记 error 日志），不影响服务启动。

    Raises:
        RulesError: 因子集读不到或内容有误。
    """
    settle_ms, cycle_ms = settings.p4_panel_settle_s * _MS_PER_S, settings.interval_s * _MS_PER_S
    deadline_ms = max(settle_ms, HOUR_MS - _SPARE_CYCLES * cycle_ms)
    timing = PanelTiming(settle_ms, deadline_ms, max(1, deadline_ms // cycle_ms))
    factors = load_factors(settings.p4_rules_dir)
    _log.info("panel_job_built", factor_set_version=factors.factor_set_version,
              factors=len(factors.factors), settle_ms=timing.settle_ms,
              deadline_ms=timing.deadline_ms, patience=timing.patience,
              latest_ms=store.latest_factor_ts())  # fmt: skip
    return PanelJob(factors, timing)
