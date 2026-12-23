"""宇宙的同步内核：登记表、队列、预测仓位与价格区间合在一起，不做任何 IO（规格 5.1–5.3）。

`UniverseRunner` 只负责网络、回调与落库；这里的每个方法都是「喂一件事、改内存、返回结果」，
所以同一份录制数据回放两次结果相同，24 小时回放也不需要事件循环。
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Literal

from chain.domain import (
    HlAccountState,
    HlAddress,
    HlLeaderRow,
    HlPositionCur,
    HlTag,
    HlTrade,
    StreamGap,
    TrackedPosition,
)
from chain.rules import HlUniverseRules, ProfileRules
from chain.universe.discovery import EventDebouncer, TradeDiscovery
from chain.universe.marks import MarkHistory
from chain.universe.plan import plan
from chain.universe.predicted import PredictedSizes
from chain.universe.queues import WorkQueues
from chain.universe.registry import Registry
from chain.universe.types import AccountObservation, BudgetState, Task, UniverseSnapshot
from common.logging import get_logger

__all__ = ["TradeEffect", "UniverseCore"]

_log = get_logger(__name__)
_MINUTE_MS: Final = 60_000
_HOUR_MS: Final = 3_600_000
Cause = Literal["poll", "trade"]


@dataclass(frozen=True, slots=True)
class TradeEffect:
    """一笔成交的影响。

    Attributes:
        sizes: 被追踪的一方或双方在成交之前的预测仓位；都没被追踪为空。
        found: 刚达到门槛、已排进探测队列的地址。
    """

    sizes: dict[str, float]
    found: tuple[str, ...]


class UniverseCore:
    """见模块说明。时刻全部由调用方传入。"""

    def __init__(self, symbol: str, rules: HlUniverseRules, profile_rules: ProfileRules) -> None:
        self.symbol = symbol
        self.registry = Registry(rules)
        self.marks = MarkHistory(rules.ctx.max_age_s * 1000)
        self.queues = WorkQueues(rules.probe.max_per_min * rules.probe.window_min)
        self.leaderboard_ok_ms: int | None = None
        self._rules = rules
        self._profile_rules = profile_rules
        self._predicted = PredictedSizes()
        self._discovery = TradeDiscovery(rules.probe)
        self._debouncer = EventDebouncer(rules.event)
        self._dropped: deque[tuple[int, int]] = deque()
        self._drops_unlogged = 0
        self._drops_logged_ms: int | None = None
        self._last_success_ms: int | None = None

    # ------------------------------------------------------------ 启动
    def load(
        self, rows: Sequence[HlAddress], positions: Sequence[HlPositionCur], now_ms: int
    ) -> None:
        """从库里恢复登记表与最近仓位，把还没查过的地址重新排进普查。

        停机期间的成交已经错过：只有仍在新鲜度时限内的仓位才拿来做预测，其余等第一次轮询。
        """
        self.registry.load(rows, positions)
        self.registry.sync_pinned(self._rules.pinned, now_ms)
        never = [r for r in self.registry if r.last_polled_ms is None and r.tier == "cold"]
        never.sort(key=lambda r: (r.source != "seed", -(r.month_vlm_usd or 0.0), r.address))
        self.queues.census.extend(row.address for row in never)
        for row in self.registry:
            cur = self.registry.position(row.address)
            limit_s = self._rules.freshness_s.limit_s(row.tier)
            if cur is None or limit_s is None or row.last_ok_ms is None:
                continue
            if now_ms - row.last_ok_ms <= limit_s * 1000:
                self._predicted.rebase(row.address, cur.ts_ms, cur.size_base)
        _log.info(
            "hl_universe_loaded",
            universe_n=len(self.registry), tiers=dict(self.registry.tier_counts()),
            census_queued=len(self.queues.census), tracked=len(self._predicted),
        )  # fmt: skip

    # ------------------------------------------------------------ 调度
    def next_tasks(
        self,
        now_ms: int,
        state: BudgetState,
        *,
        room: int,
        max_cost: int | None = None,
        with_profiles: bool = True,
    ) -> list[Task]:
        """这一拍要执行的任务；选中的已经登记为进行中，做完必须调 `complete` / `fail` / `profiled`。

        Args:
            room: 还能同时发多少个请求。
            max_cost: 这一拍最多派出多少权重（`run_once` 的总额度）；None 只看预算。
            with_profiles: `run_once` 不做画像。
        """
        if max_cost is not None:
            state = replace(state, available=min(state.available, max_cost))
        queues = self.queues.state(with_profiles=with_profiles)
        rows = {row.address: row for row in self.registry.due_rows(now_ms)}
        for address in (*queues.events, *queues.probes, *queues.census, *queues.profiles):
            row = self.registry.get(address)
            if row is not None:
                rows[address] = row
        tasks = plan(now_ms, tuple(rows.values()), state, queues, self._rules)[: max(0, room)]
        for task in tasks:
            self.queues.start(task)
        return tasks

    def collect_events(self, now_ms: int) -> int:
        """把去抖到期的地址排进刷新队列，返回因超过每分钟上限丢弃的个数。

        去抖期间已经轮询过（且不早于最后一笔成交）的不再重拉。
        """
        due, dropped = self._debouncer.pop_due(now_ms)
        for address in due:
            if not self._predicted.is_settled(address):
                self.queues.events.push(address)
        if dropped:
            self._note_dropped(now_ms, dropped)
        return dropped

    def has_work(self, now_ms: int) -> bool:
        """还有没有不看额度就该做的轮询（`run_once` 用来判断一轮是否跑完）。"""
        return self.queues.polls_pending() or bool(self.registry.due_rows(now_ms))

    # ------------------------------------------------------------ 轮询结果
    def complete(self, task: Task, state: HlAccountState, now_ms: int) -> AccountObservation | None:
        """一次成功的轮询；返回值见 `absorb`。"""
        self.queues.polling.discard(task.address)
        self._last_success_ms = now_ms
        cause: Cause = "trade" if task.category == "event" else "poll"
        return self.absorb(state, now_ms, cause=cause, probe=task.category == "probe")

    def absorb(
        self, state: HlAccountState, now_ms: int, *, cause: Cause = "poll", probe: bool = False
    ) -> AccountObservation | None:
        """并入一份账户状态（轮询结果，或用户级订阅推来的）。

        Returns:
            交给下游的观测；比手上的还旧（请求与推送交错）时为 None，只刷新时刻。
        """
        address = state.address
        self.queues.rescan.discard(address)
        prev = self.registry.position(address)
        row = self.registry.get(address) or HlAddress(address, "trades", now_ms, "cold")
        if prev is not None and state.ts_ms < prev.ts_ms:
            self.registry.put(_touched(row, now_ms))
            return None
        cur = _to_cur(state, self.symbol)
        self.registry.put_position(cur)
        self._settle(row, cur, now_ms, probe=probe)
        ctx = self.marks.current(now_ms)
        price_lo, price_hi = self.marks.range_between(prev, now_ms)
        mark = None if ctx is None else ctx.mark_price
        return AccountObservation(prev, state, cur, cause, mark, price_lo, price_hi)

    def _settle(self, row: HlAddress, cur: HlPositionCur, now_ms: int, *, probe: bool) -> None:
        """更新名义额与鲸标记、够格的升层，并校准预测仓位。"""
        notional = 0.0 if cur.position is None else cur.position.position_usd
        admit_usd = self._rules.probe.admit_usd if probe else self._rules.tiers.min_usd
        final = self.registry.settle(
            _touched(
                row,
                now_ms,
                btc_size=cur.size_base,
                btc_ntl_usd=notional,
                account_value_usd=cur.account_value_usd,
                is_whale=notional >= self._profile_rules.whale.min_usd,
            ),
            admit_usd,
        )
        if final.tier == "cold":
            self._predicted.drop(row.address)
            self._discovery.forget(row.address)
        else:
            self._predicted.rebase(row.address, cur.ts_ms, cur.size_base)
        if final.tier != row.tier or probe:
            _log.info(
                "hl_probe_result" if probe else "hl_tier_promoted",
                address=row.address, tier_from=row.tier, tier=final.tier,
                ntl_usd=round(notional), is_whale=final.is_whale,
            )  # fmt: skip

    def fail(self, task: Task, now_ms: int, *, retry_cold: bool = True) -> None:
        """一次失败的轮询。

        自上次轮询该地址以来别的地址一个都没成功过，说明是接口整体不可用：不记到这个地址头上，
        否则断网十分钟就会把整个热层暂停 24 小时。
        """
        address = task.address
        self.queues.polling.discard(address)
        if task.category == "probe":
            self._discovery.forget(address)
        row = self.registry.get(address)
        if row is None:
            return
        outage = self._last_success_ms is None or self._last_success_ms < (row.last_polled_ms or 0)
        rules = self._rules.failure
        fails = row.fail_count if outage else row.fail_count + 1
        suspended: int | None = None
        if not outage and fails >= rules.max_consecutive:
            suspended = now_ms + round(rules.suspend_h * _HOUR_MS)
        self.registry.put(
            replace(row, last_polled_ms=now_ms, fail_count=fails, suspended_until_ms=suspended)
        )
        if suspended is not None:
            _log.warning(
                "hl_address_suspended", address=address, fail_count=fails, until_ms=suspended
            )
            self.queues.drop(address)
        elif task.category == "cold" and retry_cold:
            self.queues.census.push(address)  # 否则要等到下一个复查周期（7 天）才会再查

    def profiled(self, address: str) -> None:
        """一个地址的画像增量做完了（无论成败）。"""
        self.queues.profiling.discard(address)

    # ------------------------------------------------------------ 成交流
    def note_trade(self, trade: HlTrade, now_ms: int) -> TradeEffect:
        """一笔成交：推算被追踪方的仓位、排去抖刷新、发现新地址。"""
        found = self._discovery.observe(trade, _Known(self, now_ms))
        for address in found:
            if not self.queues.probes.push(address):
                self._discovery.forget(address)
                _log.warning("hl_probe_queue_full", queued=len(self.queues.probes))
        if trade.buyer != trade.seller:
            for address in (trade.buyer, trade.seller):
                row = self.registry.get(address)
                if row is not None and row.tier != "cold":
                    self._debouncer.touch(address, now_ms)
        return TradeEffect(self._predicted.apply(trade), found)

    def note_gap(self, gap: StreamGap) -> int:
        """成交流断过：热层排到普查前面补扫一轮（经预算排队，不突发），返回排了多少个。"""
        hot = sorted(row.address for row in self.registry if row.tier == "hot")
        self.queues.rescan.extend(hot)
        _log.warning(
            "hl_trades_gap", from_ms=gap.from_ms, to_ms=gap.to_ms,
            gap_ms=gap.to_ms - gap.from_ms, rescan=len(hot),
        )  # fmt: skip
        return len(hot)

    def recently_checked(self, address: str, now_ms: int) -> bool:
        """不必（再）探测：已经被追踪、正在排队，或是冷层地址但累计窗口之内刚查过。

        冷层地址成交变大时照样进探测队列，不用等 7 天一次的复查。
        """
        row = self.registry.get(address)
        if row is None:
            return address in self.queues.probes or address in self.queues.polling
        if row.tier != "cold" or address in self.queues.probes:
            return True
        polled_ms = row.last_polled_ms
        window_ms = self._rules.probe.window_min * _MINUTE_MS
        return polled_ms is not None and now_ms - polled_ms < window_ms

    # ------------------------------------------------------------ 登记
    def retier(self, now_ms: int) -> Counter[str]:
        """定期重排，返回各方向的变动个数（如 `"hot>warm"`）。"""
        moves: Counter[str] = Counter()
        for old, new in self.registry.retier(now_ms):
            moves[f"{old.tier}>{new.tier}"] += 1
            if new.tier == "cold":
                self._predicted.drop(new.address)
                self._discovery.forget(new.address)
            elif old.tier == "cold":
                # 刚被追踪（多半是刚打上标签）：先查一次才知道从多少仓位开始推算
                self.queues.rescan.push(new.address)
        _log.info(
            "hl_universe_retiered", moves=dict(moves), tiers=dict(self.registry.tier_counts())
        )
        return moves

    def merge_leaderboard(self, rows: Sequence[HlLeaderRow], census: Sequence[HlAddress]) -> int:
        """并入一份新的排行榜，返回新登记的地址数。

        已认识的只更新近月表现（不在榜的清空）；没见过的按给定顺序登记并排进普查。
        """
        self.registry.merge_months(rows)
        fresh = self.registry.add_new(census)
        self.queues.census.extend(fresh)
        return len(fresh)

    def import_seeds(self, addresses: Iterable[str], now_ms: int) -> int:
        """登记种子地址，排到普查前面逐个核对；返回新登记的个数。"""
        fresh = self.registry.add_new(HlAddress(a, "seed", now_ms, "cold") for a in addresses)
        self.queues.rescan.extend(fresh)
        return len(fresh)

    def apply_tag(self, address: str, tag: HlTag, tag_version: str) -> bool:
        """写回画像标签，下次重排时生效；不认识的地址返回 False。"""
        row = self.registry.get(address)
        if row is None:
            return False
        self.registry.put(replace(row, tag=tag, tag_version=tag_version))
        return True

    # ------------------------------------------------------------ 只读
    def snapshot(self, now_ms: int) -> UniverseSnapshot:
        """当前全貌。`positions` 只含不在冷层的地址（冷层的仓位从不计入）。"""
        while self._dropped and self._dropped[0][0] <= now_ms - _HOUR_MS:
            self._dropped.popleft()
        return UniverseSnapshot(
            ts_ms=now_ms,
            ctx=self.marks.current(now_ms),
            positions=tuple(
                tracked for row in self.registry if (tracked := self._tracked(row)) is not None
            ),
            tier_counts=self.registry.tier_counts(),
            universe_n=len(self.registry),
            dropped_events_1h=sum(count for _, count in self._dropped),
            leaderboard_last_ok_ms=self.leaderboard_ok_ms,
        )

    # ------------------------------------------------------------ 内部
    def _note_dropped(self, now_ms: int, dropped: int) -> None:
        """记下丢弃的次数；成交风暴里每秒都在丢，日志至多一分钟一条、带累计数。"""
        self._dropped.append((now_ms, dropped))
        self._drops_unlogged += dropped
        last_ms = self._drops_logged_ms
        if last_ms is not None and now_ms - last_ms < _MINUTE_MS:
            return
        _log.warning(
            "hl_events_dropped", dropped=self._drops_unlogged, queued=len(self.queues.events)
        )
        self._drops_unlogged = 0
        self._drops_logged_ms = now_ms

    def _tracked(self, row: HlAddress) -> TrackedPosition | None:
        cur = self.registry.position(row.address)
        if row.tier == "cold" or row.last_ok_ms is None or cur is None or cur.position is None:
            return None
        return TrackedPosition(
            cur.position, row.tier, row.tag, row.is_whale, cur.account_value_usd, row.last_ok_ms
        )


class _Known:
    """给 `TradeDiscovery` 的「已知地址」视图。"""

    def __init__(self, core: UniverseCore, now_ms: int) -> None:
        self._core = core
        self._now_ms = now_ms

    def __contains__(self, address: object) -> bool:
        return isinstance(address, str) and self._core.recently_checked(address, self._now_ms)


def _touched(row: HlAddress, now_ms: int, **fields: Any) -> HlAddress:
    """刚轮询成功的行：刷新时刻、清掉失败记录，连同其他字段一次换好。"""
    return replace(
        row, last_polled_ms=now_ms, last_ok_ms=now_ms, fail_count=0, suspended_until_ms=None,
        **fields,
    )  # fmt: skip


def _to_cur(state: HlAccountState, symbol: str) -> HlPositionCur:
    position = next((p for p in state.positions if p.symbol == symbol), None)
    return HlPositionCur(
        address=state.address,
        symbol=symbol,
        ts_ms=state.ts_ms,
        position=position,
        account_value_usd=state.account_value_usd,
        total_ntl_usd=state.total_ntl_usd,
        maint_margin_usd=state.maint_margin_usd,
        withdrawable_usd=state.withdrawable_usd,
        n_positions=state.n_positions,
    )
