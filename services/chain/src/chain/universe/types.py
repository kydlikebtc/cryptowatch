"""地址宇宙的调度类型（规格 5.1–5.3）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from chain.domain import (
    BudgetCategory,
    HlAccountState,
    HlCtx,
    HlPositionCur,
    HlTier,
    TrackedPosition,
)

__all__ = [
    "AccountObservation",
    "BudgetState",
    "QueueState",
    "Task",
    "TaskKind",
    "UniverseSnapshot",
]

TaskKind = Literal["account", "fills"]
"""account 拉一次账户状态；fills 对一个地址做一次画像增量（交给 `UniverseSink`）。"""


@dataclass(frozen=True, slots=True)
class Task:
    """调度器选出来的一个请求。

    Attributes:
        cost: 预估权重；fills 只算一页的基础权重，附加部分由客户端补记。
        due_ms: 本来应该在什么时候执行（越早越急）；没有节奏的类别为 0。
    """

    category: BudgetCategory
    kind: TaskKind
    address: str
    cost: int
    due_ms: int


@dataclass(frozen=True, slots=True)
class BudgetState:
    """调度时的额度状况（`WeightBudget.state()` 给出，纯数据）。

    Attributes:
        available: 桶里现在有多少额度；暂停期间为 0。
        spent_60s: (类别, 近 60 秒已花的权重)，按 `BUDGET_CATEGORIES` 的顺序、七类齐全。
        paused_until_ms: 全体暂停到何时；没有暂停为 None。
        rate_factor: 1 为正常，半速期间为 `half_speed_factor`；各类别配额按它同比缩减。
    """

    available: float
    spent_60s: tuple[tuple[BudgetCategory, int], ...]
    paused_until_ms: int | None
    rate_factor: float


@dataclass(frozen=True, slots=True)
class QueueState:
    """等待执行的地址队列，都是先进先出、已去重。

    Attributes:
        events: 去抖到期、要因成交重拉的地址。
        probes: 等探测的新地址。
        census: 排行榜普查、种子核对、重连补扫的地址。
        profiles: 等画像增量的地址。
        in_flight: 正在请求中的地址；不再重复派发。
    """

    events: tuple[str, ...] = ()
    probes: tuple[str, ...] = ()
    census: tuple[str, ...] = ()
    profiles: tuple[str, ...] = ()
    in_flight: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class AccountObservation:
    """一次成功的轮询，交给 `UniverseSink` 落库与判定。

    Attributes:
        prev: 该地址上一次的状态；第一次见到为 None。
        state, cur: 本次的完整账户状态，与它对应的落库行。
        cause: 是定时轮询还是成交触发。
        mark_price: 观测时的标记价；还没有标的上下文为 None。
        price_lo, price_hi: 两次观测期间的标记价区间（含两端）；没有为 None。
    """

    prev: HlPositionCur | None
    state: HlAccountState
    cur: HlPositionCur
    cause: Literal["poll", "trade"]
    mark_price: float | None
    price_lo: float | None
    price_hi: float | None


@dataclass(frozen=True, slots=True)
class UniverseSnapshot:
    """某一刻的宇宙全貌（不可变；`UniverseRunner.snapshot()` 给出）。

    Attributes:
        ctx: 最近的标的上下文；超过规则文件的 `ctx.max_age_s` 没更新视为没有，为 None。
        positions: 有仓位的全部被追踪地址，含已过期的。
        tier_counts: (层, 地址数)，按 `HL_TIERS` 的顺序、四层齐全。
        universe_n: 已知地址总数。
        dropped_events_1h: 近 1 小时因溢出丢弃的成交触发次数。
        leaderboard_last_ok_ms: 排行榜最近一次成功（含未变化）的时刻；从未成功为 None。
    """

    ts_ms: int
    ctx: HlCtx | None
    positions: tuple[TrackedPosition, ...]
    tier_counts: tuple[tuple[HlTier, int], ...]
    universe_n: int
    dropped_events_1h: int
    leaderboard_last_ok_ms: int | None
