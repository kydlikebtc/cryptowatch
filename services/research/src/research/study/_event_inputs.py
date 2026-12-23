"""事件研究的输入准备：覆盖区间、数据指纹、事件标签，以及事件时刻的因子三分位。"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from statistics import quantiles
from typing import Final, Literal

from common.logging import get_logger
from quant.exchange import encode_event, lines_checksum
from quant.factors.spec import FactorSet
from quant.labels import Label, forward_label
from quant.outcomes import OutcomeEvent
from quant.series import OFFICIAL_STEP_MS, Bar
from research._panel_series import BarAddress, fingerprint
from research.errors import StudyError
from research.storage.engine import ResearchStore
from research.storage.panels import PanelMeta
from research.study._rules import LabelRules

__all__ = ["EventLabels", "TercileCuts", "check_split_factor", "event_labels", "event_span",
           "events_data_hash", "values_at"]  # fmt: skip

_log = get_logger(__name__)
_TERCILES: Final = 3
TercileName = Literal["low", "mid", "high"]


def event_span(events: Sequence[OutcomeEvent]) -> tuple[int, int]:
    """事件首末时刻，向外对齐到正式格；`events` 升序、非空。"""
    first, last = events[0].ts_ms, events[-1].ts_ms
    step = OFFICIAL_STEP_MS
    return first // step * step, -(-last // step) * step


def events_data_hash(
    store: ResearchStore,
    symbol: str,
    label: LabelRules,
    events: Sequence[OutcomeEvent],
    meta: PanelMeta | None,
    to_ms: int,
) -> str:
    """数据版本：算标签的行情（截至 `to_ms`）、事件清单与面板（有的话）三者的指纹。"""
    bars = fingerprint(store.series, symbol, BarAddress(label.venue, label.market, "15m"), to_ms)
    return lines_checksum(
        [
            f"bars {bars.rows} {bars.first_ms} {bars.last_ms} {bars.checksum}",
            f"events {lines_checksum(encode_event(event) for event in events)}",
            f"panel {'-' if meta is None else meta.data_hash}",
        ]
    )


@dataclass(frozen=True, slots=True)
class EventLabels:
    """事件标签；`missing` 是出不了标签的原因计数。"""

    labels: Mapping[tuple[str, int], Label] = field(default_factory=dict)
    missing: Mapping[str, int] = field(default_factory=dict)


def event_labels(
    bars_15m: Sequence[Bar],
    events: Sequence[OutcomeEvent],
    windows_h: Sequence[int],
    min_coverage: float,
) -> EventLabels:
    """逐事件逐窗口算标签：入场价用触发价，没带价格时用触发后第一根 15m 条的开盘价。

    Raises:
        StudyError: 触发价不是正数。
    """
    bad = [e.event_id for e in events if e.price is not None and not e.price > 0]
    if bad:
        raise StudyError(f"事件的触发价必须为正: {bad[:5]}")
    found: dict[tuple[str, int], Label] = {}
    missing: Counter[str] = Counter()
    for event in events:
        for window_h in windows_h:
            label = forward_label(
                bars_15m, event.ts_ms, window_h, min_coverage=min_coverage, entry_px=event.price
            )
            if isinstance(label, Label):
                found[event.event_id, window_h] = label
            else:
                missing[label] += 1
    _log.info("event_labels_built", events=len(events), labels=len(found), missing=dict(missing))
    return EventLabels(found, dict(missing))


def check_split_factor(factors: FactorSet, factor_id: str) -> None:
    """切分因子必须在因子集里，而且是数值因子。

    Raises:
        StudyError: 不满足。
    """
    spec = factors.by_id().get(factor_id)
    if spec is None:
        raise StudyError(f"切分因子不在 {factors.factor_set_version} 里: {factor_id}")
    if spec.categories:
        raise StudyError(f"{factor_id} 是类别因子，切不出三分位")


def values_at(events: Sequence[OutcomeEvent], norms: Mapping[int, float]) -> dict[str, float]:
    """事件时刻已经算出的那一格（不晚于触发时刻的最近正式格）的因子值；没有值的事件不在里面。

    只认恰好那一格，不往前找更旧的值冒充当时的状态。
    """
    cells = ((e.event_id, e.ts_ms // OFFICIAL_STEP_MS * OFFICIAL_STEP_MS) for e in events)
    return {event_id: norms[cell] for event_id, cell in cells if cell in norms}


@dataclass(frozen=True, slots=True)
class TercileCuts:
    """三分位切点：≤ `low` 为低组，≤ `high` 为中组，其余高组。只用开发区的事件定。"""

    low: float
    high: float
    n: int

    @classmethod
    def fit(cls, values: Sequence[float]) -> TercileCuts:
        """由开发区事件的因子值定切点。

        Raises:
            StudyError: 有值的事件不足 3 个。
        """
        if len(values) < _TERCILES:
            raise StudyError(f"只有 {len(values)} 个事件有因子值，切不出三分位")
        low, high = quantiles(values, n=_TERCILES, method="inclusive")
        return cls(low, high, len(values))

    def name(self, value: float) -> TercileName:
        """一个因子值落在哪一组。"""
        if math.isnan(value):
            raise ValueError("因子值不能是 NaN")
        if value <= self.low:
            return "low"
        return "mid" if value <= self.high else "high"
