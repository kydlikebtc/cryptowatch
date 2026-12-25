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
from chain.runtime.prune_watch import PRUNE_OK_KEY, PruneWatch
from chain.runtime.tuning import DAY_MS, HOUR_MS
from common.clock import Clock
from common.logging import get_logger

__all__ = ["Maintenance"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _Queue:
    """一次重排的结果。

    Attributes:
        tagged_due: 带 `smart` / `weak` 标签、画像超过 `refresh_h` 小时的地址数，不管排没排上。
        oldest_h: 排上的里面最旧一份画像是多少小时前做的；都没做过为 None。
    """

    targets: tuple[str, ...]
    tagged_due: int
    oldest_h: float | None


@dataclass(frozen=True, slots=True)
class Maintenance:
    """`hl` 为 None 时不做画像名单；清理照做。`watch` 盯着清理有没有按时做成。"""

    store: ChainStore
    rules: ChainRules
    hl: HlPart | None
    clock: Clock
    cex_retention_days: float
    watch: PruneWatch | None = None

    async def begin(self) -> None:
        """常驻启动时调一次：从这时起盯着清理有没有按时做成。只跑一轮的不清理，不要调。"""
        if self.watch is not None:
            await asyncio.to_thread(self.watch.begin)

    async def queue_profiles(self) -> int:
        """挑出这一轮该做画像增量的地址并替换队列，返回个数。

        Raises:
            chain.errors.StorageError: 读库失败；下一次再来。
        """
        if self.hl is None:
            return 0
        queue = await asyncio.to_thread(self._queue)
        self.hl.universe.set_profile_queue(queue.targets)
        _log.info(
            "hl_profile_queue_replaced", addresses=len(queue.targets),
            tagged_due=queue.tagged_due, oldest_h=queue.oldest_h,
        )  # fmt: skip
        return len(queue.targets)

    def _queue(self) -> _Queue:
        rules, now_ms = self.rules.profiles, self.clock.now_ms()
        profiles, addresses = self.store.profiles(rules.window_days), self.store.addresses()
        targets = profile_calc.select_targets(addresses, profiles, now_ms, rules)
        done = {profile.address: profile.as_of_ms for profile in profiles}
        stale_before = now_ms - rules.select.refresh_h * HOUR_MS
        tagged = [row.address for row in addresses if row.tag in profile_calc.FOLLOWED_TAGS]
        queued = [done[address] for address in targets if address in done]
        return _Queue(
            targets=targets,
            tagged_due=sum(done.get(address, now_ms) < stale_before for address in tagged),
            oldest_h=round((now_ms - min(queued)) / HOUR_MS, 1) if queued else None,
        )

    async def prune(self) -> Mapping[str, int]:
        """按保留期清理全部表，再把做市地址较早的明细折成汇总；返回表名 → 删除（折掉）的行数。

        全部做完才把时刻记进 `kv_meta`，重启后 `watch` 接着数。

        Raises:
            chain.errors.StorageError: 写库失败；下一次再来。
        """
        now_ms = self.clock.now_ms()
        removed = await asyncio.to_thread(self._prune, now_ms)
        if self.hl is not None:
            self.hl.forget_closed_cohorts(now_ms)
        _log.info("store_pruned", removed={k: v for k, v in removed.items() if v})
        ok_ms = self.clock.now_ms()
        await asyncio.to_thread(self.store.set_meta, PRUNE_OK_KEY, str(ok_ms))
        if self.watch is not None:
            self.watch.succeeded(ok_ms)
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
