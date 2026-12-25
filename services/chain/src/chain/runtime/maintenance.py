"""后台维护：重排待画像名单、清理过期行、折叠做市地址较早的成交明细。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from chain import profile as profile_calc
from chain.ports import ChainStore
from chain.rules import ChainRules
from chain.rules.hl_universe import RETENTION_TABLES
from chain.runtime.hl_part import HlPart
from chain.runtime.tuning import DAY_MS
from common.clock import Clock
from common.logging import get_logger

__all__ = ["Maintenance"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Maintenance:
    """`hl` 为 None 时不做画像名单；清理照做。"""

    store: ChainStore
    rules: ChainRules
    hl: HlPart | None
    clock: Clock
    cex_retention_days: float

    async def queue_profiles(self) -> int:
        """挑出这一轮该做画像增量的地址并替换队列，返回个数。

        Raises:
            chain.errors.StorageError: 读库失败；下一次再来。
        """
        if self.hl is None:
            return 0
        targets = await asyncio.to_thread(self._targets)
        self.hl.universe.set_profile_queue(targets)
        _log.info("hl_profile_queue_replaced", addresses=len(targets))
        return len(targets)

    def _targets(self) -> tuple[str, ...]:
        rules = self.rules.profiles
        profiles = self.store.profiles(rules.window_days)
        return profile_calc.select_targets(
            self.store.addresses(), profiles, self.clock.now_ms(), rules
        )

    async def prune(self) -> Mapping[str, int]:
        """按保留期清理全部表，再把做市地址较早的明细折成汇总；返回表名 → 删除（折掉）的行数。

        Raises:
            chain.errors.StorageError: 写库失败；下一次再来。
        """
        now_ms = self.clock.now_ms()
        removed = await asyncio.to_thread(self._prune, now_ms)
        if self.hl is not None:
            self.hl.forget_closed_cohorts(now_ms)
        _log.info("store_pruned", removed={k: v for k, v in removed.items() if v})
        return removed

    def _prune(self, now_ms: int) -> Mapping[str, int]:
        days = self.rules.universe.retention_days
        cutoffs = {
            table: now_ms - round(getattr(days, name) * DAY_MS)
            for table, name in RETENTION_TABLES.items()
        }
        events_days = self.rules.sentinels.engine.retention_days
        return {
            **self.store.prune(cutoffs),
            "cex": self.store.prune_cex(now_ms - round(self.cex_retention_days * DAY_MS)),
            "chain_sentinel_events": self.store.prune_sentinel_events(
                now_ms - round(events_days * DAY_MS)
            ),
            "hl_fills_folded": self._fold(now_ms),
        }

    def _fold(self, now_ms: int) -> int:
        folded = profile_calc.fold_market_makers(
            self.store,
            window_days=self.rules.profiles.window_days,
            detail_days=self.rules.universe.retention_days.fills_mm_detail,
            now_ms=now_ms,
        )
        return folded.fills_n
