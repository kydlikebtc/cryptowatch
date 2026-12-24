"""未平仓量晚到：回补写进了状态已经走过的 4H 收盘，就欠一次从零重建。

套单只在每根 4H 收盘那一步取开、收盘时刻（容差内不晚于它的最近一条）的 OI，走过就不再看。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from common.logging import get_logger
from market.domain import Venue
from market.domain_p2 import TIMEFRAME_MS
from market.ports import Store
from market.rules.structure_model import StructureRules
from market.runtime.p2.pipeline import P2Pipeline
from market.runtime.p2.states import load_meta, save_meta
from market.runtime.tuning import MINUTE_MS
from market.storage import StorageError

__all__ = ["LateOi"]

_log = get_logger(__name__)


@dataclass(slots=True)
class LateOi:
    """记着欠不欠这次重建。只在事件循环线程里用。

    Attributes:
        owed: 还欠一次从零重建。
    """

    store: Store
    rules: StructureRules
    symbol: str
    owed: bool = False

    def _had_one(self, venue: Venue, close_ms: int, slack_ms: int, filled: frozenset[int]) -> bool:
        """这个收盘在回补之前就有容差内的快照：那一步已经用上了，不算漏。读库失败按没有算。"""
        try:
            snaps = self.store.oi_snaps(venue, self.symbol, close_ms - slack_ms, close_ms + 1)
        except StorageError:
            _log.exception("p2_oi_late_read_failed", venue=venue, close_ms=close_ms)
            return False
        return any(snap.ts_ms not in filled for snap in snaps)

    def note(self, venue: Venue, filled: Sequence[int], walked_ms: int) -> None:
        """回补刚写进 `filled` 这些时刻；`walked_ms` 是状态走到的时刻。"""
        cfg = self.rules.traps
        if venue not in cfg.venues:
            return
        bar_ms, slack_ms = TIMEFRAME_MS[cfg.timeframe], round(cfg.oi_tolerance_min * MINUTE_MS)
        closes = {-(-ts_ms // bar_ms) * bar_ms for ts_ms in filled if -ts_ms % bar_ms <= slack_ms}
        written = frozenset(filled)
        late = [
            close_ms
            for close_ms in sorted(closes)
            if close_ms <= walked_ms and not self._had_one(venue, close_ms, slack_ms, written)
        ]
        if not late:
            return
        self.owed = True
        _log.warning(
            "p2_oi_filled_behind_cursor", venue=venue, bar_closes=len(late), first_ms=late[0],
            last_ms=late[-1], walked_ms=walked_ms,
        )  # fmt: skip

    def remember(self, pipeline: P2Pipeline) -> None:
        """把「还欠一次」记进状态的来历并写库：睡一觉、重启都不会忘。

        换上从零重建的状态时，新的来历里没有这个记号，随它一起落库就清掉了。
        """
        if not self.owed:
            return
        pipeline.note_oi_late()
        version = self.rules.rule_version
        try:
            meta = load_meta(self.store, version)
            if meta is not None and not meta.oi_late:
                save_meta(self.store, replace(meta, oi_late=True), version, meta.stepped_ms)
        except StorageError:
            _log.exception("p2_oi_late_save_failed")
