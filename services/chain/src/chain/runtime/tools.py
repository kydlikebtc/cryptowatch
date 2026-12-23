"""一次性命令的实现：回补、种子导入、批次回放、清算带校准、冒烟、权重占用报告。

每个函数返回一份可以直接写成 JSON 的报告；怎么输出、退出码是多少由 `chain.runtime.cli` 决定。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from chain.calc import cex as cex_calc
from chain.calc import liq_est as liq_calc
from chain.calc.cex import CexHour
from chain.calc.liq_est import Bucket5m, CalibrationInputs
from chain.collectors import cex as cex_sources
from chain.collectors import hl as hl_sources
from chain.collectors.cex.backfill import run_cex_backfill
from chain.config import Settings
from chain.domain import CexVenue
from chain.errors import ConfigError
from chain.ports import CexCollector, ChainStore, MarketReader
from chain.rules import ChainRules
from chain.runtime import states
from chain.runtime.budget_log import build_budget_report
from chain.runtime.cex_part import load_hours
from chain.runtime.liq_part import load_buckets
from chain.runtime.parts import HlSources
from chain.runtime.seed import load_seed_file
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, S_MS, Tuning, floor_to
from chain.universe import UniverseRunner, UniverseSink, WeightBudget
from common.clock import Clock
from common.logging import get_logger

__all__ = [
    "Report",
    "ToolError",
    "backfill",
    "budget_report",
    "calibrate_liq_est",
    "import_seeds",
    "replay_cex",
    "smoke",
]

_log = get_logger(__name__)


class ToolError(Exception):
    """命令做不下去：缺数据、输入文件不对；消息直接给用户看。"""


@dataclass(frozen=True, slots=True)
class Report:
    """一个命令的结果。`body` 可以直接写成 JSON。"""

    ok: bool
    body: dict[str, Any]


# ---------------------------------------------------------------- 取数类
async def backfill(
    collectors: Sequence[CexCollector],
    store: ChainStore,
    symbol: str,
    clock: Clock,
    stop: asyncio.Event,
) -> Report:
    """补齐 CEX 历史（规格 3.3）；可重复执行。被信号打断算正常退出，有分片失败才算失败。"""
    report = await run_cex_backfill(collectors, store, symbol, clock=clock, stop=stop)
    body = {
        "complete": report.complete,
        "points": report.points,
        "failed_chunks": report.failed,
        "series": [{**asdict(item), "complete": item.complete} for item in report.series],
    }
    return Report(report.failed == 0, body)


async def smoke(settings: Settings, rules: ChainRules, clock: Clock) -> Report:
    """对每个外部接口各发一次最小请求；HL 停用时只查 CEX。"""
    budget = WeightBudget(rules.universe.budget, clock)
    jobs = [cex_sources.smoke(settings, rules.cex, clock)]
    if settings.hl_enabled:
        jobs.insert(0, hl_sources.smoke(settings, budget, clock))
    results = [item for found in await asyncio.gather(*jobs) for item in found]
    for item in results:
        log = _log.info if item.ok else _log.error
        log("smoke_check", name=item.name, ok=item.ok, detail=item.detail, ms=item.latency_ms)
    failed = [item.name for item in results if not item.ok]
    body = {
        "checked": len(results), "failed": failed, "results": [asdict(item) for item in results]
    }  # fmt: skip
    return Report(bool(results) and not failed, body)


async def import_seeds(
    path: Path,
    *,
    symbol: str,
    sources: HlSources,
    sink: UniverseSink,
    store: ChainStore,
    rules: ChainRules,
    clock: Clock,
) -> Report:
    """登记种子地址；不发请求，核对由常驻服务下次启动时排队做。

    Raises:
        ConfigError: 规则文件没有启用种子。
        chain.runtime.seed.SeedError: 文件不合格。
        chain.errors.StorageError: 读写库失败。
    """
    if not rules.universe.seed.enabled:
        raise ConfigError(
            "规则文件没有启用种子：先确认数据集的许可，再把 hl_universe 的 seed.enabled 设为 true "
            "并填写署名文案 seed.attribution（用 CHAIN_RULES_DIR 指向改过的规则文件）"
        )
    addresses = await asyncio.to_thread(load_seed_file, path)
    runner = UniverseRunner(
        symbol=symbol, info=sources.info, stream=sources.stream, leaderboard=sources.leaderboard,
        store=store, budget=sources.budget, rules=rules.universe, profile_rules=rules.profiles,
        clock=clock, sink=sink,
    )  # fmt: skip
    added = await runner.import_addresses(addresses)
    return Report(True, {"file": str(path), "addresses": len(addresses), "added": added})


# ---------------------------------------------------------------- 只读历史类（同步，不连网）
def replay_cex(
    market: MarketReader,
    store: ChainStore,
    venues: Sequence[CexVenue],
    symbol: str,
    *,
    days: int,
    now_ms: int,
    rules: ChainRules,
    tuning: Tuning,
) -> Report:
    """逐所从空状态回放近 `days` 天，给出基线、批次数量、方向不明占比与留存衰减。"""
    end_ms = floor_to(now_ms, HOUR_MS)
    start_ms = end_ms - days * DAY_MS
    found: dict[str, Any] = {}
    for venue in venues:
        hours: list[CexHour] = []
        for lo in range(start_ms, end_ms, tuning.rebuild_chunk_h * HOUR_MS):
            hi = min(end_ms, lo + tuning.rebuild_chunk_h * HOUR_MS)
            hours += load_hours(market, store, venue, symbol, lo, hi, rules.cex)
        found[venue] = asdict(cex_calc.replay_venue(hours, rules.cex)) if hours else None
    empty = [venue for venue, result in found.items() if result is None]
    if empty:
        _log.warning("cex_replay_no_data", venues=empty, days=days)
    body = {
        "symbol": symbol, "days": days, "from_ms": start_ms, "to_ms": end_ms,
        "rule_version": rules.cex.rule_version, "venues": found,
    }  # fmt: skip
    return Report(len(empty) < len(found), body)


def calibrate_liq_est(
    market: MarketReader,
    store: ChainStore,
    venues: Sequence[CexVenue],
    symbol: str,
    *,
    days: int | None,
    now_ms: int,
    rules: ChainRules,
    tuning: Tuning,
) -> Report:
    """在历史上校准清算估算模型并把结果存进库；常驻服务下一次计算就会用上。

    Args:
        days: 缺省 = 拟合 + 检验的天数，加上模型窗口要的预热。

    Raises:
        ToolError: 这段时间没有任何行情。
    """
    liq_rules = rules.liq_est
    warm_days = math.ceil(max(p.window_h for p in liq_rules.profiles.values()) * HOUR_MS / DAY_MS)
    span = days or liq_rules.calibration.train_days + liq_rules.calibration.test_days + warm_days
    end_ms = floor_to(now_ms, HOUR_MS)
    start_ms = end_ms - span * DAY_MS
    names = tuple(venues)
    buckets: list[Bucket5m] = []
    for lo in range(start_ms, end_ms, tuning.rebuild_chunk_h * HOUR_MS):
        hi = min(end_ms, lo + tuning.rebuild_chunk_h * HOUR_MS)
        buckets += load_buckets(market, store, names, symbol, lo, hi, liq_rules)
    if not buckets:
        raise ToolError(f"近 {span} 天没有任何行情：检查 CHAIN_MARKET_DB_URL，并先跑一次 backfill")
    result = liq_calc.calibrate(
        CalibrationInputs(
            symbol=symbol,
            now_ms=now_ms,
            buckets=tuple(buckets),
            mmr=liq_calc.mmr_by_venue(store.mmr_tiers(symbol), names, liq_rules),
            liq_minutes=market.liq_minutes(symbol, start_ms, end_ms),
            liq_orders=store.liq_orders(symbol, start_ms, end_ms),
        ),
        liq_rules,
    )
    states.save(
        store, states.KEY_CALIBRATION, result, rule_version=result.rule_version,
        cursor_ms=end_ms, now_ms=now_ms,
    )  # fmt: skip
    _log.info("liq_calibration_saved", status=result.status, days=result.days, lift=result.lift,
              spearman=result.spearman, reasons=result.reasons)  # fmt: skip
    return Report(True, {"symbol": symbol, "from_ms": start_ms, "to_ms": end_ms, **asdict(result)})


def budget_report(store: ChainStore, *, hours: float, now_ms: int, rules: ChainRules) -> Report:
    """近 `hours` 小时逐分钟的 HL 权重占用（规格 5.1）。"""
    end_ms = floor_to(now_ms, MINUTE_MS)
    start_ms = end_ms - floor_to(round(hours * 3600 * S_MS), MINUTE_MS)
    rows = store.budget_minutes(start_ms, end_ms)
    limit = rules.universe.budget.server_limit_per_min
    return Report(True, build_budget_report(rows, start_ms, end_ms, limit_per_min=limit))
