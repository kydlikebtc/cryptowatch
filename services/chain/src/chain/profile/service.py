"""画像的增量更新：取成交明细 → 落库 → 统计两个窗口 → 打标签。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Final

from chain.domain import FOLD_HOUR_MS, FillHistory, HlFill, HlProfile
from chain.ports import ChainStore, HlInfoSource
from chain.profile.rounds import build_profile_from
from chain.rules import ProfileRules
from common.clock import Clock
from common.logging import get_logger
from contract import addr_id

__all__ = ["ProfileService"]

_log = get_logger(__name__)
_CATEGORY: Final = "profile"
_DAY_MS: Final = 86_400_000
_HOUR_MS: Final = 3_600_000
_OVERLAP_MS: Final = 60_000
"""增量往回多取一分钟：服务端落明细有延迟，本机与服务端的时钟也有差；重复的按主键覆盖。"""
_RETAINED_FILLS: Final = 10_000
"""接口给每个地址保留的最多条数（官方文档）；一次取到这么多，更早的多半已经取不到。"""


class ProfileService:
    """一次只处理一个地址；节奏与配额由 `UniverseRunner` 按 `profile` 类别控制。"""

    def __init__(
        self, *, info: HlInfoSource, store: ChainStore, rules: ProfileRules, clock: Clock
    ) -> None:
        self._info = info
        self._store = store
        self._rules = rules
        self._clock = clock

    async def refresh(self, address: str) -> tuple[HlProfile, HlProfile]:
        """增量更新一个地址，返回 `(30 天窗口, 7 天窗口)` 两份画像（已写库）。

        从上次的 `cursor_ms` 之后取成交明细（首次取整个窗口），以 `profile` 类别记账。规则版本变了
        时用库里已有的明细重算，不重取。

        Raises:
            netkit.CollectorError: 取数失败；库里不留半截游标。
            chain.errors.StorageError: 写库失败。
        """
        now = self._clock.now_ms()
        last = await asyncio.to_thread(self._last, address)
        if last is not None and self._only_rules_changed(last, now):
            _log.info(
                "hl_profile_recalculated",
                addr=addr_id(address),
                old_version=last.rule_version,
                rule_version=self._rules.rule_version,
            )
            return await asyncio.to_thread(self._rebuild, address, last.cursor_ms)
        start_ms = self._fetch_from(last, now)
        fills = await self._info.fetch_fills(address, start_ms, now, category=_CATEGORY)
        self._warn_if_truncated(address, fills, start_ms)
        # 先落明细、再写带游标的画像：中途失败时游标没动，下次从原处重来，明细按主键覆盖。
        await asyncio.to_thread(self._store.upsert_fills, fills)
        long, short = await asyncio.to_thread(self._rebuild, address, now)
        _log.info(
            "hl_profile_refreshed",
            addr=addr_id(address),
            first=last is None,
            start_ms=start_ms,
            new_fills=len(fills),
            fills_n=long.fills_n,
            rounds_n=long.rounds_n,
            win_rate_pct=long.win_rate_pct,
            net_pnl_usd=round(long.net_pnl_usd),
            liq_n=long.liq_n,
            tag=long.tag,
            old_tag=None if last is None else last.tag,
        )
        return long, short

    def _last(self, address: str) -> HlProfile | None:
        rows = self._store.profiles(self._rules.window_days)
        return next((row for row in rows if row.address == address), None)

    def _only_rules_changed(self, last: HlProfile, now: int) -> bool:
        recent = now - last.as_of_ms < self._rules.select.refresh_h * _HOUR_MS
        return recent and last.rule_version != self._rules.rule_version

    def _fetch_from(self, last: HlProfile | None, now: int) -> int:
        window_start = now - self._rules.window_days * _DAY_MS
        if last is None:
            return window_start
        return max(window_start, min(last.cursor_ms, now) - _OVERLAP_MS)

    def _rebuild(self, address: str, cursor_ms: int) -> tuple[HlProfile, HlProfile]:
        """从库里的明细（做市地址较早的是汇总）重算两个窗口并写回；两份一起写，不会只更新一半。"""
        rules = self._rules
        as_of_ms, history = self._load(address, cursor_ms)
        long, short = (
            build_profile_from(
                address,
                history,
                window_days=days,
                as_of_ms=as_of_ms,
                cursor_ms=cursor_ms,
                rules=rules,
            )
            for days in (rules.window_days, rules.short_window_days)
        )
        self._store.upsert_profiles([long, short])
        return long, short

    def _load(self, address: str, cursor_ms: int) -> tuple[int, FillHistory]:
        """（统计截止时刻，窗口内的成交）。

        折过的地址截止到上一个整点：汇总切不开，窗口起点也落在整点上，算出来的才与拿着全部明细算的
        一模一样。最近不到一小时的成交留给下一次；游标照常推进，不会漏取。
        """
        window_ms = self._rules.window_days * _DAY_MS
        history = self._store.fill_history(address, cursor_ms - window_ms, cursor_ms)
        as_of_ms = cursor_ms - cursor_ms % FOLD_HOUR_MS
        if history.folded_to_ms is None or as_of_ms == cursor_ms:
            return cursor_ms, history
        return as_of_ms, self._store.fill_history(address, as_of_ms - window_ms, as_of_ms)

    def _warn_if_truncated(self, address: str, fills: Sequence[HlFill], start_ms: int) -> None:
        """明细被接口截断不算错：回合切分能处理看不到开头的仓位，但统计会偏少，留日志备查。"""
        if len(fills) < _RETAINED_FILLS:
            return
        _log.warning(
            "hl_profile_fills_truncated",
            addr=addr_id(address),
            rows=len(fills),
            wanted_from_ms=start_ms,
            first_ms=fills[0].ts_ms,
        )
