"""调度核心与分层（规格 5.1 / 5.3）：纯函数，可用录制数据回放。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Final

from chain.domain import BudgetCategory, HlAddress, HlLeaderRow, HlTag, HlTier
from chain.rules import HlUniverseRules
from chain.universe.types import BudgetState, QueueState, Task, TaskKind

__all__ = ["assign_tiers", "is_forced_hot", "plan", "select_census", "select_stream_addresses"]

_MS: Final = 1000
_HOT_TAGS: Final[frozenset[HlTag]] = frozenset({"smart", "weak"})
_TIER_OF: Final[Mapping[BudgetCategory, HlTier]] = {
    "hot": "hot", "warm": "warm", "tail": "tail",
}  # fmt: skip


# ---------------------------------------------------------------- 调度


def plan(
    now_ms: int,
    addresses: Sequence[HlAddress],
    budget_state: BudgetState,
    queues: QueueState,
    rules: HlUniverseRules,
) -> list[Task]:
    """这一拍该执行哪些请求，按执行顺序排列；合计权重不超过 `budget_state.available`。

    - 按 `budget.priority` 从高到低取：各类别近 60 秒已花 + 本次派发不超过自己的配额
      （半速期间同比缩减）；`cold` 没有配额，只用高优先级都取完之后剩下的速率。
    - 热层放不进自己配额的部分，等其他类别都取完之后、在 `cold` 之前借用剩下的速率（半速期间
      不借）：额度闲着却让大仓位过期，覆盖率与清算地图会白白变差。
    - `hot` / `warm` / `tail` 取 `last_polled_ms + 层间隔` 已到期的地址，最久没更新的在前；
      冷层复查与 `queues.census` 都记在 `cold`，普查在前。
    - 暂停期间返回空列表。`in_flight` 与还在 `suspended_until_ms` 之内的地址不派发；同一地址
      一拍里至多一个 account 任务。
    - 平手一律按地址字典序，结果是确定的。

    轮到某个任务而额度不够时，本拍到此为止、不往更低的优先级找便宜的：否则单价高的画像任务
    会一直被单价低的尾层与普查抢走额度，永远攒不够。
    """
    if budget_state.paused_until_ms is not None and now_ms < budget_state.paused_until_ms:
        return []
    blocked = queues.in_flight | {row.address for row in addresses if _suspended(row, now_ms)}
    remaining = budget_state.available
    taken: set[tuple[TaskKind, str]] = set()
    tasks: list[Task] = []
    for category, left in _turns(budget_state, rules):
        for task in _lane(category, now_ms, addresses, queues, rules):
            key = (task.kind, task.address)
            if task.address in blocked or key in taken:
                continue
            if task.cost > left:
                break
            if task.cost > remaining:
                return tasks
            tasks.append(task)
            taken.add(key)
            left -= task.cost
            remaining -= task.cost
    return tasks


def _turns(state: BudgetState, rules: HlUniverseRules) -> Iterator[tuple[BudgetCategory, float]]:
    """依次轮到的类别与它还能花多少；`cold` 之前给热层一次借用余量的机会。"""
    seen: set[BudgetCategory] = set()
    for category in rules.budget.priority:
        if category == "cold" and "hot" in seen and state.rate_factor >= 1:
            yield "hot", math.inf
        seen.add(category)
        yield category, _quota_left(category, state, rules)


def _suspended(row: HlAddress, now_ms: int) -> bool:
    return row.suspended_until_ms is not None and now_ms < row.suspended_until_ms


def _quota_left(category: BudgetCategory, state: BudgetState, rules: HlUniverseRules) -> float:
    quota: float | None = rules.budget.quotas_per_min.of(category)
    if quota is None:
        return math.inf
    if category == "probe":
        quota = min(quota, rules.probe.max_per_min * rules.budget.weights.account)
    return quota * state.rate_factor - dict(state.spent_60s).get(category, 0)


def _lane(
    category: BudgetCategory,
    now_ms: int,
    addresses: Sequence[HlAddress],
    queues: QueueState,
    rules: HlUniverseRules,
) -> Iterator[Task]:
    """某个类别的候选任务，按执行顺序逐个产出。"""
    weights = rules.budget.weights
    queued: dict[BudgetCategory, tuple[str, ...]] = {
        "event": queues.events, "probe": queues.probes, "cold": queues.census,
    }  # fmt: skip
    if category == "profile":
        for address in queues.profiles:
            yield Task(category, "fills", address, weights.fills_page, 0)
        return
    for address in queued.get(category, ()):
        yield Task(category, "account", address, weights.account, 0)
    tier = "cold" if category == "cold" else _TIER_OF.get(category)
    if tier is not None:
        for due_ms, row in _due(tier, now_ms, addresses, rules):
            yield Task(category, "account", row.address, weights.account, due_ms)


def _due(
    tier: HlTier, now_ms: int, addresses: Sequence[HlAddress], rules: HlUniverseRules
) -> list[tuple[int, HlAddress]]:
    """该层到期的地址，最久没更新的在前；从未轮询过的排最前、`due_ms` 为 0。"""
    interval_ms = round(rules.tiers.interval_s(tier) * _MS)
    due = [
        (0 if row.last_polled_ms is None else row.last_polled_ms + interval_ms, row)
        for row in addresses
        if row.tier == tier
        and (row.last_polled_ms is None or row.last_polled_ms + interval_ms <= now_ms)
    ]
    return sorted(due, key=lambda item: (item[0], item[1].address))


# ---------------------------------------------------------------- 分层


def is_forced_hot(row: HlAddress) -> bool:
    """不看排名也留在热层：置顶、鲸、带 `smart` / `weak` 标签且有仓位的。"""
    return row.pinned or row.is_whale or (_is_tagged(row) and (row.btc_ntl_usd or 0.0) > 0)


def _is_tagged(row: HlAddress) -> bool:
    return row.tag in _HOT_TAGS


def assign_tiers(
    addresses: Sequence[HlAddress], now_ms: int, rules: HlUniverseRules
) -> tuple[HlAddress, ...]:
    """按最新名义额重排各地址的层；返回**层或鲸标记发生变化**的行（其余字段不变）。

    `hot` = 名义额最大的 `hot_n` 个 ∪ 置顶 ∪ 鲸 ∪ 有仓位的 `smart` / `weak` 标签；`warm` = 其后
    `warm_n` 个；`tail` = 其余不小于 `min_usd` 的，加上暂时没有仓位的 `smart` / `weak` 标签；
    `cold` = 名义额不足或没有仓位。升层立即生效；降层要求排名超出层容量的 `demote_ratio` 倍。
    从未成功轮询的地址保持原层。

    空仓的标签地址留在尾层而不是热层：画像候选有好几百个，都按 120 秒轮询会把最大的一批仓位挤过期。
    它们仍被追踪，一开仓就由成交流触发刷新，动向照样抓得到。

    鲸的门槛在 `profiles_v1.json`、不在本函数拿得到的规则里，所以这里只读 `is_whale`；它由运行器
    在每次轮询成功时更新。`now_ms` 不参与判定（分层只看最近一次名义额）。

    Args:
        now_ms: 只为与其他调度函数的签名一致而保留。
    """
    known = [row for row in addresses if row.last_ok_ms is not None]
    ranked = sorted(
        (row for row in known if (row.btc_ntl_usd or 0.0) >= rules.tiers.min_usd),
        key=lambda row: (-(row.btc_ntl_usd or 0.0), row.address),
    )
    rank_of = {row.address: rank for rank, row in enumerate(ranked, start=1)}
    changed: list[HlAddress] = []
    for row in known:
        tier = _target_tier(row, rank_of.get(row.address), rules)
        if tier != row.tier:
            changed.append(replace(row, tier=tier))
    return tuple(changed)


def _target_tier(row: HlAddress, rank: int | None, rules: HlUniverseRules) -> HlTier:
    if is_forced_hot(row):
        return "hot"
    if rank is None:
        return "tail" if _is_tagged(row) else "cold"
    tiers = rules.tiers
    keep_hot = tiers.demote_ratio if row.tier == "hot" else 1.0
    if rank <= tiers.hot_n * keep_hot:
        return "hot"
    keep_warm = tiers.demote_ratio if row.tier in ("hot", "warm") else 1.0
    if rank <= (tiers.hot_n + tiers.warm_n) * keep_warm:
        return "warm"
    return "tail"


# ---------------------------------------------------------------- 选地址


def select_census(
    rows: Iterable[HlLeaderRow], now_ms: int, rules: HlUniverseRules
) -> tuple[HlAddress, ...]:
    """排行榜里要普查的地址（规格 5.2），按近月成交额降序、同额按地址升序。

    普查集合 =「近 30 天有成交」∪「历史有成交且账户价值 ≥ `census.min_account_value_usd`」。
    返回的是**新登记行**（`source="leaderboard"`、`tier="cold"`、带近月 pnl / roi / vlm）；
    是否已经认识、要不要合并近月数据由运行器处理。
    """
    floor = rules.census.min_account_value_usd
    wanted = {
        row.address: row
        for row in rows
        if row.month.vlm_usd > 0 or (row.all_time.vlm_usd > 0 and row.account_value_usd >= floor)
    }
    ordered = sorted(wanted.values(), key=lambda row: (-row.month.vlm_usd, row.address))
    return tuple(
        HlAddress(
            address=row.address,
            source="leaderboard",
            first_seen_ms=now_ms,
            tier="cold",
            month_pnl_usd=row.month.pnl_usd,
            month_roi_pct=row.month.roi_pct,
            month_vlm_usd=row.month.vlm_usd,
        )
        for row in ordered
    )


def select_stream_addresses(rows: Iterable[HlAddress], limit: int) -> tuple[str, ...]:
    """用户级订阅的名额给谁（规格 5.1）：先置顶，再带 `smart` / `weak` 标签的，各按名义额降序。"""

    def order(row: HlAddress) -> tuple[bool, float, str]:
        return (not row.pinned, -(row.btc_ntl_usd or 0.0), row.address)

    wanted = sorted((row for row in rows if row.pinned or row.tag in _HOT_TAGS), key=order)
    return tuple(row.address for row in wanted[:limit])
