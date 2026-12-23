"""疑似拐点的样本账本：冻结新行、给未决的行补判定、算两个基准率。

每一步都只用截止时刻以前的东西：条件经 `AsOf(strict=True)` 取数；判定只看截止时刻以前收盘的条与
已确认的拐点；统计再按 `decided_ms` 筛一遍。所以事后拿同样的数据重算，结果逐位相同。
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Final

from common.logging import get_logger
from market.p4.storage import P4Store
from market.p4.suspect_state import KINDS, SuspectState
from market.p4.suspect_truth import Truth
from quant.asof import AsOf
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet
from quant.pivots.conditions import evaluate_conditions
from quant.pivots.models import PivotRules
from quant.pivots.truth import BaseRates, PivotKind, PivotRow, base_rates, decide
from quant.series import DAY_MS, OFFICIAL_STEP_MS, Bar, SeriesReader

__all__ = ["PANEL_FACTORS", "Book", "Frozen", "freeze", "open_book", "panel_row"]

_log = get_logger(__name__)

PANEL_FACTORS: Final = ("F_zspot_4h", "P_funding_8h", "P_basis_z30", "O_dvol_chg_24h")
"""条件 X6 / X8 / X9 / X11 复用的面板因子。"""
_VENUE: Final = "binance"
_MARKET: Final = "perp"
_KEEP_WINDOWS: Final = 2
"""读几个统计窗口之内的样本行：很久以前没决出的行，可能在本窗口内才决出。"""


@dataclass(frozen=True, slots=True)
class Frozen:
    """一根 4H 条的结论：创了新高 / 新低的样本行，以及门槛判不判得出来。"""

    rows: tuple[PivotRow, ...]
    gate_known: bool


def panel_row(store: P4Store, factors: FactorSet, ts_ms: int) -> PanelRow | None:
    """某一格上条件要用的四个因子（版本与现行因子集一致的）；一个都没有为 None。"""
    versions = {spec.id: spec.version for spec in factors.factors if spec.id in PANEL_FACTORS}
    found = tuple(
        value for value in store.factor_row(ts_ms) if versions.get(value.factor_id) == value.version
    )
    if not found:
        return None
    return PanelRow(store.symbol, ts_ms, True, factors.factor_set_version, found)


def freeze(
    reader: SeriesReader, close_ms: int, panel: PanelRow | None, rules: PivotRules
) -> Frozen:
    """一根刚收盘的 4H 条：哪一侧创了新高 / 新低就冻结一行，两侧都算一遍。"""
    view, bar_ms = AsOf(reader, close_ms, strict=True), close_ms - OFFICIAL_STEP_MS
    sides = [(kind, evaluate_conditions(view, bar_ms, kind, panel, rules)) for kind in KINDS]
    gates = [values[0] for _, values in sides]
    rows = tuple(
        PivotRow(bar_ms, kind, values, None, None) for kind, values in sides if values[0].hit
    )
    for row in rows:
        _log.info(
            "suspect_row_frozen",
            bar_ms=bar_ms,
            kind=row.kind,
            hits=[c.id for c in row.conditions if c.hit],
            missing={c.id: c.reason for c in row.conditions if c.hit is None},
            panel=panel is not None,
        )
    known = all(gate.hit is not None for gate in gates)
    if not known:
        _log.warning("suspect_gate_unknown", bar_ms=bar_ms, reasons=[g.reason for g in gates])
    return Frozen(rows, known)


@dataclass(frozen=True, slots=True)
class Book:
    """截至 `as_of_ms` 的样本行、4H 条与真值，统计全部从这里出。"""

    as_of_ms: int
    rows: tuple[PivotRow, ...]
    bars: tuple[Bar, ...]
    truth: Truth
    rules: PivotRules

    @property
    def window_ms(self) -> int:
        """滚动统计窗口。"""
        return self.rules.combos.window_d * DAY_MS

    def rates(self, kind: PivotKind, at_ms: int) -> BaseRates:
        """截至 `at_ms` 的滚动窗口里某一方向的两个基准率。

        全部 4H 条的那个只从真值连续的地方数起：更早的条有没有拐点不知道，不能当成没有。
        """

        def since(from_ms: int) -> BaseRates:
            return base_rates(self.rows, self.bars, self.truth.pivots, kind, from_ms=from_ms,
                              as_of_ms=at_ms, reach=self.rules.hit_reach_bars)  # fmt: skip

        start_ms = at_ms - self.window_ms
        rows, bars = since(start_ms), since(max(start_ms, self.truth.from_ms))
        return replace(bars, rows=rows.rows, n_rows=rows.n_rows)


def _settled(
    rows: Sequence[PivotRow], bars: Sequence[Bar], truth: Truth, reach: int
) -> tuple[PivotRow, ...]:
    """给未决的行补判定。真值起点以前的行没有真值可对，保持未决；P2 还没处理到的条也不看，
    否则「越过」会抢在还不知道的拐点前面。
    """
    bars = [bar for bar in bars if bar.close_ms <= truth.known_ms]
    opens = [bar.open_ms for bar in bars]

    def one(row: PivotRow) -> PivotRow:
        if row.is_pivot is not None or row.bar_ms < truth.from_ms:
            return row
        start = bisect_left(opens, row.bar_ms - reach * OFFICIAL_STEP_MS)
        found = decide(row, bars[start:], truth.pivots, reach=reach)
        return replace(row, is_pivot=found.is_pivot, decided_ms=found.decided_ms)

    return tuple(one(row) for row in rows)


def open_book(
    store: P4Store, reader: SeriesReader, state: SuspectState, truth: Truth, rules: PivotRules
) -> Book:
    """读出样本行、补上新决出的判定并落库；截止时刻是 `state.cursor_ms`。"""
    as_of_ms, window_ms = state.cursor_ms, rules.combos.window_d * DAY_MS
    start_ms = max(state.rows_from_ms, as_of_ms - _KEEP_WINDOWS * window_ms)
    rows = store.pivot_rows(start_ms, as_of_ms)
    reach_ms = rules.hit_reach_bars * OFFICIAL_STEP_MS
    oldest_ms = min((r.bar_ms - reach_ms for r in rows if r.is_pivot is None), default=as_of_ms)
    view = AsOf(reader, as_of_ms, strict=True)
    bars = view.bars(_VENUE, _MARKET, "4h", min(as_of_ms - window_ms, oldest_ms), as_of_ms)
    settled = _settled(rows, bars, truth, rules.hit_reach_bars)
    fresh = [new for old, new in zip(rows, settled, strict=True) if new != old]
    store.decide_pivot_rows(fresh)
    _log.info(
        "suspect_book_opened",
        as_of_ms=as_of_ms,
        rows=len(settled),
        undecided=sum(1 for r in settled if r.is_pivot is None),
        confirmed_on_close=sum(1 for r in settled if r.confirmed_on_close),
        decided_now=dict(Counter(f"{r.kind}:{r.is_pivot}" for r in fresh)),
        bars=len(bars),
        pivots=len(truth.pivots),
    )
    return Book(as_of_ms, settled, bars, truth, rules)
