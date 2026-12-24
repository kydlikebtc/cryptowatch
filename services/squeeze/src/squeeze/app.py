"""把一轮「扫描 → 组信封 → 发布 → 写状态文件 → 按保留期清理」串起来。"""

from __future__ import annotations

from dataclasses import dataclass, field

from common.clock import Clock
from common.logging import get_logger
from contract import SqueezeRules
from squeeze.attribution import BackfillConfig
from squeeze.domain import ExchangeCollector
from squeeze.publisher import Publisher, build_envelopes
from squeeze.scan import ScanBudget, run_scan
from squeeze.status import StatusFile
from squeeze.storage import SqueezeRepo, StorageError

_log = get_logger(__name__)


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
    status: StatusFile = field(default_factory=lambda: StatusFile(None))
    """给容器探活看的状态文件；默认不写。"""


@dataclass(frozen=True, slots=True)
class CycleReport:
    """一轮的结果摘要。"""

    run_id: str
    candidates: int
    published: bool


async def run_cycle(app: App) -> CycleReport:
    """扫描一轮并发布 squeeze 与 core 两个块。

    扫描本身的异常会向上抛（由调度层记录）；发布失败只体现在 `published=False`。
    """
    result = await run_scan(
        app.collectors, app.repo, app.rules, app.clock, app.backfill, budget=app.scan_budget
    )
    envelopes = build_envelopes(result, generated_ms=app.clock.now_ms(), cadence_s=app.cadence_s)
    published = await app.publisher.publish_all(envelopes)
    report = CycleReport(
        run_id=result.squeeze.run.id,
        candidates=len(result.squeeze.candidates),
        published=published,
    )
    app.status.record(now_ms=app.clock.now_ms(), collected=bool(result.scored), published=published)
    _log.info(
        "cycle_done",
        run_id=report.run_id,
        candidates=report.candidates,
        scored_exchanges=list(result.scored),
        published=published,
    )
    _prune(app)
    return report


def _prune(app: App) -> None:
    """按保留期清理旧数据；失败只记日志，下一轮再试（数据已发布，不能因此判这一轮失败）。"""
    if app.retention_ms is None:
        return
    cutoff_ms = app.clock.now_ms() - app.retention_ms
    try:
        app.repo.prune_before(cutoff_ms)
    except StorageError:
        _log.exception("prune_skipped", cutoff_ms=cutoff_ms)
