"""宇宙运行器：执行 `plan` 选出的请求、维护登记表与预测仓位、消费成交流（规格 5.1–5.3）。"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from typing import Any, Final, Protocol

from chain.domain import HlTag, HlTrade, StreamGap
from chain.ports import ChainStore, HlInfoSource, HlLeaderboardSource, HlStream
from chain.rules import HlUniverseRules, ProfileRules
from chain.universe.budget import WeightBudget
from chain.universe.core import UniverseCore
from chain.universe.loops import every, follow, supervise
from chain.universe.plan import select_census, select_stream_addresses
from chain.universe.types import AccountObservation, Task, UniverseSnapshot
from common.clock import Clock
from common.logging import get_logger
from netkit import CollectorError

__all__ = ["UniverseRunner", "UniverseSink"]

_log = get_logger(__name__)
LEADERBOARD_META_KEY: Final = "hl.leaderboard.validator"
# 以下是运行参数，不是业务阈值。
_TICK_S: Final = 1.0
_FLUSH_S: Final = 60.0
_LEADERBOARD_RETRY_S: Final = 300.0
_MAX_RUNNING: Final = 48
"""同时在途的请求上限：接口变慢时不无限堆积（正常每秒约 7 个、每个不到 1 秒）。"""
_ADDRESS: Final = re.compile(r"0x[0-9a-f]{40}")
Spawn = Callable[[Coroutine[Any, Any, None]], object]


class UniverseSink(Protocol):
    """运行器的下游（由运行时实现）：落库、动向与强平判定都在这里，运行器不 import 计算器。

    回调按发生顺序逐个 await；回调抛异常时运行器记日志后继续，不会停。
    """

    async def on_account(self, observation: AccountObservation) -> None:
        """一次成功的轮询（含用户级订阅推来的状态）。"""
        ...

    async def on_trade(self, trade: HlTrade, sizes: Mapping[str, float]) -> None:
        """一笔至少有一方被追踪的成交。`sizes` 只含被追踪的一方或双方：地址 → 成交**之前**的
        带符号预测仓位。"""
        ...

    async def on_gap(self, gap: StreamGap) -> None:
        """成交流出现缺口；运行器自己已经把热层排进补扫队列。"""
        ...

    async def refresh_profile(self, address: str) -> None:
        """轮到该地址做画像增量；由下游调用 `ProfileService.refresh` 并回写标签。"""
        ...


class UniverseRunner:
    """单实例、常驻。登记表以内存为权威，启动时从库里恢复，定期整行写回。

    判定都在 `UniverseCore`；这里只有网络、回调与落库。
    """

    def __init__(
        self,
        *,
        symbol: str,
        info: HlInfoSource,
        stream: HlStream,
        leaderboard: HlLeaderboardSource,
        store: ChainStore,
        budget: WeightBudget,
        rules: HlUniverseRules,
        profile_rules: ProfileRules,
        clock: Clock,
        sink: UniverseSink,
    ) -> None:
        self._symbol = symbol
        self._info = info
        self._stream = stream
        self._leaderboard = leaderboard
        self._store = store
        self._budget = budget
        self._rules = rules
        self._clock = clock
        self._sink = sink
        self._core = UniverseCore(symbol, rules, profile_rules)
        self._load_lock = asyncio.Lock()
        self._loaded = False
        self._callback_lock = asyncio.Lock()
        self._running = 0
        self._retry_cold = True
        self._stream_targets: tuple[str, ...] = ()
        self._targets_changed = asyncio.Event()

    async def run(self) -> None:
        """常驻运行直到被取消；单个地址或单个循环出错不影响其他循环。

        Raises:
            chain.errors.StorageError: 启动时登记表读不出来。
        """
        await self._ensure_loaded()
        self._retier()
        tiers, ctx = self._rules.tiers, self._rules.ctx
        try:
            async with asyncio.TaskGroup() as group:
                loops: dict[str, Callable[[], Awaitable[object]]] = {
                    "schedule": lambda: self._schedule_forever(group.create_task),
                    "trades": self._read_trades,
                    "ctx": self._read_ctx,
                    "ctx_fallback": lambda: every(ctx.fallback_poll_s, self._poll_ctx_if_silent),
                    "accounts": lambda: follow(
                        lambda: self._stream_targets, self._targets_changed, self._read_accounts
                    ),
                    "leaderboard": self._leaderboard_forever,
                    "retier": lambda: every(tiers.retier_s, self._retier_step),
                    "flush": lambda: every(_FLUSH_S, self._flush_step),
                }
                for name, loop in loops.items():
                    group.create_task(supervise(name, loop), name=f"universe:{name}")
        finally:
            await self._flush()

    async def run_once(self, budget_weight: int) -> None:
        """花掉至多 `budget_weight` 权重跑一轮（普查 + 到期轮询）后返回，给 `once` 命令用。

        不接 WS：标的上下文先用一次 REST 取（计入额度）；不做画像；失败的地址本轮不再重试。
        """
        await self._ensure_loaded()
        await self._refresh_leaderboard()
        weights = self._rules.budget.weights
        left = budget_weight
        if left >= weights.ctx:
            left -= weights.ctx
            await self._poll_ctx()
        self._retry_cold = False
        try:
            async with asyncio.TaskGroup() as group:
                while left >= weights.account and self._core.has_work(self._clock.now_ms()):
                    left -= self._tick(group.create_task, max_cost=left, with_profiles=False)
                    await asyncio.sleep(_TICK_S)
        finally:
            self._retry_cold = True
        self._retier()
        await self._flush()
        _log.info("hl_universe_once_done", spent=budget_weight - left, **self._core.queues.sizes())

    def snapshot(self) -> UniverseSnapshot:
        """当前全貌；同步、只读内存。"""
        return self._core.snapshot(self._clock.now_ms())

    def set_profile_queue(self, addresses: Sequence[str]) -> None:
        """用一份新的待画像名单替换队列（顺序即优先级）。"""
        self._core.queues.set_profiles(addresses)

    def apply_tag(self, address: str, tag: HlTag, tag_version: str) -> None:
        """写回画像标签；下次重排时生效。不认识的地址忽略并记日志。"""
        if not self._core.apply_tag(address, tag, tag_version):
            _log.warning("hl_tag_unknown_address", address=address, tag=tag)

    async def import_addresses(self, addresses: Sequence[str]) -> int:
        """登记一批种子地址并排进核对队列，返回新登记的个数（`seed-import` 用）。

        Raises:
            ValueError: 规则文件没有启用种子，或含非法地址。
        """
        if not self._rules.seed.enabled:
            raise ValueError("规则文件没有启用种子（hl_universe 的 seed.enabled）")
        cleaned = tuple(dict.fromkeys(address.strip().lower() for address in addresses))
        bad = [address for address in cleaned if _ADDRESS.fullmatch(address) is None]
        if bad:
            raise ValueError(f"有 {len(bad)} 个不合法的地址，第一个是 {bad[0]!r}")
        await self._ensure_loaded()
        added = self._core.import_seeds(cleaned, self._clock.now_ms())
        _log.info("hl_seed_imported", given=len(addresses), added=added)
        await self._flush()
        return added

    # ------------------------------------------------------------ 轮询
    async def _schedule_forever(self, spawn: Spawn) -> None:
        while True:
            self._tick(spawn)
            await asyncio.sleep(_TICK_S)

    def _tick(
        self, spawn: Spawn, *, max_cost: int | None = None, with_profiles: bool = True
    ) -> int:
        """派发一拍的任务，返回派出去的权重。"""
        now = self._clock.now_ms()
        self._budget.note_dropped(self._core.collect_events(now))
        tasks = self._core.next_tasks(
            now,
            self._budget.state(),
            room=_MAX_RUNNING - self._running,
            max_cost=max_cost,
            with_profiles=with_profiles,
        )
        for task in tasks:
            self._running += 1
            spawn(self._execute(task))
        return sum(task.cost for task in tasks)

    async def _execute(self, task: Task) -> None:
        try:
            await (self._profile(task) if task.kind == "fills" else self._poll(task))
        finally:
            self._running -= 1

    async def _poll(self, task: Task) -> None:
        try:
            state = await self._info.fetch_account(task.address, category=task.category)
        except Exception as exc:
            self._core.fail(task, self._clock.now_ms(), retry_cold=self._retry_cold)
            level = _log.warning if isinstance(exc, CollectorError) else _log.exception
            level("hl_poll_failed", address=task.address, category=task.category, error=str(exc))
            return
        observation = self._core.complete(task, state, self._clock.now_ms())
        if observation is not None:
            await self._deliver("on_account", self._sink.on_account(observation))

    async def _profile(self, task: Task) -> None:
        try:
            await self._sink.refresh_profile(task.address)
        except Exception as exc:
            _log.exception("hl_profile_refresh_failed", address=task.address, error=str(exc))
        finally:
            self._core.profiled(task.address)

    async def _deliver(self, name: str, call: Coroutine[Any, Any, None]) -> None:
        """回调下游：一次一个、按发生顺序（锁是先到先得的）；失败只记日志。"""
        try:
            async with self._callback_lock:
                await call
        except Exception:
            _log.exception("hl_universe_sink_failed", callback=name)
        finally:
            call.close()  # 排队时被取消的话还没开始执行

    # ------------------------------------------------------------ WS
    async def _read_trades(self) -> None:
        async for item in self._stream.trades(self._symbol):
            if isinstance(item, StreamGap):
                self._core.note_gap(item)
                await self._deliver("on_gap", self._sink.on_gap(item))
                continue
            sizes = self._core.note_trade(item, self._clock.now_ms()).sizes
            if sizes:
                await self._deliver("on_trade", self._sink.on_trade(item, sizes))

    async def _read_ctx(self) -> None:
        async for ctx in self._stream.ctx(self._symbol):
            self._core.marks.add(ctx)

    async def _read_accounts(self, addresses: Sequence[str]) -> None:
        _log.info("hl_user_stream_started", addresses=list(addresses))
        async for state in self._stream.accounts(addresses):
            observation = self._core.absorb(state, self._clock.now_ms())
            if observation is not None:
                await self._deliver("on_account", self._sink.on_account(observation))

    async def _poll_ctx_if_silent(self) -> None:
        age_ms = self._core.marks.age_ms(self._clock.now_ms())
        if age_ms is None or age_ms >= self._rules.ctx.fallback_poll_s * 1000:
            _log.warning("hl_ctx_silent", age_ms=age_ms)
            await self._poll_ctx()

    async def _poll_ctx(self) -> None:
        try:
            self._core.marks.add(await self._info.fetch_ctx(self._symbol))
        except CollectorError as exc:
            _log.warning("hl_ctx_poll_failed", error=str(exc))

    # ------------------------------------------------------------ 登记与落库
    async def _leaderboard_forever(self) -> None:
        while True:
            ok = await self._refresh_leaderboard()
            interval_s = self._rules.census.interval_min * 60
            await asyncio.sleep(interval_s if ok else min(interval_s, _LEADERBOARD_RETRY_S))

    async def _refresh_leaderboard(self) -> bool:
        """一次条件请求；登记先落库、校验值后写，中途崩溃时下次会重取全量。"""
        try:
            validator = await asyncio.to_thread(self._store.get_meta, LEADERBOARD_META_KEY)
            result = await self._leaderboard.fetch(validator)
            now = self._clock.now_ms()
            self._core.leaderboard_ok_ms = now
            if result.not_modified:
                _log.info("hl_leaderboard_not_modified", validator=validator)
                return True
            census = await asyncio.to_thread(select_census, result.rows, now, self._rules)
            added = self._core.merge_leaderboard(result.rows, census)
            _log.info(
                "hl_leaderboard_merged",
                rows=len(result.rows), census=len(census), added=added, validator=result.validator,
            )  # fmt: skip
            if await self._flush() and result.validator is not None:
                await asyncio.to_thread(
                    self._store.set_meta, LEADERBOARD_META_KEY, result.validator
                )
        except Exception as exc:
            _log.exception("hl_leaderboard_failed", error=str(exc))
            return False
        return True

    async def _ensure_loaded(self) -> None:
        async with self._load_lock:
            if self._loaded:
                return
            rows = await asyncio.to_thread(self._store.addresses)
            positions = await asyncio.to_thread(self._store.positions, self._symbol)
            self._core.load(rows, positions, self._clock.now_ms())
            self._loaded = True

    def _retier(self) -> None:
        self._core.retier(self._clock.now_ms())
        limit = self._rules.user_stream.max_addresses
        targets = select_stream_addresses(self._core.registry, limit)
        if set(targets) != set(self._stream_targets):
            self._stream_targets = targets
            self._targets_changed.set()

    async def _retier_step(self) -> None:
        self._retier()

    async def _flush_step(self) -> None:
        await self._flush()
        usage = self._budget.usage()
        _log.info(
            "hl_universe_status",
            used_60s=usage.used_60s, by_category=dict(usage.by_category),
            n_429_24h=usage.n_429_24h, tiers=dict(self._core.registry.tier_counts()),
            **self._core.queues.sizes(),
        )  # fmt: skip

    async def _flush(self) -> bool:
        """把改过的登记行写回库；失败留到下次再写。"""
        rows = self._core.registry.take_dirty()
        if not rows:
            return True
        try:
            await asyncio.to_thread(self._store.upsert_addresses, rows)
        except Exception as exc:
            self._core.registry.mark_dirty(rows)
            _log.exception("hl_universe_flush_failed", rows=len(rows), error=str(exc))
            return False
        return True
