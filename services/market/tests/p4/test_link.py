"""主循环一侧的适配：没接 P4 时原样放行；接了之后把补丁、新增块与周期带出来。"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any, cast

import pytest

from contract import samples
from market.p4.api import CycleCtx, P4Outputs
from market.p4.link import P4Link
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.p2.pipeline import P2Result
from market.runtime.tuning import Tuning
from netkit import SourceHealth

from .helpers import T0

RANGE, SCORE = samples.build_range_block(), samples.build_score_block()
EVENTS = samples.build_sentinels_block().events
HEALTH = SourceHealth("binance.lsratio", True)


class SpyRuntime:
    def __init__(self, out: P4Outputs | None = None) -> None:
        self.out = out or P4Outputs()
        self.ctx: CycleCtx | None = None
        self.thread: int | None = None
        self.log: list[object] = []
        self.grid_box: Any = None

    async def collect(self, now_ms: int) -> None:
        self.log.append(("collect", now_ms))

    def on_cycle(self, ctx: CycleCtx) -> P4Outputs:
        self.ctx, self.thread = ctx, threading.get_ident()
        return self.out

    def after_publish(self, published: bool) -> None:
        self.log.append(("published", published))

    def health(self) -> tuple[SourceHealth, ...]:
        return (HEALTH,)

    async def aclose(self) -> None:
        self.log.append("closed")


def link(spy: SpyRuntime) -> P4Link:
    runtime: Any = spy
    return P4Link(runtime)


async def value(result: str) -> str:
    await asyncio.sleep(0)
    return result


async def broken() -> str:
    raise RuntimeError("采集编排坏了")


async def test_without_a_runtime_everything_passes_through() -> None:
    idle = P4Link()
    blocks = {"range": RANGE}
    assert await idle.alongside(value("collected"), T0) == "collected"
    out = await idle.augment(T0, blocks, P2Result())
    assert out == blocks
    assert out["range"] is RANGE
    assert idle.cadence_s("range", 60) == 60
    assert idle.health() == ()
    idle.after_publish(True)
    await idle.aclose()


async def test_collecting_runs_alongside_and_returns_the_main_result() -> None:
    spy = SpyRuntime()
    assert await link(spy).alongside(value("collected"), T0) == "collected"
    assert spy.log == [("collect", T0)]


async def test_errors_of_the_main_collection_are_not_hidden() -> None:
    with pytest.raises(RuntimeError, match="采集编排"):
        await link(SpyRuntime()).alongside(broken(), T0)


async def test_blocks_are_patched_and_extended_off_the_event_loop() -> None:
    patched = RANGE.model_copy(update={"rule_version": "p4"})
    spy = SpyRuntime(P4Outputs({"range": patched}, {"score": SCORE}, {"score": 600}))
    p4 = link(spy)
    blocks = {"range": RANGE, "market": samples.build_market_block()}
    step: Any = object()
    out = await p4.augment(T0, blocks, P2Result(step=step, new_events=EVENTS))
    assert list(out) == ["range", "market", "score"]
    assert (out["range"], out["score"]) == (patched, SCORE)
    assert blocks["range"] is RANGE
    assert spy.ctx is not None
    assert (spy.ctx.now_ms, spy.ctx.step, spy.ctx.new_events) == (T0, step, EVENTS)
    assert spy.thread != threading.get_ident()
    assert (p4.cadence_s("score", 1), p4.cadence_s("range", 60)) == (600, 60)


async def test_a_round_without_p2_still_reaches_p4() -> None:
    spy = SpyRuntime()
    await link(spy).augment(T0, {}, None)
    assert spy.ctx is not None
    assert (spy.ctx.step, spy.ctx.new_events) == (None, ())


async def test_the_rest_is_forwarded() -> None:
    spy = SpyRuntime()
    p4 = link(spy)
    p4.after_publish(False)
    await p4.aclose()
    assert spy.log == [("published", False), "closed"]
    assert p4.health() == (HEALTH,)


# ---------------------------------------------------------------- 停机补格
def p2_service() -> Any:
    """只有补格要用到的那几样。"""
    bootstrap = Bootstrap(cast(Any, "runner"), cast(Any, "store"), Tuning())
    return SimpleNamespace(bootstrap=bootstrap, dvol_stale_ms=900_000)


def test_the_hours_of_an_outage_go_into_the_grid_box() -> None:
    taken: list[tuple[Any, ...]] = []
    box = SimpleNamespace(take=lambda *args, **kwargs: taken.append((*args, kwargs)))
    spy = SpyRuntime()
    spy.grid_box = box
    p2 = p2_service()
    link(spy).follow(p2)
    assert p2.bootstrap.on_hour is not None
    p2.bootstrap.on_hour("frame", "out")
    assert taken == [("frame", "out", {"dvol_stale_ms": 900_000})]


def test_nothing_listens_without_a_runtime_or_without_p2() -> None:
    p2 = p2_service()
    P4Link().follow(p2)
    assert p2.bootstrap.on_hour is None
    link(SpyRuntime()).follow(None)
