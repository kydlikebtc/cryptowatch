"""按配置装配 `P4Runtime`。只在启动时调用一次。

失败的影响逐层收窄：某个任务或某组采集源建不起来，只停用它自己；规则文件或表有问题，整个 P4 停用
（返回 None，market 照 P2 的样子跑）。每一种都记 error 日志，不会悄悄少东西。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.config import Settings
from market.p4 import outcomes_job, panel_job, scorer_job, suspect_job
from market.p4.api import P4Deps, P4Job, P4Source, SourceDeps
from market.p4.chain_points import open_chain_points
from market.p4.collectors.lsratio import LsRatioDeps, build_lsratio_sources
from market.p4.feeds import FeedsRules, load_feeds_rules
from market.p4.hooks import P4Runtime
from market.p4.link import P4Link
from market.p4.macro import build as macro_job
from market.p4.macro_watch import MacroWatch
from market.p4.reader import MarketReader, ReaderParams
from market.p4.recorder import Recorder
from market.p4.scheduler import SourceScheduler, Timing
from market.p4.storage import P4Store, open_p4_store
from market.p4.structure_feed import StructureFeed, StructureTiming
from market.p4.structure_fill import GridBox
from market.ports import KlinesHtfSource
from market.rules import MarketRules
from market.rules.structure_model import StructureRules
from market.storage.repo import MarketRepo
from quant.series import HOUR_MS, MINUTE_MS

__all__ = ["JOB_FACTORIES", "P4Inputs", "P4Link", "build_p4_runtime", "connect_p4"]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000

JOB_FACTORIES: Final[tuple[tuple[str, Callable[[Settings, P4Store], P4Job]], ...]] = (
    ("panel", panel_job.build_job),
    ("scorer", scorer_job.build_job),
    ("suspect", suspect_job.build_job),
    ("outcomes", outcomes_job.build_job),
    ("macro", macro_job.build_job),
)
"""五个任务的固定顺序（规格 1.2）。"""


@dataclass(frozen=True, slots=True)
class P4Inputs:
    """装配要用的、运行时已有的对象。

    Attributes:
        structure: P2 的结构规则；没接 P2 时为 None（P4 建立在 P2 之上，也就不接）。
        rest: 运行时的 REST 采集器，从中取能给高周期 K 线的币安；None 表示不建任何采集源
            （测试注入了假采集器时，不能悄悄去连真实的网络）。
    """

    settings: Settings
    rules: MarketRules
    structure: StructureRules | None
    store: MarketRepo
    clock: Clock
    rest: Sequence[object] | None


def _guarded[T](what: str, build: Callable[[], T]) -> T | None:
    try:
        return build()
    except Exception as exc:
        _log.exception("p4_part_disabled", part=what, error=type(exc).__name__)
        return None


def _sources(inputs: P4Inputs, p4: P4Store, feeds: FeedsRules) -> tuple[P4Source, ...]:
    if inputs.rest is None:
        return ()
    settings, clock = inputs.settings, inputs.clock
    binance = next((item for item in inputs.rest if isinstance(item, KlinesHtfSource)), None)
    ls_deps = LsRatioDeps(settings, clock, p4, feeds.lsratio)
    macro_deps = SourceDeps(settings, clock, p4, inputs.store, binance)
    groups: tuple[tuple[str, Callable[[], Sequence[P4Source]]], ...] = (
        ("lsratio", lambda: build_lsratio_sources(ls_deps, settings.symbol)),
        ("macro_sources", lambda: macro_job.build_sources(macro_deps)),
    )
    return tuple(source for name, build in groups for source in _guarded(name, build) or ())


def _jobs(settings: Settings, p4: P4Store) -> tuple[P4Job, ...]:
    built = (
        _guarded(name, lambda make=make: make(settings, p4))  # type: ignore[misc]
        for name, make in JOB_FACTORIES
    )
    return tuple(job for job in built if job is not None)


def _reader_params(inputs: P4Inputs, structure: StructureRules, feeds: FeedsRules) -> ReaderParams:
    return ReaderParams(
        own_min_coverage=structure.bars.min_coverage,
        basis_step_ms=inputs.rules.basis.series_step_min * MINUTE_MS,
        stable_delay_ms=round(feeds.reader.stable_cap_delay_h * HOUR_MS),
    )


def _build(inputs: P4Inputs, structure: StructureRules) -> P4Runtime:
    settings, store = inputs.settings, inputs.store
    feeds = load_feeds_rules(settings.p4_rules_dir)
    p4 = open_p4_store(store, settings.symbol, inputs.clock.now_ms())
    params = _reader_params(inputs, structure, feeds)
    recorder = Recorder(
        store, p4, settings.symbol,
        gap_ms=round(feeds.recorder.gap_cycles * settings.options_interval_s * _MS_PER_S),
    )  # fmt: skip
    timing = StructureTiming(
        settle_ms=settings.p4_panel_settle_s * _MS_PER_S,
        window_ms=feeds.structure.write_window_s * _MS_PER_S,
    )
    grid_box = GridBox(structure)
    structure_feed = StructureFeed(store, p4, structure, timing, grid_box)
    chain = _guarded("chain_points", lambda: open_chain_points(settings.chain_db_url))

    def make_deps(now_ms: int) -> P4Deps:
        reader = MarketReader(store, p4, settings.symbol, now_ms, params, chain)
        return P4Deps(p4, reader, settings.p4_rules_dir, settings, store)

    sources = _sources(inputs, p4, feeds)
    schedule = Timing(
        wait_s=settings.interval_s * feeds.collect.wait_share,
        retry_s=feeds.collect.retry_s,
        slack_ms=settings.interval_s * _MS_PER_S // 2,
    )
    jobs = _jobs(settings, p4)
    _log.info(
        "p4_runtime_built",
        feeds_version=feeds.rule_version,
        sources=[source.name for source in sources],
        jobs=[job.name for job in jobs],
        chain_points=chain is not None,
    )
    return P4Runtime(
        scheduler=SourceScheduler(sources, schedule),
        feeds=(
            ("recorder", lambda ctx, reader: recorder.run(ctx)),
            ("structure_feed", structure_feed.run),
        ),
        jobs=jobs,
        make_deps=make_deps,
        macro_watch=MacroWatch(p4),
        grid_box=grid_box,
    )


def build_p4_runtime(inputs: P4Inputs) -> P4Runtime | None:
    """装配 P4；`MARKET_P4_ENABLED=false`、没接 P2、或装配失败时返回 None。不抛异常。"""
    structure = inputs.structure
    if not inputs.settings.p4_enabled or structure is None:
        _log.info("p4_disabled", enabled=inputs.settings.p4_enabled, p2=structure is not None)
        return None
    return _guarded("p4", lambda: _build(inputs, structure))


def connect_p4(inputs: P4Inputs) -> P4Link:
    """运行时启动时调用：装配 P4 并包成主循环用的适配对象。不抛异常。"""
    return P4Link(build_p4_runtime(inputs))
