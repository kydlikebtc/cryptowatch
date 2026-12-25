"""排行榜什么时候取：按墙钟到点，认得出系统睡过一觉。怎么取、取到后怎么登记在 `UniverseRunner`。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final

from chain.universe.core import UniverseCore
from chain.universe.loops import ClockReading, due_at, read_clocks, slept_ms
from common.clock import Clock
from common.logging import get_logger

__all__ = ["LeaderboardTimer"]

_log = get_logger(__name__)
# 以下是运行参数，不是业务阈值。
_RETRY_S: Final = 300.0
_CHECK_S: Final = 30.0
"""多久看一次墙钟、该不该取。"""
_WAKE_POLL_S: Final = 1.0
"""刚从系统睡眠醒来时，多久看一次网络通了没有。"""


class LeaderboardTimer:
    """成功后隔 `interval_s` 再取，失败后隔 `_RETRY_S`；状态留在对象里，`run` 重来时接着数。

    中继按墙钟判断「3 小时没有成功」，从睡眠中醒来只宽限 180 秒。所以这里也按墙钟数，醒来尽快补取。
    """

    def __init__(
        self,
        core: UniverseCore,
        clock: Clock,
        *,
        interval_s: float,
        fetch: Callable[[], Awaitable[bool]],
    ) -> None:
        """`fetch` 取一次并登记，返回成没成功；它自己不抛异常。"""
        self._core = core
        self._clock = clock
        self._interval_s = interval_s
        self._fetch = fetch
        self._since_ms: int | None = None
        """下一次从哪个时刻（墙钟）开始数；None 表示这次启动后还没取过。"""
        self._failed = False
        self._checked: ClockReading | None = None
        """上一次检查时两个钟的读数，用来认出中间睡过一觉。"""

    async def run(self) -> None:
        """常驻，直到被取消。"""
        while True:
            await self._fetch_if_due()
            await asyncio.sleep(_CHECK_S)

    async def _fetch_if_due(self) -> None:
        # 先记下读数再做事：等网络、取数的途中睡过去的，下一次检查才看得出来。
        before, now = self._checked, read_clocks(self._clock)
        self._checked = now
        asleep_ms, ok_ms = slept_ms(before, now), self._core.leaderboard_ok_ms
        wait_s = self._wait_s(slept=asleep_ms > 0)
        due = due_at(now.wall_ms, self._since_ms, wait_ms=round(wait_s * 1000), slept=asleep_ms > 0)
        if due is None:
            return
        _log.info(
            "hl_leaderboard_due", why=due.why, late_ms=due.late_ms, wait_s=wait_s,
            slept_ms=asleep_ms, after_failure=self._failed,
            since_ok_ms=None if ok_ms is None else now.wall_ms - ok_ms,
        )  # fmt: skip
        if due.why == "overslept":
            await self._wait_until_online()
        ok = await self._fetch()
        self._since_ms = self._core.leaderboard_ok_ms if ok else self._clock.now_ms()
        self._failed = not ok

    def _wait_s(self, *, slept: bool) -> float:
        """这一次要等多久。

        失败后歇 5 分钟是怕网络不好时连着重下几十 MB，只约束一直醒着的情况。上次失败之后又睡过一觉的
        话，网络多半刚接通，而中继从醒来起只宽限几分钟，所以醒来就再试一次。
        """
        if not self._failed:
            return self._interval_s
        return 0 if slept else min(self._interval_s, _RETRY_S)

    async def _wait_until_online(self) -> None:
        """刚睡醒：等到又收到标的上下文，说明网络通了；一直没有动静也至多等一个重试间隔。

        网络没通就取会失败，又得歇满一次重试间隔，早过了中继的宽限。不固定等几秒，是因为没有准数：
        2026-12-24、25 日五次醒来，接通分别用了约 1、8、14、18、72 秒，上下文都在随后 6 秒内恢复。
        """
        # 先等一拍再开始认：睡前就收进缓冲区的那条，要到醒来这一刻才处理，不算数。
        await asyncio.sleep(_WAKE_POLL_S)
        began_ms, waited_s, online = self._clock.now_ms(), _WAKE_POLL_S, False
        while waited_s < _RETRY_S:
            now = self._clock.now_ms()
            age_ms = self._core.marks.age_ms(now)
            online = age_ms is not None and now - age_ms >= began_ms
            if online:
                break
            await asyncio.sleep(_WAKE_POLL_S)
            waited_s += _WAKE_POLL_S
        _log.info("hl_leaderboard_woke", online=online, waited_s=waited_s)
