"""主循环与 `P4Runtime` 之间的一层薄适配：把「没接 P4」的分支收在这里，主循环只多几行调用。

`runtime` 为 None（开关关闭、没接 P2、装配失败）时每个方法都原样放行，主循环的行为与 P2 完全一致。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping
from dataclasses import replace
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from common.logging import get_logger
from contract.macro import MacroEvent
from market.p4.hooks import CycleCtx, P4Runtime
from netkit import SourceHealth

if TYPE_CHECKING:  # 只用来标注；运行时导入会与 market.runtime 成环
    from market.runtime.p2.pipeline import P2Result
    from market.runtime.p2.service import P2Service

__all__ = ["P4Link"]

_log = get_logger(__name__)


class P4Link:
    """主循环持有的对象；`runtime` 的任何失败都不会从这里传出去（见 `P4Runtime`）。"""

    def __init__(self, runtime: P4Runtime | None = None) -> None:
        self._runtime = runtime
        self._cadences: Mapping[str, int] = MappingProxyType({})

    def follow(self, p2: P2Service | None) -> None:
        """启动时调用一次：P2 停机补算走过的整点交给 P4 补格；没接 P4 或没接 P2 时什么都不做。"""
        box = None if self._runtime is None else self._runtime.grid_box
        if box is None or p2 is None:
            return
        listener = partial(box.take, dvol_stale_ms=p2.dvol_stale_ms)
        p2.bootstrap = replace(p2.bootstrap, on_hour=listener)
        _log.info("p4_follows_p2_restore", dvol_stale_ms=p2.dvol_stale_ms)

    async def alongside[T](self, collecting: Awaitable[T], now_ms: int) -> T:
        """与 P1 / P2 的采集并行地跑 P4 采集；返回前者的结果，前者的异常照常抛出。"""
        if self._runtime is None:
            return await collecting
        collected, _ = await asyncio.gather(collecting, self._runtime.collect(now_ms))
        return collected

    async def augment(
        self, now_ms: int, blocks: Mapping[str, Any], p2: P2Result | None
    ) -> dict[str, Any]:
        """在计算线程里跑 P4 的一轮，返回套好补丁、加上新增块之后要发布的块。"""
        if self._runtime is None:
            return dict(blocks)
        ctx = CycleCtx(
            now_ms=now_ms,
            blocks=MappingProxyType(dict(blocks)),
            step=None if p2 is None else p2.step,
            new_events=() if p2 is None else p2.new_events,
            catching_up=p2 is not None and p2.catching_up,
        )
        out = await asyncio.to_thread(self._runtime.on_cycle, ctx)
        self._cadences = out.cadences
        return {**blocks, **out.patched, **out.extra}

    def cadence_s(self, name: str, default_s: int) -> int:
        """信封里的周期：P4 新增的块用它自己给的，其余沿用 `default_s`。"""
        return self._cadences.get(name, default_s)

    def after_publish(self, published: bool) -> None:
        """把本轮发布的成败告诉 P4（没发成的新增块下一轮再带上）。"""
        if self._runtime is not None:
            self._runtime.after_publish(published)

    def health(self) -> tuple[SourceHealth, ...]:
        """P4 采集源的健康条目。"""
        return () if self._runtime is None else self._runtime.health()

    def macro_events(self) -> tuple[MacroEvent, ...] | None:
        """日历上的事件（宏观哨兵用）；没接 P4、或还没出过带日程的宏观块为 None。"""
        return None if self._runtime is None else self._runtime.macro_events()

    async def aclose(self) -> None:
        """停掉 P4 的后台采集；可重复调用。"""
        if self._runtime is not None:
            await self._runtime.aclose()
