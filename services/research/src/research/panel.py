"""长历史面板（P4 规格 4.2 / 4.6）：在正式格上逐格重算因子，与线上同一份代码。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Final

from common.logging import get_logger
from quant.asof import AsOf
from quant.exchange import data_hash as hash_files
from quant.factors.panel import BaselineSource, PanelRow, build_row
from quant.factors.registry import unready
from quant.factors.spec import FactorSet
from quant.series import OFFICIAL_STEP_MS, SeriesReader
from quant.stats.effn import overlap_n_eff
from research._factor_sets import research_factor_set
from research._panel_cache import BufferedReader, RollingBaseline
from research._panel_series import fingerprint, used_series
from research._panel_store import Tally, clip_to_data, coverage_gaps, open_panel, save_batches
from research.commands import CommandContext, PanelBuildArgs
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta
from research.storage.runs import RunRecord
from research.storage.series import SeriesRepo
from research.study._rules import study_rules
from research.study.report import ReportHead, finish_run, start_run
from research.study.splits import EMBARGO_H

__all__ = ["build_panel", "panel_id_of", "run_panel_build", "series_data_hash"]

_log = get_logger(__name__)
_ID_HASH_CHARS: Final = 12


def build_panel(
    reader: SeriesReader,
    factors: FactorSet,
    baseline: BaselineSource,
    from_ms: int,
    to_ms: int,
) -> Iterator[PanelRow]:
    """按时刻升序逐格产出面板行；区间两端都含，只在正式格上算。

    每一格都调用 `quant.factors.panel.build_row`（与线上同一份代码）。标准化基线 = 已产出的更早的格
    加上 `baseline` 里 `from_ms` 之前的历史，因此必须按时刻顺序消费，不能并行跳算。

    四条断言必须成立：两次运行逐值相同；截断数据到 T 不改变 T 及之前的格；在 T 之后追加极端假数据
    不改变 T 及之前的格；全部读取经过 `AsOf(strict=True)`。
    """
    first = -(-from_ms // OFFICIAL_STEP_MS) * OFFICIAL_STEP_MS
    rolling = RollingBaseline(baseline, first)
    for t_ms in range(first, to_ms + 1, OFFICIAL_STEP_MS):
        row = build_row(AsOf(reader, t_ms, strict=True), t_ms, factors, rolling)
        rolling.add(row)
        yield row


def series_data_hash(repo: SeriesRepo, symbol: str, factors: FactorSet, to_ms: int) -> str:
    """参与计算的各序列（截至 `to_ms`）的哈希，算法见 `quant.exchange.data_hash`。

    「参与」按因子参数里提到的场所与序列名判断，宁多勿漏（见 `research._panel_series`）。
    """
    addresses = used_series((row.key for row in repo.coverage(symbol)), factors)
    files = [fingerprint(repo, symbol, address, to_ms) for address in addresses]
    digest = hash_files(files)
    _log.info("series_hashed", symbol=symbol, series=len(files), rows=sum(f.rows for f in files),
              to_ms=to_ms, data_hash=digest)  # fmt: skip
    return digest


def panel_id_of(factor_set_version: str, data_hash: str) -> str:
    """默认的面板标识："<因子集版本>-<data_hash 前 12 位>"。"""
    return f"{factor_set_version}-{data_hash[:_ID_HASH_CHARS]}"


def _plan(
    ctx: CommandContext, store: ResearchStore, factors: FactorSet, args: PanelBuildArgs
) -> PanelMeta:
    """定下这次要算的区间、数据版本与面板标识。"""
    symbol = ctx.settings.symbol
    first, last = clip_to_data(store, symbol, study_rules().label, args.from_ms, args.to_ms)
    digest = series_data_hash(store.series, symbol, factors, last)
    version = factors.factor_set_version
    return PanelMeta(
        panel_id=args.panel_id or panel_id_of(version, digest),
        symbol=symbol,
        origin="seed",
        factor_set_version=version,
        data_hash=digest,
        from_ms=first,
        to_ms=last,
        built_ms=ctx.clock.now_ms(),
    )


def _finish(
    ctx: CommandContext,
    store: ResearchStore,
    run: RunRecord,
    meta: PanelMeta,
    factors: FactorSet,
    tally: Tally,
    written: int,
) -> None:
    table = tally.table(factors)
    empty = coverage_gaps(table)
    if empty:
        _log.warning("panel_factors_empty", panel_id=meta.panel_id, factors=empty)
    head = ReportHead(
        n_hypotheses=0,
        holdout_opens=store.runs.holdout_opens(meta.data_hash),
        holdout_opens_all=store.runs.holdout_opens(),
        data_hash=meta.data_hash,
        code_rev=run.code_rev,
        span_ms=(meta.from_ms, meta.to_ms),
        n_bars=tally.cells,
        n_eff=int(overlap_n_eff(tally.cells, EMBARGO_H)),
        market_note=None,
    )
    body = {
        "panel_id": meta.panel_id,
        "factor_set_version": meta.factor_set_version,
        "cells_written": written,
        "factors_not_implemented": list(unready(factors)),
        "coverage": table,
    }
    finish_run(ctx, store, run, head, body)
    _log.info("panel_built", panel_id=meta.panel_id, cells=tally.cells, written=written,
              empty_factors=len(empty))  # fmt: skip


def run_panel_build(ctx: CommandContext, args: PanelBuildArgs) -> int:
    """`panel build` 命令。同名面板只补算缺的格；`data_hash` 变了则拒绝续算。

    区间先收进有行情的那一段。中断后重跑同一条命令即续算，结果与一口气算完逐值相同。

    Raises:
        StorageError: 读写失败或同名面板的数据版本不同。
        StudyError: 区间内一根 K 线都没有。
    """
    factors = research_factor_set()
    store = open_store(ctx.settings.db_url)
    try:
        meta = _plan(ctx, store, factors, args)
        params = {"panel_id": meta.panel_id, "from_ms": meta.from_ms, "to_ms": meta.to_ms}
        run = start_run(ctx, store, "panel", meta.data_hash, params, unseal_holdout=False)
        resumed = open_panel(store, meta, factors)
        reader = BufferedReader(ResearchReader(store.series, meta.symbol))
        rows = build_panel(reader, factors, resumed.baseline, resumed.next_ms, meta.to_ms)
        written = save_batches(store, meta, rows, resumed.tally)
        _finish(ctx, store, run, meta, factors, resumed.tally, written)
    finally:
        store.close()
    return 0
