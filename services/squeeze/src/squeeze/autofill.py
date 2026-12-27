"""常驻服务定时给空着的同期基准补算，断线或停机之后不用人去跑 `python -m squeeze.benchfill`。

补法就是那条命令的（`squeeze.benchfill`）：低速取历史 K 线，只填空着的。这里只管什么时候补、补哪些，
与扫描同时进行、互不等待。补不上的要停手，不能每次都白取几百个合约的 K 线：

- 触发时就注定算不出来的（`can_benchfill` 为假）不取数；
- 触发早于每轮价格留存期的不管：那一轮的价格已清掉，名单只能近似重建，要不要补由人定；
- 取数正常却仍补不上的，一个窗口最多试 `MAX_TRIES` 次；交易所连不上不算次数。次数只记在内存里。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import Final, Protocol

from common.clock import Clock
from common.logging import get_logger
from contract import Exchange, PrefilterRules
from squeeze.benchfill import benchfill, build_gentle_collectors
from squeeze.benchmarks import END_TOLERANCE_MS, can_benchfill
from squeeze.domain import ExchangeCollector
from squeeze.storage import BenchmarkGap, RoundPrices, SqueezeRepo
from squeeze.windows import window_bounds
from squeeze.wiring import close_collectors

__all__ = ["AutoFiller", "build_auto_filler", "running_alongside"]

_log = get_logger(__name__)

FIRST_DELAY_S: Final = 900.0
"""启动后先等这么久：让第一轮扫描先跑完，反复重启时也不会每次都去取数。"""
RETRY_S: Final = 3600.0
"""没取成的隔这么久再来，但不超过平时的间隔。"""
POLL_S: Final = 300.0
"""等待时每隔这么久看一眼墙上时钟：电脑睡着的时间也要算，缺口多半就是睡着时留下的。"""
MAX_TRIES: Final = 3
STOP_GRACE_S: Final = 5.0
"""停服务时等它收尾的上限；之后还要关库，不能拖过停机宽限。"""

_Key = tuple[int, int]
"""（信号 id，窗口小时数）。"""


def _key(gap: BenchmarkGap) -> _Key:
    return gap.signal_id, gap.window_h


class _KeptRounds:
    """读留存的每轮价格；同一轮触发的信号多，读过的不重读。损坏的当作没有，与补算时一致。"""

    def __init__(self, repo: SqueezeRepo) -> None:
        self._archive = repo.archive
        self._memo: dict[tuple[Exchange, int, int], RoundPrices | None] = {}

    def near(self, exchange: Exchange, at_ms: int, tolerance_ms: int) -> RoundPrices | None:
        key = (exchange, at_ms, tolerance_ms)
        if key not in self._memo:
            try:
                self._memo[key] = self._archive.prices_near(*key)
            except ValueError:
                self._memo[key] = None
        return self._memo[key]

    def can_fill(self, gap: BenchmarkGap) -> bool:
        _, end_ms = window_bounds(gap.triggered_ms, gap.window_h)
        start = self.near(gap.exchange, gap.triggered_ms, 0)
        end = self.near(gap.exchange, end_ms, END_TOLERANCE_MS)
        return can_benchfill(gap.exchange, gap.known, start, end)


class AutoFiller:
    """每隔 `interval_s` 看一次有没有补得上的缺口，有才联网。"""

    def __init__(
        self,
        repo: SqueezeRepo,
        prefilter: PrefilterRules,
        clock: Clock,
        *,
        max_age_ms: int,
        interval_s: float,
        first_delay_s: float,
        build: Callable[[], tuple[ExchangeCollector, ...]],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._repo = repo
        self._prefilter = prefilter
        self._clock = clock
        self._max_age_ms = max_age_ms
        self._interval_s = interval_s
        self._first_delay_s = first_delay_s
        self._build = build
        self._sleep = sleep
        self._tries: Mapping[_Key, int] = {}

    async def run(self) -> None:
        """一直循环到被取消；补算出什么错都只记日志，不影响扫描。"""
        await self._rest(self._first_delay_s)
        while True:
            try:
                done = await self.fill_once()
            except Exception:
                _log.exception("autofill_failed")
                done = False
            await self._rest(self._interval_s if done else min(RETRY_S, self._interval_s))

    async def _rest(self, seconds: float) -> None:
        """等到墙上时钟过了 `seconds`；时钟被往回拨时，醒着等够这么久也算。"""
        due_ms = self._clock.now_ms() + seconds * 1000
        waited = 0.0
        while waited < seconds and (left_ms := due_ms - self._clock.now_ms()) > 0:
            nap = min(POLL_S, seconds - waited, left_ms / 1000)
            await self._sleep(nap)
            waited += nap

    async def fill_once(self) -> bool:
        """补一次；有交易所取不到数据返回 False（该早点再来），没有要补的也算成。"""
        gaps = self._pending()
        if not gaps:
            _log.debug("autofill_nothing_to_do")
            return True
        _log.info(
            "autofill_started",
            gaps=len(gaps),
            exchanges=sorted({g.exchange for g in gaps}),
            oldest_ms=gaps[0].triggered_ms,
        )
        collectors = self._build()
        try:
            report = await benchfill(
                self._repo, collectors, self._prefilter, gaps=gaps, sleep=self._sleep
            )
        finally:
            await close_collectors(collectors)
        self._count_tries([g for g in gaps if g.exchange not in report.failed_exchanges])
        return not report.failed_exchanges

    def _pending(self) -> tuple[BenchmarkGap, ...]:
        """这次要补的缺口，按触发时刻升序。"""
        since_ms = self._clock.now_ms() - self._max_age_ms
        rounds = _KeptRounds(self._repo)
        return tuple(
            gap
            for gap in self._repo.archive.benchmark_gaps()
            if gap.triggered_ms >= since_ms
            and self._tries.get(_key(gap), 0) < MAX_TRIES
            and rounds.can_fill(gap)
        )

    def _count_tries(self, tried: Sequence[BenchmarkGap]) -> None:
        """给试过仍空着的记一次；补上的、已被清理的不再记着。"""
        left = {_key(gap) for gap in self._repo.archive.benchmark_gaps()}
        kept = {key: n for key, n in self._tries.items() if key in left}
        again = {k: kept.get(k, 0) + 1 for gap in tried if (k := _key(gap)) in left}
        self._tries = {**kept, **again}
        gave_up = sum(n >= MAX_TRIES for n in again.values())
        if gave_up:
            _log.info(
                "autofill_gave_up",
                count=gave_up,
                tries=MAX_TRIES,
                hint="K 线里没有这几段，不再自动补；想再试一次运行 make squeeze-benchfill",
            )


def build_auto_filler(
    repo: SqueezeRepo,
    prefilter: PrefilterRules,
    clock: Clock,
    *,
    max_age_ms: int,
    interval_s: float,
) -> AutoFiller | None:
    """按配置装配；间隔为 0 表示关闭，返回 None。`max_age_ms` 传每轮价格的留存期：比归因的回看期长，

    所以刚回填出来的缺口都还来得及补。
    """
    if interval_s <= 0:
        _log.info("autofill_off")
        return None
    return AutoFiller(
        repo,
        prefilter,
        clock,
        max_age_ms=max_age_ms,
        interval_s=interval_s,
        first_delay_s=FIRST_DELAY_S,
        build=build_gentle_collectors,
    )


class _Job(Protocol):
    async def run(self) -> None: ...


@contextlib.asynccontextmanager
async def running_alongside(job: _Job | None) -> AsyncIterator[None]:
    """`async with` 期间让 `job` 在后台跑，离开时取消并限时等它收尾；None 什么都不做。"""
    if job is None:
        yield
        return
    task = asyncio.create_task(job.run(), name="benchmark_autofill")
    try:
        yield
    finally:
        task.cancel()
        _, unfinished = await asyncio.wait({task}, timeout=STOP_GRACE_S)
        if unfinished:
            _log.error("autofill_abandoned", grace_s=STOP_GRACE_S)
