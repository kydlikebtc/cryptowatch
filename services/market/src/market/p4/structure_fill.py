"""停机补格的信箱：P2 停机补算走到每个整点时把那一步交到这里，`structure_feed` 再决定写不写。

进程停着的那几个整点没有线上那一轮，`p2.*` 会永久缺格，正式评分跟着少几个因子。重启补算本来就会
逐步走过停机期间的每个整点，而且每一步只看得到那一刻之前的数据，所以那一步抽出来的值与当时在线
写下的相同，不是事后的数据。每一格各自成立：恢复中途失败重来，同一格再交一次也还是那些值。

主序列在那一小时没有 K 线的整格不要（线上也会放弃）；别的序列落后只丢依赖它的助推因子。
从零重建不经过这里（见 `Bootstrap.on_hour`）。
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from market.p4.structure_points import fed_series, frame_inputs, structure_points
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import Frame
from market.runtime.p2.step import StepOutput
from quant.series import Point

__all__ = ["GridBox", "GridCell"]

_log = get_logger(__name__)
_DVOL_POINTS: Final = "p2.booster.O_dvol_pct"


@dataclass(frozen=True, slots=True)
class GridCell:
    """补算得到的一格。

    Attributes:
        grid_ms: 整点。
        points: 这一格的全部 `p2.*` 点，时刻都是 `grid_ms`。
        complete: 各序列到齐、DVOL 够新、那一步也没有失败的部分；为 False 时少了几条序列，还在
            写入窗口里的整点要先让线上那一轮写。
    """

    grid_ms: int
    points: Mapping[str, tuple[Point, ...]]
    complete: bool


class GridBox:
    """`take` 在补算线程里调用，其余在计算线程里，所以加锁。只在内存里：没写成的下次重启再算。"""

    def __init__(self, rules: StructureRules) -> None:
        self._rules = rules
        self._series = fed_series(rules)
        self._cells: dict[int, GridCell] = {}
        self._lock = threading.Lock()

    def take(self, frame: Frame, out: StepOutput, *, dvol_stale_ms: int) -> None:
        """收下整点上的一步。

        Args:
            frame: 那一刻看得到的输入，`now_ms` 是整点。
            out: 那一步的输出。
            dvol_stale_ms: 线上把多旧的 DVOL 点当作没有。补算容忍一天多（历史是日度点），停机期间
                又没有采集；照线上的尺度，停机前的旧值不能充当那个整点的读数。
        """
        grid_ms = frame.now_ms
        grid = frame_inputs(frame, self._rules, self._series)
        lagging = sorted(f"{venue}.{market}" for venue, market in grid.lagging)
        if self._series[0] in grid.lagging:
            _log.info("structure_cell_dropped", grid_ms=grid_ms, reason="primary_missing",
                      lagging=lagging)  # fmt: skip
            return
        points = structure_points(out, grid_ms, grid, self._rules)
        dvol_fresh = frame.dvol is not None and grid_ms - frame.dvol.ts_ms <= dvol_stale_ms
        if not dvol_fresh:
            points = {name: found for name, found in points.items() if name != _DVOL_POINTS}
        cell = GridCell(grid_ms, points, dvol_fresh and not grid.lagging and not out.failed)
        with self._lock:
            self._cells[grid_ms] = cell
        _log.debug("structure_cell_taken", grid_ms=grid_ms, series=len(points), lagging=lagging,
                   dvol_fresh=dvol_fresh, step_failed=list(out.failed),
                   oi_venues=sorted(grid.oi_base))  # fmt: skip

    def cells(self) -> tuple[GridCell, ...]:
        """还没处理的格，按时刻升序。"""
        with self._lock:
            return tuple(self._cells[grid_ms] for grid_ms in sorted(self._cells))

    def discard(self, grids: Iterable[int]) -> None:
        """处理完的格（写了或不用写）移走；不在里面的忽略。"""
        with self._lock:
            for grid_ms in grids:
                self._cells.pop(grid_ms, None)
