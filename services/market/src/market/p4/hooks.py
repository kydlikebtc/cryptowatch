"""`P4Runtime`：market 运行时接 P4 的唯一入口（规格 1.2）。

`collect`、`on_cycle` 以及其余方法**都不向外抛异常**：P4 任何一部分失败只丢它自己
（记日志、进 `P4Outputs.failed`），P1 / P2 的块照常发布。

一轮的顺序：期权派生量记录 → 结构序列 → 五个任务（面板 → 评分 → 疑似拐点 → 事后表现 → 宏观）。
任务的写法见 `market.p4.api`；装配在 `market.p4.wiring`。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Protocol

from pydantic import BaseModel

from common.logging import get_logger
from contract import BLOCK_SPECS
from contract.macro import MacroEvent
from market.p4.api import (
    EXTRA_BLOCKS,
    PATCHED_BLOCKS,
    CycleCtx,
    JobResult,
    P4Deps,
    P4Job,
    P4Outputs,
)
from market.p4.macro_watch import MacroWatch
from market.p4.scheduler import SourceScheduler
from market.p4.structure_fill import GridBox
from netkit import SourceHealth
from quant.series import SeriesReader

__all__ = ["CycleCtx", "Feed", "P4Outputs", "P4Runtime"]

_log = get_logger(__name__)
_WHOLE = "p4"
_MS_PER_S = 1000


class Feed(Protocol):
    """任务之前跑的记录器：只写库，不出块。返回写入的点数。"""

    def __call__(self, ctx: CycleCtx, reader: SeriesReader) -> int: ...


@dataclass(frozen=True, slots=True)
class _Extra:
    payload: BaseModel
    cadence_s: int


def _checked(name: str, payload: BaseModel) -> BaseModel:
    """按契约重新校验一遍；类型不对或内容不合法抛 `ValueError`。"""
    expected = BLOCK_SPECS[name].payload_type
    if type(payload) is not expected:
        raise ValueError(f"块 {name} 应为 {expected.__name__}，实际是 {type(payload).__name__}")
    return expected.model_validate(payload.model_dump(mode="json"))


def _accept(
    result: JobResult, blocks: Mapping[str, BaseModel]
) -> tuple[dict[str, BaseModel], dict[str, _Extra]]:
    """检查一个任务的产出；有一项不合规就抛 `ValueError`，整份作废。"""
    unknown = (set(result.patched) - PATCHED_BLOCKS) | (set(result.extra) - EXTRA_BLOCKS)
    stray = set(result.cadences) - set(result.extra)
    if unknown or stray:
        raise ValueError(f"不允许的块名: {sorted(unknown | stray)}")
    patched = {n: _checked(n, p) for n, p in result.patched.items() if n in blocks}
    extra: dict[str, _Extra] = {}
    for name, payload in result.extra.items():
        cadence_s = result.cadences.get(name, BLOCK_SPECS[name].default_cadence_s)
        if type(cadence_s) is not int or cadence_s <= 0:
            raise ValueError(f"块 {name} 的周期必须是正整数: {cadence_s!r}")
        extra[name] = _Extra(_checked(name, payload), cadence_s)
    return patched, extra


class P4Runtime:
    """`on_cycle` 在计算线程里调用，其余方法在事件循环线程里。

    主循环保证同一时刻只有一轮在跑，所以不加锁。
    """

    def __init__(
        self,
        *,
        scheduler: SourceScheduler,
        feeds: Sequence[tuple[str, Feed]],
        jobs: Sequence[P4Job],
        make_deps: Callable[[int], P4Deps],
        monotonic: Callable[[], float] = time.monotonic,
        macro_watch: MacroWatch | None = None,
        grid_box: GridBox | None = None,
    ) -> None:
        """
        Args:
            feeds: （名字, 记录器），按顺序在任务之前跑。
            jobs: 按固定顺序登记的任务。
            make_deps: 本轮时刻 → 任务依赖；每轮调用一次，读取器因此每轮是新的一份快照。
            macro_watch: 记住日历事件的地方（宏观哨兵用）；None 表示不记。
            grid_box: 结构序列的补格信箱；P2 的停机补算往里放（见 `P4Link.follow`）。
        """
        self.grid_box = grid_box
        self._scheduler = scheduler
        self._feeds = tuple(feeds)
        self._jobs = tuple(jobs)
        self._make_deps = make_deps
        self._monotonic = monotonic
        self._macro_watch = macro_watch
        self._unsent: dict[str, _Extra] = {}

    async def collect(self, now_ms: int) -> None:
        """拉到期的 P4 采集源；只等一小会儿，慢的留在后台。"""
        try:
            await self._scheduler.collect(now_ms)
        except Exception as exc:
            _log.exception("p4_collect_failed", now_ms=now_ms, error=type(exc).__name__)

    def on_cycle(self, ctx: CycleCtx) -> P4Outputs:
        """每个主周期调用一次；各任务自己判断是否到期。"""
        try:
            return self._run(ctx)
        except Exception as exc:
            _log.exception("p4_cycle_failed", now_ms=ctx.now_ms, error=type(exc).__name__)
            return P4Outputs(failed=(_WHOLE,))

    def after_publish(self, published: bool) -> None:
        """本轮发布的结果：没全部发出去时新增块留着，下一轮再带上。"""
        if published:
            self._unsent = {}

    def health(self) -> tuple[SourceHealth, ...]:
        """P4 各采集源的健康。"""
        return self._scheduler.health()

    def macro_events(self) -> tuple[MacroEvent, ...] | None:
        """日历上的事件（含刚过去不到一天的）；还没出过带日程的宏观块为 None。"""
        return None if self._macro_watch is None else self._macro_watch.events

    async def aclose(self) -> None:
        """停掉后台采集、释放连接；可重复调用。"""
        await self._scheduler.aclose()

    # ------------------------------------------------------------ 一轮
    def _guard[T](self, name: str, run: Callable[[], T], failed: list[str]) -> T | None:
        """跑一部分；抛异常就记日志、记名字、返回 None。"""
        started_s = self._monotonic()
        try:
            return run()
        except Exception as exc:
            failed.append(name)
            _log.exception("p4_part_failed", part=name, error=type(exc).__name__)
            return None
        finally:
            took_ms = round((self._monotonic() - started_s) * _MS_PER_S)
            _log.debug("p4_part_done", part=name, took_ms=took_ms)

    def _run(self, ctx: CycleCtx) -> P4Outputs:
        started_s = self._monotonic()
        deps, failed, ran = self._make_deps(ctx.now_ms), list[str](), list[str]()
        written = {
            name: self._guard(name, lambda feed=feed: feed(ctx, deps.reader), failed)  # type: ignore[misc]
            for name, feed in self._feeds
        }
        patched: dict[str, BaseModel] = {}
        for job in self._jobs:
            current = replace(ctx, blocks=MappingProxyType({**ctx.blocks, **patched}))
            accepted = self._guard(job.name, lambda j=job, c=current: self._job(j, c, deps), failed)  # type: ignore[misc]
            if accepted is None:
                continue
            ran.append(job.name)
            patched = {**patched, **accepted[0]}
            self._unsent = {**self._unsent, **accepted[1]}
        self._note_macro(patched.get("macro", ctx.blocks.get("macro")), ctx.now_ms, failed)
        _log.info(
            "p4_cycle_done", now_ms=ctx.now_ms, written=written, ran=ran, failed=failed,
            patched=sorted(patched), extra=sorted(self._unsent),
            took_ms=round((self._monotonic() - started_s) * _MS_PER_S),
        )  # fmt: skip
        return P4Outputs(
            patched=MappingProxyType(patched),
            extra=MappingProxyType({n: e.payload for n, e in self._unsent.items()}),
            cadences=MappingProxyType({n: e.cadence_s for n, e in self._unsent.items()}),
            failed=tuple(failed),
        )

    def _note_macro(self, block: BaseModel | None, now_ms: int, failed: list[str]) -> None:
        """把本轮要发布的宏观块记进日历记忆；P2 在 P4 之前跑，下一轮才用得上。"""
        watch = self._macro_watch
        if watch is not None:
            self._guard("macro_watch", lambda: watch.note(block, now_ms), failed)

    @staticmethod
    def _job(
        job: P4Job, ctx: CycleCtx, deps: P4Deps
    ) -> tuple[dict[str, BaseModel], dict[str, _Extra]] | None:
        """没到期返回 None。"""
        return _accept(job.run(ctx, deps), ctx.blocks) if job.due(ctx.now_ms) else None
