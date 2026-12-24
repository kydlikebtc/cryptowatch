"""疑似拐点任务（规格第 6 节 / 9.3）：替换 `pivots.suspected`，每周重估组合库。

每根 4H 条收盘后：等 P2 的小级 ZigZag 处理过它、因子面板也落了这一格（最多等 `panel_wait_min`；
面板任务记着还欠这一格时接着等，见 `owed_slots`），就冻结样本行 → 给未决的行补判定 → 到了周一就
重估 → 重建要展示的内容。其余各轮只把上次的结果重新打进当轮的 `pivots` 块。首次启动与停机之后按
顺序补算，每轮最多 `bars_per_cycle` 根，补完之前页面显示「正在补算」，不拿半截样本的统计出来。

真值见 `suspect_truth`，样本行见 `suspect_book`，重估见 `suspect_weekly`，展示见 `suspect_view`。
"""

from __future__ import annotations

from itertools import takewhile
from typing import Final

from common.logging import get_logger
from contract import PivotsBlock, Suspected
from market.config import Settings
from market.p4.api import NOTHING, CycleCtx, JobResult, P4Deps
from market.p4.owed_slots import is_stale, owed_slots
from market.p4.storage import P4Store
from market.p4.suspect_book import PANEL_FACTORS, freeze, open_book, panel_row
from market.p4.suspect_rules import SuspectConfig, load_config
from market.p4.suspect_state import SuspectState, load_state, save_state
from market.p4.suspect_truth import Truth, read_truth
from market.p4.suspect_view import build_view, unavailable
from market.p4.suspect_weekly import catch_up
from quant.series import DAY_MS, MINUTE_MS, OFFICIAL_STEP_MS

__all__ = ["SuspectJob", "build_job"]

_log = get_logger(__name__)

_BLOCK: Final = "pivots"
_KEEP_WINDOWS: Final = 2
"""拐点档案保留几个统计窗口。"""


class SuspectJob:
    """见模块说明。只在计算线程里用，不加锁；进度在库里，内存里只留一份展示结果。"""

    name = "suspect"

    def __init__(self, config: SuspectConfig) -> None:
        self._config = config
        self._state: SuspectState | None = None
        self._view: Suspected | None = None

    def due(self, now_ms: int) -> bool:
        """每轮都要重打补丁；重活按进度判断。"""
        return True

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        """推进进度，再把结果打进 `pivots` 块（这一轮不发布它时只推进）。"""
        if ctx.step is None or ctx.step.pivots is None:
            _log.debug("suspect_waiting_p2", now_ms=ctx.now_ms, step=ctx.step is not None)
            return NOTHING
        view = self._advance(ctx.now_ms, deps)
        block = ctx.blocks.get(_BLOCK)
        if not isinstance(block, PivotsBlock):
            return NOTHING
        return JobResult(patched={_BLOCK: block.model_copy(update={"suspected": view})})

    def _advance(self, now_ms: int, deps: P4Deps) -> Suspected:
        keep_ms = _KEEP_WINDOWS * self._config.pivots.combos.window_d * DAY_MS
        truth = read_truth(deps.market, deps.store, now_ms, keep_ms)
        if truth is None:  # P2 可能正在重建；真值回来之后要重新拼一次展示内容
            self._view = None
            return unavailable("小级拐点还没有确认过，没有真值可以对照")
        state = self._state or load_state(deps.store, self._config.pivots, truth)
        closes = self._ready(state, truth, now_ms, deps.store)
        if self._view is not None and not closes:
            return self._view
        state, view = self._refresh(self._freeze(state, closes, deps), truth, deps)
        save_state(deps.store, state, now_ms)
        self._state, self._view = state, view
        return view

    def _ready(
        self, state: SuspectState, truth: Truth, now_ms: int, store: P4Store
    ) -> tuple[int, ...]:
        """可以处理的 4H 收盘时刻，升序，最多一批；前一根没好就不跳过它。"""
        wait_ms = self._config.task.panel_wait_min * MINUTE_MS
        owed = {slot_ms for slot_ms in owed_slots(store) if not is_stale(slot_ms, now_ms)}

        def settled(close_ms: int) -> bool:
            if now_ms - close_ms >= wait_ms and close_ms not in owed:
                return True
            row = panel_row(store, self._config.factors, close_ms)
            return row is not None and len(row.values) == len(PANEL_FACTORS)

        step = OFFICIAL_STEP_MS
        todo = range(state.cursor_ms + step, truth.known_ms + 1, step)
        return tuple(takewhile(settled, todo[: self._config.task.bars_per_cycle]))

    def _freeze(self, state: SuspectState, closes: tuple[int, ...], deps: P4Deps) -> SuspectState:
        if not closes:
            return state
        rules, factors = self._config.pivots, self._config.factors
        done = [
            freeze(deps.reader, close_ms, panel_row(deps.store, factors, close_ms), rules)
            for close_ms in closes
        ]
        deps.store.insert_pivot_rows([row for item in done for row in item.rows])
        update = {"cursor_ms": closes[-1], "gate_known": done[-1].gate_known}
        return state.model_copy(update=update)

    def _refresh(
        self, state: SuspectState, truth: Truth, deps: P4Deps
    ) -> tuple[SuspectState, Suspected]:
        """补判定、重估、重建展示内容。"""
        left = (truth.known_ms - state.cursor_ms) // OFFICIAL_STEP_MS
        book = open_book(deps.store, deps.reader, state, truth, self._config.pivots)
        # 只差最新一根（正在等面板）不算落后：照常展示上一根的结论
        state = catch_up(deps.store, book, state, caught_up=left <= 1)
        if left > 1:
            view = unavailable(f"正在补算历史 4H K 线，还剩 {left} 根")
        elif not state.gate_known:
            view = unavailable("最近一根 4H K 线数据不完整，判断不了是否创新高 / 新低")
        else:
            stats = () if state.week_ms is None else deps.store.combo_stats(state.week_ms)
            view = build_view(book, state, stats)
        _log.info(
            "suspect_refreshed",
            cursor_ms=state.cursor_ms,
            known_ms=truth.known_ms,
            left=left,
            week_ms=state.week_ms,
            available=view.available,
            reason=view.reason,
            fired_high=view.fired_high,
            fired_low=view.fired_low,
        )
        return state, view


def build_job(settings: Settings, store: P4Store) -> SuspectJob:
    """启动时调用一次：读规则。进度要等 P2 的真值就绪才能恢复，放在第一轮。

    抛出的异常只让这一个任务停用（记 error 日志），不影响服务启动。

    Raises:
        RulesError: 规则文件读不到或内容有误。
    """
    return SuspectJob(load_config(settings.p4_rules_dir))
