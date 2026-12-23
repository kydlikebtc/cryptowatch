"""面板的断点续算、分批落库与覆盖统计。

续算规则：同名面板必须是同一份数据、同一个起点；从**第一个缺的格**起全部重算到末尾，因为后面每一格的
标准化基线都要用到它。所以「中断后续算」与「一口气算完」逐值相同。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import batched
from typing import Any, Final

from common.logging import get_logger
from quant.factors.panel import NoBaseline, PanelRow
from quant.factors.spec import FactorSet
from quant.series import DAY_MS, OFFICIAL_STEP_MS, TF_MS
from research._panel_cache import RollingBaseline
from research.errors import StorageError, StudyError
from research.storage.engine import ResearchStore
from research.storage.panels import PanelMeta, PanelRepo
from research.study._rules import LabelRules

__all__ = ["Resumed", "Tally", "clip_to_data", "coverage_gaps", "open_panel", "save_batches"]

_log = get_logger(__name__)
_BATCH_CELLS: Final = 180
"""一批多少格（30 天）：中断最多丢这么多，也是进度日志的间隔。"""
_READ_MS: Final = 180 * DAY_MS


def clip_to_data(
    store: ResearchStore, symbol: str, label: LabelRules, from_ms: int, to_ms: int
) -> tuple[int, int]:
    """把区间收进有行情的那一段，并向内对齐到正式格。

    不收的话，没有数据的格也会占名额：留出集按格数取最后 20%，前面多出几年空格就会切错位置。

    Args:
        label: 标签取哪条行情；以它的 15m K 线为准。

    Raises:
        StudyError: 区间内一根 K 线都没有。
    """
    key = f"bars:{label.venue}:{label.market}:15m"
    found = next((row for row in store.series.coverage(symbol) if row.key == key), None)
    if found is None or found.first_ms is None or found.last_ms is None:
        raise StudyError(f"研究库里没有 {symbol} 的 {key}，先运行 backfill")
    # last_ms 是末根的开盘时刻，收盘那一刻才是最后能算的格。
    start, end = max(from_ms, found.first_ms), min(to_ms, found.last_ms + TF_MS["15m"])
    first = -(-start // OFFICIAL_STEP_MS) * OFFICIAL_STEP_MS
    last = end // OFFICIAL_STEP_MS * OFFICIAL_STEP_MS
    if first > last:
        raise StudyError(f"区间 [{from_ms}, {to_ms}] 内 {key} 一根 K 线都没有")
    if start > from_ms or end < to_ms:
        _log.warning("panel_span_clipped", asked=[from_ms, to_ms], used=[first, last], series=key)
    return first, last


class Tally:
    """逐因子的覆盖统计：多少格有原始值、多少格有标准化值、取不到的原因各多少。"""

    def __init__(self) -> None:
        self._raw: Counter[str] = Counter()
        self._norm: Counter[str] = Counter()
        self._first: dict[str, int] = {}
        self._reasons: defaultdict[str, Counter[str]] = defaultdict(Counter)
        self.cells = 0

    def add(self, row: PanelRow) -> None:
        """记一格。"""
        self.cells += 1
        for value in row.values:
            if value.raw is not None or value.cat is not None:
                self._raw[value.factor_id] += 1
                self._first.setdefault(value.factor_id, row.ts_ms)
            if value.norm is not None:
                self._norm[value.factor_id] += 1
            if value.reason is not None:
                self._reasons[value.factor_id][value.reason] += 1

    def table(self, factors: FactorSet) -> list[dict[str, Any]]:
        """每个因子一行，顺序同因子集；`cells` 是分母。"""
        return [
            {
                "factor_id": spec.id,
                "history_class": spec.history_class,
                "parity": spec.parity,
                "cells": self.cells,
                "with_value": self._raw[spec.id],
                "with_norm": self._norm[spec.id],
                "first_value_ms": self._first.get(spec.id),
                "missing": dict(self._reasons[spec.id].most_common()),
            }
            for spec in factors.factors
        ]


@dataclass(frozen=True, slots=True)
class Resumed:
    """续算的起点。

    Attributes:
        next_ms: 从哪一格开始算；已经齐全时等于末格 + 一步。
        baseline: 已有格的原始值，作为后面的标准化基线。
        tally: 已有格的覆盖统计。
    """

    next_ms: int
    baseline: RollingBaseline
    tally: Tally


def _saved_rows(repo: PanelRepo, meta: PanelMeta) -> Iterator[PanelRow]:
    for start in range(meta.from_ms, meta.to_ms + 1, _READ_MS):
        yield from repo.rows(meta.panel_id, start, min(start + _READ_MS - 1, meta.to_ms))


def open_panel(store: ResearchStore, meta: PanelMeta, factors: FactorSet) -> Resumed:
    """新建面板，或核对同名面板后找到第一个缺的格。`meta.to_ms` 是这次要算到的末格。

    Raises:
        StorageError: 同名面板的标的、因子集版本、数据哈希或起点不同。
    """
    existing = store.panels.meta(meta.panel_id)
    if existing is not None and existing.from_ms != meta.from_ms:
        raise StorageError(
            f"面板 {meta.panel_id} 的起点是 {existing.from_ms}，这次给的是 {meta.from_ms}；"
            "起点一变，已算各格的标准化基线全都会变，请换一个 panel_id"
        )
    claimed = meta.from_ms if existing is None else existing.to_ms
    store.panels.save_meta(replace(meta, to_ms=claimed))
    baseline, tally = RollingBaseline(NoBaseline(), meta.from_ms), Tally()
    next_ms = meta.from_ms
    for row in _saved_rows(store.panels, meta):
        if row.ts_ms != next_ms or len(row.values) != len(factors.factors):
            break
        baseline.add(row)
        tally.add(row)
        next_ms += OFFICIAL_STEP_MS
    if existing is not None:
        _log.info("panel_resumed", panel_id=meta.panel_id, done=tally.cells, next_ms=next_ms)
    return Resumed(next_ms, baseline, tally)


def save_batches(
    store: ResearchStore, meta: PanelMeta, rows: Iterable[PanelRow], tally: Tally
) -> int:
    """边算边写：每批先写格、再把 `to_ms` 推到这一批的末格。返回写入的格数。

    Raises:
        StorageError: 写库失败；已写的批次保留，重跑即续算。
    """
    total = (meta.to_ms - meta.from_ms) // OFFICIAL_STEP_MS + 1
    written, reached = 0, _reached(store, meta)
    for batch in batched(rows, _BATCH_CELLS):
        for row in batch:
            tally.add(row)
        store.panels.save_rows(meta.panel_id, batch)
        reached = max(reached, batch[-1].ts_ms)
        store.panels.save_meta(replace(meta, to_ms=reached))
        written += len(batch)
        _log.info("panel_build_progress", panel_id=meta.panel_id, done=tally.cells, total=total)
    return written


def _reached(store: ResearchStore, meta: PanelMeta) -> int:
    existing = store.panels.meta(meta.panel_id)
    return meta.from_ms if existing is None else existing.to_ms


def coverage_gaps(table: Sequence[dict[str, Any]]) -> list[str]:
    """一格都没有值的因子 id。"""
    return [row["factor_id"] for row in table if row["with_value"] == 0]
