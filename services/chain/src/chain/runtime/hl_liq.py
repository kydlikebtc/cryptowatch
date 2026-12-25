"""被追踪大户强平的第二步：拿疑似记录去查成交明细，确认或排除（规格 5.7）。

在自己的任务里做：查询要排队等权重额度，不能挡住运行器的回调。急跌时几十个大户会同一分钟出现疑似，
一次查询又很贵，所以按名义额从大到小、限并发、按 `event` 类的份额放行；查不到明细的隔一阵再问，
每次间隔翻倍。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from itertools import islice
from typing import Final

from chain.calc import hl as hl_calc
from chain.calc.hl import LiqSuspect
from chain.calc.hl.liquidation import liquidation_fills
from chain.domain import HlFill, HlLiqEventRow, HlPositionChange
from chain.ports import HlInfoSource
from chain.runtime.tuning import S_MS
from chain.sentinel import FillSpan
from common.logging import get_logger
from contract import hl_event_id

__all__ = ["LiqWatcher"]

_log = get_logger(__name__)
_CATEGORY: Final = "event"
_GATE_RETRY_S: Final = 5.0
"""额度不让放行时隔多久再问一次。"""
_MAX_SPANS: Final = 200
"""最多记多少条强平的成交时刻。哨兵只看块里新出现的，块里至多 20 条，留十倍的余量。"""

_Key = tuple[int, str]


@dataclass(frozen=True, slots=True)
class _Case:
    suspect: LiqSuspect
    change: HlPositionChange | None
    attempts: int = 0
    due_s: float = 0.0
    """单调时钟上，早于这个时刻不再查。"""


class LiqWatcher:
    """疑似强平的待办清单。

    Args:
        save: 结论（确认 / 排除）写到哪。
        save_change: 确认之后把对应的仓位变化改记为 `cause="liq"`。
        max_attempts: 一条疑似最多查几次。
        parallel: 同时最多查几条。
        retry_gap_s: 没有结论时隔多久再查，之后每次翻倍。
        gate: 发一次查询之前问一声额度让不让；见 `chain.runtime.liq_gate`。
    """

    def __init__(
        self,
        info: HlInfoSource,
        *,
        save: Callable[[HlLiqEventRow], None],
        save_change: Callable[[HlPositionChange], None],
        max_attempts: int,
        parallel: int = 2,
        retry_gap_s: float = 60.0,
        gate: Callable[[], bool] = lambda: True,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._info = info
        self._save = save
        self._save_change = save_change
        self._max = max_attempts
        self._parallel = parallel
        self._retry_gap_s = retry_gap_s
        self._gate = gate
        self._monotonic = monotonic
        self._wake: asyncio.TimerHandle | None = None
        self._closing = False
        self._cases: dict[_Key, _Case] = {}
        self._tasks: dict[_Key, asyncio.Task[None]] = {}
        self._spans: Mapping[str, FillSpan] = {}

    @property
    def open_cases(self) -> int:
        """还没有结论的条数。"""
        return len(self._cases)

    @property
    def fill_spans(self) -> Mapping[str, FillSpan]:
        """本进程确认过的强平：对外的事件 id → 用来确认它的那些成交的首末时刻，只留最近的一批。

        库里和契约里只有发现时刻；隔了很久才查到的，靠它认出来。每次确认都换一个新对象，可以直接
        交给别的线程。
        """
        return self._spans

    def open(self, suspect: LiqSuspect, change: HlPositionChange | None) -> None:
        """登记一条疑似，排队去查。"""
        row = suspect.row
        _log.info(
            "hl_liq_suspected", address=row.address, ts_ms=row.ts_ms, side=row.side,
            size_base=row.size_base, liq_price=row.price, ntl_usd=row.ntl_usd,
        )  # fmt: skip
        self._save(row)
        self._cases[row.ts_ms, row.address] = _Case(suspect, change)
        self.retry()

    def restore(self, rows: Sequence[HlLiqEventRow], lookback_s: float) -> None:
        """重启后接着查上次没有结论的；库里没有两次观测的间隔，用 `lookback_s` 代替。

        分步强平时同一地址几分钟内会有好几条：往回看不越过它的前一条，免得把上一步的成交再算一遍。
        """
        earlier: dict[str, int] = {}
        for row in sorted(rows, key=lambda r: r.ts_ms):
            if row.status == "suspected":
                from_ms = max(row.ts_ms - round(lookback_s * S_MS), earlier.get(row.address, 0))
                window = LiqSuspect(row, from_ms, row.ts_ms)
                self._cases[row.ts_ms, row.address] = _Case(window, None)
            earlier[row.address] = row.ts_ms
        if self._cases:
            _log.info("hl_liq_cases_restored", cases=len(self._cases))

    def retry(self) -> None:
        """名额与额度允许多少就起多少个查询，名义额大的先查；每轮调一次，每做完一个也会接着来。"""
        now_s = self._monotonic()
        due = (key for key, case in self._cases.items() if case.due_s <= now_s)
        waiting = [key for key in due if key not in self._tasks]
        waiting.sort(key=lambda key: (-self._cases[key].suspect.row.ntl_usd, key))
        for place, key in enumerate(waiting):
            if len(self._tasks) >= self._parallel:
                return
            if not self._gate():
                _log.info("hl_liq_confirm_deferred", waiting=len(waiting) - place)
                self._wake_later()
                return
            task = asyncio.create_task(self._confirm(key), name="hl-liq-confirm")
            self._tasks[key] = task
            task.add_done_callback(partial(self._forget_task, key))

    def _wake_later(self) -> None:
        if self._wake is None:
            self._wake = asyncio.get_running_loop().call_later(_GATE_RETRY_S, self._woken)

    def _woken(self) -> None:
        self._wake = None
        self.retry()

    def _forget_task(self, key: _Key, _done: asyncio.Task[None]) -> None:
        self._tasks.pop(key, None)
        if not self._closing:
            self.retry()

    async def aclose(self) -> None:
        """停掉在途的查询；没有结论的留在库里，下次启动接着查。"""
        self._closing = True
        if self._wake is not None:
            self._wake.cancel()
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _confirm(self, key: _Key) -> None:
        case = self._cases[key]
        gap_s = self._retry_gap_s * 2**case.attempts
        case = replace(case, attempts=case.attempts + 1, due_s=self._monotonic() + gap_s)
        self._cases[key] = case
        suspect, last = case.suspect, case.attempts >= self._max
        try:
            fills = await self._info.fetch_fills(
                suspect.row.address, suspect.from_ms, suspect.to_ms + 1, category=_CATEGORY
            )
            # 仓位确实少了却一笔成交都查不到：明细还没入库，过一轮再问，别急着判成「主动平仓」
            if not any(fill.symbol == suspect.row.symbol for fill in fills) and not last:
                _log.info("hl_liq_fills_not_ready", address=key[1], attempts=case.attempts)
                return
            row = hl_calc.confirm_liquidation(suspect, fills)
        except Exception as exc:
            _log.warning(
                "hl_liq_confirm_failed", address=key[1], ts_ms=key[0], attempts=case.attempts,
                gave_up=last, error=type(exc).__name__, detail=str(exc)[:200],
            )  # fmt: skip
            if last:
                self._cases.pop(key, None)
            return
        self._cases.pop(key, None)
        span = self._remember_fills(suspect, fills)
        self._save(row)
        if row.status == "confirmed" and case.change is not None:
            self._save_change(replace(case.change, cause="liq"))
        _log.info(
            "hl_liq_concluded", address=key[1], ts_ms=key[0], status=row.status, method=row.method,
            size_base=row.size_base, price=row.price, ntl_usd=row.ntl_usd, fills=len(fills),
            first_fill_ms=None if span is None else span.first_ms,
            last_fill_ms=None if span is None else span.last_ms,
        )  # fmt: skip

    def _remember_fills(self, suspect: LiqSuspect, fills: Sequence[HlFill]) -> FillSpan | None:
        """记下强平成交的首末时刻；不是强平的没有这样的成交，返回 None。"""
        hits = liquidation_fills(suspect, fills)
        if not hits:
            return None
        span = FillSpan(hits[0].ts_ms, hits[-1].ts_ms)
        spans = {**self._spans, hl_event_id(suspect.row.address, suspect.row.ts_ms): span}
        self._spans = dict(islice(spans.items(), max(0, len(spans) - _MAX_SPANS), None))
        return span
