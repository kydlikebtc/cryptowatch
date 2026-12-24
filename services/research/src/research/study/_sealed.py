"""研究读数据的唯一入口：没开封就碰不到留出集（P4 规格 4.6）。

因子研究、事件研究、定权都从 `SealedData` 取面板和 K 线，不直接用仓储。开封不是传个布尔值就行：
必须先 `start_run(..., unseal_holdout=True)` 登记，拿到那条登记才构造得出能读留出集的实例。

封条有两道：本次切分算出的边界，以及研究规则里登记过的开发区终点，取较早的一个。切分按面板长度的
八成算，面板一延长边界就往后挪；没有第二道，延长一次面板就等于悄悄打开一段留出集。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from common.logging import get_logger
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet
from quant.outcomes import OutcomeEvent
from quant.series import Bar, SeriesReader, Tf
from research._factor_sets import factors_of_panel
from research.errors import StudyError
from research.storage.engine import ResearchStore
from research.storage.panels import PanelMeta
from research.storage.runs import RunRecord
from research.study._rules import study_rules
from research.study.splits import Split

__all__ = ["SealedData", "Segment", "require_panel"]

_log = get_logger(__name__)
Segment = Literal["dev", "holdout"]


def require_panel(store: ResearchStore, panel_id: str) -> tuple[PanelMeta, FactorSet]:
    """取面板出处与它用的那一版因子集。

    Raises:
        StudyError: 面板不存在，或包内没有它用的那一版因子集。
    """
    meta = store.panels.meta(panel_id)
    if meta is None:
        raise StudyError(f"面板不存在: {panel_id}；先运行 panel build")
    return meta, factors_of_panel(meta)


@dataclass(frozen=True, slots=True)
class SealedData:
    """带封条的取数口。

    Attributes:
        store: 研究库。
        reader: 该标的的序列读取器。
        split: 本次的切分；留出集从 `holdout_from_ms` 起。
        run: 本次运行的登记；`holdout_unsealed=True` 才能读留出集。
    """

    store: ResearchStore
    reader: SeriesReader
    split: Split
    run: RunRecord

    @property
    def unsealed(self) -> bool:
        """本次运行是否开封；以库里的登记为准，自己拼一条记录骗不过去。"""
        saved = self.store.runs.get(self.run.run_id)
        return saved is not None and saved.holdout_unsealed

    def spans(self) -> tuple[tuple[Segment, int, int], ...]:
        """本次能研究的区段（名字，起，止）：开发区；登记过开封才有留出集。"""
        split = self.split
        dev: tuple[Segment, int, int] = ("dev", split.dev_from_ms, split.dev_to_ms)
        held: tuple[Segment, int, int] = ("holdout", split.holdout_from_ms, split.holdout_to_ms)
        return (dev, held) if self.unsealed else (dev,)

    @property
    def sealed_from_ms(self) -> int:
        """没开封时从这一刻起（含）的格不能读。"""
        return min(self.split.holdout_from_ms, study_rules().dev_end_ms)

    def _refuse(self, what: str, until_ms: int) -> None:
        if self.unsealed:
            return
        _log.error("holdout_read_refused", what=what, until_ms=until_ms, run_id=self.run.run_id,
                   sealed_from_ms=self.sealed_from_ms,
                   holdout_from_ms=self.split.holdout_from_ms)  # fmt: skip
        raise StudyError(
            f"{what} 要读到 {until_ms}，已进入封存留出集（自 {self.sealed_from_ms} 起）；"
            f"{self._way_out}"
        )

    @property
    def _way_out(self) -> str:
        """被拒之后该怎么办。面板延长到切分边界越过登记的终点时，正解是换面板，不能只指人去开封。"""
        unseal = "要读必须显式带 --unseal-holdout，每次开封都会登记"
        if self.split.holdout_from_ms <= self.sealed_from_ms:
            return unseal
        return (
            f"本次切分的边界 {self.split.holdout_from_ms} 晚于登记的开发区终点："
            f"只想研究开发区，请先换用区间更短的面板；{unseal}"
        )

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        """收盘时刻 ∈ `(start_ms, end_ms]` 的 K 线。

        恰好收在留出集第一格那一刻的条可以读：开发区末格的 72 小时标签正好到那里为止。

        Raises:
            StudyError: 没开封却要读留出集内的行情。
        """
        if end_ms > self.sealed_from_ms:
            self._refuse(f"K 线 {venue}:{market}:{tf}", end_ms)
        return self.reader.bars(venue, market, tf, start_ms, end_ms)

    def rows(self, panel_id: str, start_ms: int, end_ms: int) -> tuple[PanelRow, ...]:
        """`[start_ms, end_ms]` 内的面板行。

        Raises:
            StudyError: 没开封却要读留出集内的格。
        """
        if end_ms >= self.sealed_from_ms:
            self._refuse(f"面板 {panel_id}", end_ms)
        return self.store.panels.rows(panel_id, start_ms, end_ms)

    def events(
        self, events: tuple[OutcomeEvent, ...], start_ms: int, end_ms: int
    ) -> tuple[OutcomeEvent, ...]:
        """从给定的事件里取触发时刻在 `[start_ms, end_ms]` 内的。

        Raises:
            StudyError: 没开封却要用留出集内的事件。
        """
        if end_ms >= self.sealed_from_ms:
            self._refuse("事件", end_ms)
        return tuple(event for event in events if start_ms <= event.ts_ms <= end_ms)
