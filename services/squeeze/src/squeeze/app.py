"""把一轮「扫描 → 组信封 → 发布 → 写状态文件 → 按保留期清理」串起来。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from contract import CoreBlock, SqueezeRules
from squeeze.attribution import BackfillConfig
from squeeze.collecting import ScanBudget
from squeeze.domain import ExchangeCollector
from squeeze.publisher import Publisher, build_core_envelope, build_envelopes
from squeeze.scan import SourcesDownError, run_scan
from squeeze.status import StatusFile
from squeeze.storage import SqueezeRepo, StorageError

_log = get_logger(__name__)

OUTAGE_RETRY_S: Final = 60.0
"""一所都没采到时隔多久再试：主机刚醒、网络还没通时，等满一个周期太久。

不会突破限流预算：令牌桶与封禁记录跟着采集器跨轮保留，重试照样排队，封禁期内一个请求都不出网。
"""


@dataclass(frozen=True, slots=True)
class ArchiveConfig:
    """打分输入与每轮价格的留存（见 `squeeze.inputs`）。"""

    inputs_interval_s: int = 0
    """打分输入最多多久留存一份；0 为不留存。"""
    inputs_keep_ms: int | None = None
    """打分输入保留多久；None 表示不清理留存。"""
    prices_keep_ms: int = 0
    """每一轮的价格都保留这么久，之后只留与打分输入同一时刻的那些。"""


@dataclass(frozen=True, slots=True)
class App:
    """一轮扫描需要的全部依赖。"""

    collectors: tuple[ExchangeCollector, ...]
    repo: SqueezeRepo
    rules: SqueezeRules
    clock: Clock
    publisher: Publisher
    cadence_s: int
    backfill: BackfillConfig
    scan_budget: ScanBudget = field(default_factory=ScanBudget)
    retention_ms: int | None = None
    """runs / signals / 归因结果保留多久（毫秒）；None 表示不清理。"""
    archive: ArchiveConfig = field(default_factory=ArchiveConfig)
    """原始数据的留存；默认只留每轮价格、不清理。"""
    status: StatusFile = field(default_factory=lambda: StatusFile(None))
    """给容器探活看的状态文件；默认不写。"""
    mark: Callable[[str], None] = lambda _stage: None
    """每做完一步调用一次；看门狗报告卡死时用它说明卡在哪一步之后。"""


@dataclass(frozen=True, slots=True)
class CycleReport:
    """一轮的结果摘要。"""

    run_id: str | None
    """扫描记录的 id；一所都没采到的那轮不落库，为 None。"""
    candidates: int
    published: bool
    """该发的块是否都发出去了；一所都没采到时只该发 core。"""
    collected: bool
    """是否至少有一个交易所采到了数据。"""


async def run_round(app: App) -> float | None:
    """给调度用的一轮；返回想提前到几秒后重试，None 为按周期来。"""
    report = await run_cycle(app)
    return None if report.collected else OUTAGE_RETRY_S


async def run_cycle(app: App) -> CycleReport:
    """扫描一轮并发布 squeeze 与 core 两个块。

    扫描本身的异常会向上抛（由调度层记录）；发布失败只体现在 `published=False`。
    """
    try:
        result = await run_scan(
            app.collectors,
            app.repo,
            app.rules,
            app.clock,
            app.backfill,
            budget=app.scan_budget,
            inputs_interval_s=app.archive.inputs_interval_s,
        )
    except SourcesDownError as down:
        return await _report_outage(app, down.core)
    app.mark("scan")
    envelopes = build_envelopes(result, generated_ms=app.clock.now_ms(), cadence_s=app.cadence_s)
    published = await app.publisher.publish_all(envelopes)
    app.mark("publish")
    report = CycleReport(
        run_id=result.squeeze.run.id,
        candidates=len(result.squeeze.candidates),
        published=published,
        collected=True,
    )
    app.status.record(now_ms=app.clock.now_ms(), collected=True, published=published)
    _log.info(
        "cycle_done",
        run_id=report.run_id,
        candidates=report.candidates,
        scored_exchanges=list(result.scored),
        published=published,
    )
    _prune(app)
    app.mark("prune")
    return report


async def _report_outage(app: App, core: CoreBlock) -> CycleReport:
    """一所都没采到：只发数据源状态，不发 squeeze 块。

    空榜单会冲掉页面上的那一份。留着的旧榜单生成时刻不变，断开久了页面照样标「数据延迟」
    「数据过期」；数据源断开则立刻看得到。
    """
    now_ms = app.clock.now_ms()
    envelope = build_core_envelope(core, generated_ms=now_ms, cadence_s=app.cadence_s)
    published = await app.publisher.publish(envelope)
    app.mark("publish_core")
    status = app.status.record(now_ms=app.clock.now_ms(), collected=False, published=published)
    _log.warning(
        "cycle_without_data",
        sources_down=[h.source for h in core.data_health],
        core_published=published,
        last_collected_ms=status.collected_ms,
    )
    return CycleReport(run_id=None, candidates=0, published=published, collected=False)


def _prune(app: App) -> None:
    """按保留期清理旧数据；失败只记日志，下一轮再试（数据已发布，不能因此判这一轮失败）。"""
    now_ms = app.clock.now_ms()
    if app.retention_ms is not None:
        cutoff_ms = now_ms - app.retention_ms
        try:
            app.repo.prune_before(cutoff_ms)
        except StorageError:
            _log.exception("prune_skipped", cutoff_ms=cutoff_ms)
    if app.archive.inputs_keep_ms is not None:
        inputs_before_ms = now_ms - app.archive.inputs_keep_ms
        try:
            app.repo.archive.prune(
                inputs_before_ms=inputs_before_ms,
                prices_before_ms=now_ms - app.archive.prices_keep_ms,
            )
        except StorageError:
            _log.exception("archive_prune_skipped", inputs_before_ms=inputs_before_ms)
