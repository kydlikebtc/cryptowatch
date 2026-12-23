"""宏观接线任务（规格第 8 节 / 9.4）：替换 `macro` 块里已接入的条目与 `range` 块的 `E_btc_qqq`。

两半只通过数据库交换数据：

- `build_sources`：每个来源一个 `P4Source`，在事件循环线程里采集并落库（`gate.py`、`pulls.py`）；
- `build_job`：计算线程里每轮从库里取数，拼出 `macro` 块（`assemble.py`）、维护日历与
  `cal.next_high_ms`（`keeper.py`）、算助推因子（`booster.py`）。

隔离：一个来源建不起来或采集失败，只有它自己的条目标不可用；宏观条目与助推因子互不影响。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Final

from pydantic import BaseModel

from common.logging import get_logger
from contract import MacroBlock, RangeBlock
from market.config import Settings
from market.domain import BarHtf, HtfInterval, MarketKind
from market.p4.api import CycleCtx, JobResult, P4Deps, P4Source, SourceDeps
from market.p4.macro.assemble import MacroAssembler
from market.p4.macro.booster import QqqBooster, build_booster
from market.p4.macro.calendar import CalendarView
from market.p4.macro.gate import GatedSource, Pull
from market.p4.macro.keeper import CalendarKeeper
from market.p4.macro.pulls import CalendarPull, OnchainPull, QqqPull
from market.p4.macro.setup import MacroSetup, load_setup
from market.p4.macro.sources import MacroSources, build_macro_sources
from market.p4.macro.state import MacroState, SourceStatus
from market.p4.macro.transport import MacroHttp
from market.p4.macro.wiring_rules import PaceRules
from market.p4.storage import P4Store
from netkit import CollectorError

__all__ = ["MacroJob", "build_job", "build_sources"]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000


# ------------------------------------------------------------------ 任务
class MacroJob:
    """每轮都跑：运行时不留上一轮的补丁，`range` 又是每轮都发布。重活由各部分按自己的游标省掉。"""

    name = "macro"

    def __init__(
        self, assembler: MacroAssembler, keeper: CalendarKeeper, booster: QqqBooster | None
    ) -> None:
        self._assembler = assembler
        self._keeper = keeper
        self._booster = booster

    def due(self, now_ms: int) -> bool:
        """恒为 True。"""
        return True

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        """给本轮要发布的 `macro` / `range` 打补丁；某一半出意外就保留原块，不连累另一半。"""
        macro, structure = ctx.blocks.get("macro"), ctx.blocks.get("range")
        view = self._view(ctx.now_ms, fresh=macro is not None)
        fresh: dict[str, BaseModel | None] = {}
        if isinstance(macro, MacroBlock):
            fresh["macro"] = _guard(
                "items", lambda: self._assembler.assemble(macro, view, ctx.now_ms, deps)
            )
        if (booster := self._booster) is not None and isinstance(structure, RangeBlock):
            fresh["range"] = _guard(
                "booster", lambda: booster.patch(structure, ctx.now_ms, deps.reader)
            )
        return JobResult(patched={n: block for n, block in fresh.items() if block is not None})

    def _view(self, now_ms: int, *, fresh: bool) -> CalendarView | None:
        return _guard("calendar", lambda: self._keeper.view(now_ms, fresh=fresh))


def _guard[T](part: str, run: Callable[[], T]) -> T | None:
    try:
        return run()
    except Exception as exc:
        _log.exception("macro_job_part_failed", part=part, error=type(exc).__name__)
        return None


def build_job(settings: Settings, store: P4Store) -> MacroJob:
    """启动时调用一次：读规则文件、从 `store` 恢复游标都放在这里。

    抛出的异常只让这一个任务停用（记 error 日志），不影响服务启动。
    """
    setup = load_setup(settings)
    booster = build_booster(setup, settings)
    _log.info("macro_job_built", rule_version=setup.rules.rule_version,
              wiring_version=setup.wiring.rule_version, sources=list(setup.options.sources),
              booster=booster is not None)  # fmt: skip
    return MacroJob(MacroAssembler(setup), CalendarKeeper(setup, store), booster)


# ------------------------------------------------------------------ 采集源
class _NoBinance:
    """没有装配币安采集器时的替身：直接报不可用，纳指代理就走备用场所。"""

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        raise CollectorError("没有装配币安采集器")


@dataclass(frozen=True, slots=True)
class _Kit:
    """建采集源共用的东西。"""

    setup: MacroSetup
    deps: SourceDeps
    state: MacroState


def build_sources(deps: SourceDeps) -> tuple[P4Source, ...]:
    """宏观的采集源，每个来源一个（调度、隔离、重试由运行时管）；启动时调用一次。

    没启用的来源不建、不请求。某一个建不起来（如联系方式写错）只停用它自己；规则文件有误才抛异常，
    那时宏观采集整组停用（记 error 日志），不影响服务启动。
    """
    kit = _Kit(load_setup(deps.settings), deps, MacroState(deps.store))
    built = tuple(
        source for name in kit.setup.options.sources if (source := _isolated(name, kit)) is not None
    )
    _log.info("macro_sources_wired", requested=list(kit.setup.options.sources),
              built=[source.name for source in built])  # fmt: skip
    return built


def _isolated(name: str, kit: _Kit) -> GatedSource | None:
    """单独建一个来源；失败记日志与状态并返回 None。"""
    try:
        return _build_one(name, kit)
    except Exception as exc:
        _log.exception("macro_source_disabled", source=name, error=type(exc).__name__)
        reason = kit.setup.wiring.build_failed_reason
        kit.state.record(name, SourceStatus(False, kit.deps.clock.now_ms(), reason))
        return None


def _build_one(name: str, kit: _Kit) -> GatedSource | None:
    """没有联系方式的 `bls` 返回 None（装配函数已记告警），一个请求都不会发。"""
    deps, setup = kit.deps, kit.setup
    parts = build_macro_sources(
        MacroHttp(deps.settings, deps.clock), replace(setup.options, sources=(name,)), setup.rules,
        deps.binance if deps.binance is not None else _NoBinance(),
    )  # fmt: skip
    found = _pull(name, parts, kit)
    if found is None:
        return None
    pull, pace = found
    slack_ms = deps.settings.interval_s * _MS_PER_S // 2
    return GatedSource(name, pull, pace, kit.state, slack_ms=slack_ms)


def _pull(name: str, parts: MacroSources, kit: _Kit) -> tuple[Pull, PaceRules] | None:
    deps, setup = kit.deps, kit.setup
    paces, options = setup.wiring.paces, setup.options
    if parts.qqq is not None:
        qqq = QqqPull(parts.qqq, deps.market, setup.wiring, interval_s=options.interval_s)
        return qqq, paces.qqq
    if parts.bitview is not None:
        onchain = OnchainPull(parts.bitview, deps.clock, deps.store, setup.rules.onchain,
                              setup.wiring, interval_s=options.interval_s)  # fmt: skip
        return onchain, paces.onchain
    source = parts.calendars.get(name)
    if source is None:
        return None
    agenda = CalendarPull(source, kit.state, setup.fallback, setup.rules.calendar,
                          interval_s=options.calendar_interval_s)  # fmt: skip
    return agenda, paces.calendar
