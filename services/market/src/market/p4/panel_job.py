"""因子面板任务（规格 3.5）：每个整点后算一行，写 `p4_factor_values`。

**算哪几格**：当前整点，加上它所属的正式格（UTC 0 / 4 / 8 / 12 / 16 / 20）——启动晚了、正式格还没算过
时补上。更早错过的正式格不补：快照类序列当时没记下来，事后补出来的一行大半是缺口，留成缺格更诚实。

**什么时候算**：过了 `MARKET_P4_PANEL_SETTLE_S`，并且这一小时的输入到齐了——P2 已就绪（否则 1m 条
还在回补），结构序列也已经写到或放弃了这一格。正式值只算一次、不回头改，宁可晚几分钟；但最迟拖到
这个整点结束前两轮，再等就要错过了，那时缺什么就如实记缺什么。

落库的行就是基线与评分的依据。已经完整落库的格不重算：事后修订的 K 线不许改写当时的读数。
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from common.logging import get_logger
from market.config import Settings
from market.p4.api import NOTHING, CycleCtx, JobResult, P4Deps
from market.p4.storage import P4Store
from market.p4.structure_feed import CURSOR_KEY
from quant.asof import AsOf
from quant.factors.panel import PanelRow, build_row
from quant.factors.spec import DEFAULT_FACTORS_FILE, FactorSet, load_factor_set
from quant.series import HOUR_MS, OFFICIAL_STEP_MS, is_official, official_grid

__all__ = [
    "PanelJob",
    "PanelTiming",
    "build_job",
    "hour_grid",
    "load_factors",
    "official_of",
    "stored_row",
]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000
_SPARE_CYCLES: Final = 2
"""整点结束前留几轮：一轮用来算，一轮以防这一轮失败。"""


@dataclass(frozen=True, slots=True)
class PanelTiming:
    """时机，都从整点起算，毫秒：`settle_ms` 之后开始算，`deadline_ms` 之后不再等输入。"""

    settle_ms: int
    deadline_ms: int


def hour_grid(now_ms: int) -> int:
    """`now_ms` 所在的整点。"""
    return now_ms // HOUR_MS * HOUR_MS


def official_of(grid_ms: int) -> int:
    """整点所属的正式格：正式格是它自己，其余整点取前一个。"""
    return grid_ms // OFFICIAL_STEP_MS * OFFICIAL_STEP_MS


def load_factors(rules_dir: Path | None) -> FactorSet:
    """读因子集；面板与评分必须用同一份。`rules_dir` 为 None 用包内文件。

    Raises:
        RulesError: 读不到或内容有误。
    """
    return load_factor_set(None if rules_dir is None else rules_dir / DEFAULT_FACTORS_FILE)


def stored_row(store: P4Store, factors: FactorSet, ts_ms: int) -> PanelRow | None:
    """从库里拼回一格的面板，与当时 `build_row` 的结果逐值相同。

    因子集里有一个因子（按 id + 版本）没落库就返回 None：残缺的行不能拿去打分。
    """
    found = {(value.factor_id, value.version): value for value in store.factor_row(ts_ms)}
    values = tuple(
        found[key] for spec in factors.factors if (key := (spec.id, spec.version)) in found
    )
    if len(values) < len(factors.factors):
        return None
    return PanelRow(store.symbol, ts_ms, is_official(ts_ms), factors.factor_set_version, values)


class PanelJob:
    """见模块说明。只在计算线程里用，不加锁。游标只在内存里：重启后按库里有没有那一格判断。"""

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
        self._cursor = -1

    def due(self, now_ms: int) -> bool:
        """本小时还没算过，且过了面板延迟。"""
        grid_ms = hour_grid(now_ms)
        return grid_ms > self._cursor and now_ms - grid_ms >= self._timing.settle_ms

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        """算缺的格并落库；输入没到齐就等下一轮。面板本身不出块。"""
        grid_ms = hour_grid(ctx.now_ms)
        if not self._ready(ctx, deps.store, grid_ms):
            return NOTHING
        slot_ms = official_of(grid_ms)
        self._report_gap(deps.store, slot_ms)
        # 正式格在前：当前整点的标准化基线要用到它
        for ts_ms in sorted({slot_ms, grid_ms}):
            if stored_row(deps.store, self._factors, ts_ms) is None:
                self._compute(ts_ms, ctx.now_ms, deps)
        self._cursor = grid_ms
        return NOTHING

    def _ready(self, ctx: CycleCtx, store: P4Store, grid_ms: int) -> bool:
        cursor = store.kv_get(CURSOR_KEY)
        fed = cursor is not None and int(cursor) >= grid_ms
        if ctx.step is not None and fed:
            return True
        late_ms = ctx.now_ms - grid_ms
        state = {"grid_ms": grid_ms, "late_ms": late_ms, "p2_ready": ctx.step is not None,
                 "structure_cursor": cursor}  # fmt: skip
        if late_ms < self._timing.deadline_ms:
            _log.debug("panel_waiting", **state)
            return False
        _log.warning("panel_inputs_not_ready", **state)
        return True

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
    settle_ms = settings.p4_panel_settle_s * _MS_PER_S
    deadline_ms = HOUR_MS - _SPARE_CYCLES * settings.interval_s * _MS_PER_S
    timing = PanelTiming(settle_ms, max(settle_ms, deadline_ms))
    factors = load_factors(settings.p4_rules_dir)
    _log.info("panel_job_built", factor_set_version=factors.factor_set_version,
              factors=len(factors.factors), settle_ms=timing.settle_ms,
              deadline_ms=timing.deadline_ms, latest_ms=store.latest_factor_ts())  # fmt: skip
    return PanelJob(factors, timing)
