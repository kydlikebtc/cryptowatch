"""`calc/hl` 的输入与内部类型。除 `HlBlockInputs`、`MoverIdentity`、`MovesState` 外都不出本目录。"""

from __future__ import annotations

from dataclasses import dataclass

from chain.calc.hl.group_flow import NO_FLOWS, GroupFlows
from chain.domain import (
    HlCohortRow,
    HlCtx,
    HlLiqEventRow,
    HlPositionChange,
    HlPositionCur,
    HlTag,
    SourceHealth,
    TakerSide,
    TrackedPosition,
)
from contract import RecentPnl, SmartEvent

__all__ = ["HlBlockInputs", "LiqSuspect", "Move", "MoverIdentity", "MovesState"]


@dataclass(frozen=True, slots=True)
class HlBlockInputs:
    """组装 `hl_positions` 块需要的全部输入。

    Attributes:
        now_ms: 本轮时刻；新鲜度、事件窗口、近 1 小时加减仓都以它为右端。
        ctx: 标的上下文；取不到为 None（此时覆盖率为 null、状态 census）。
        positions: 全部有仓位的被追踪地址，**含已过期的**（新鲜与否由计算器判断），顺序不限。
        hot_n: 热层地址数（含暂无仓位的）。
        universe_n: 已知地址总数。
        was_ok: 覆盖率是否曾经达到过 `ok`（运行时持久化；决定能否进 `degraded`）。
        cohorts: `HlStore.cohorts()` 的结果，含已关闭的。
        changes: 至少覆盖近 `cost_band.flow_window_h` 小时的仓位变化，升序；多给的由计算器裁掉。
        smart_events: `to_smart_events` 的结果，已排序、已截断。
        liq_events: 近 `events.window_h` 小时的强平记录，任意状态；计算器只取 confirmed。
        attributions: 数据署名文案；没有为空。
        health: chain 服务全部数据源的健康状况，顺序即展示顺序。
        cohort_last: 没关闭的原班成员最近一次轮询的状态；不再被追踪（减到小额）的也在内。
        cohort_max_age_h: `cohort_last` 里多久以前的就不算数了。
        cohort_max_unknown_pct: 原班里不知道现状的初始数量占比超过它，剩仓比例给 null；None 不检查。
        group_flows: 各群体近 1 / 24 小时的净变化；算不出的窗口为 None。
        watched_since_ms: 从哪一刻起一直看着（见 `watched_since`）；没盖住整个加减仓窗口时，成本带的
            近 1 小时加仓、减仓都给 null。None 表示不知道，同样给 null。
    """

    symbol: str
    now_ms: int
    ctx: HlCtx | None
    positions: tuple[TrackedPosition, ...]
    hot_n: int
    universe_n: int
    was_ok: bool
    cohorts: tuple[HlCohortRow, ...]
    changes: tuple[HlPositionChange, ...]
    smart_events: tuple[SmartEvent, ...]
    liq_events: tuple[HlLiqEventRow, ...]
    attributions: tuple[str, ...]
    health: tuple[SourceHealth, ...]
    cohort_last: tuple[HlPositionCur, ...] = ()
    cohort_max_age_h: float = 0.0
    cohort_max_unknown_pct: float | None = None
    group_flows: GroupFlows = NO_FLOWS
    watched_since_ms: int | None = None


@dataclass(frozen=True, slots=True)
class MoverIdentity:
    """动向事件里一个地址的身份。只有 `smart` / `weak` 标签或鲸标记的地址才有资格出事件。

    Attributes:
        tag: 画像未完成为 None。
        d7: 近 7 天的已平回合统计；画像未完成为 None。
    """

    tag: HlTag | None
    is_whale: bool
    d7: RecentPnl | None


@dataclass(frozen=True, slots=True)
class Move:
    """一次动作：同一地址同方向、相邻成交间隔不超过合并窗口的若干笔成交。

    Attributes:
        first_tid: 首笔成交编号；事件 id 依赖它，确认前后、重启前后都不变。
        taker_dir: 该地址的方向：buy 加、sell 减（不是主动方）。
        first_ms, last_ms: 首笔与末笔成交的时刻。
        last_tid: 末笔成交编号；同一毫秒里又买又卖时，靠它认出最近的是哪一个动作。
        prev_size: 首笔之前的带符号仓位（预测值）。
        new_size: 末笔之后的带符号仓位；确认前是预测值，确认后是实际值。
        traded_base: 成交数量合计；`traded_usd` 为对应名义额，两者相除即成交均价。
        confirmed: 是否已被末笔之后的轮询确认。
        leverage, entry_px, liq_px: 确认轮询补上；确认时已无仓位或接口不给为 None。
    """

    address: str
    first_tid: int
    taker_dir: TakerSide
    first_ms: int
    last_ms: int
    prev_size: float
    new_size: float
    traded_base: float
    traded_usd: float
    confirmed: bool = False
    leverage: float | None = None
    entry_px: float | None = None
    liq_px: float | None = None
    last_tid: int = 0


@dataclass(frozen=True, slots=True)
class MovesState:
    """动向判定的状态（`calc_states` 的键 "hl.moves"，用 `chain.calc.state_codec` 编解码）。

    Attributes:
        rule_version: 画像规则版本；与当前不符即丢弃重建。
        cursor_ms: 已处理到的成交时刻（不含）：早于它的都处理完了，恰在这一毫秒的只处理了
            `cursor_keys` 里的那些。
        moves: 近 72 小时内**有资格出事件的地址**的动作：到门槛的全部，加上 `recent`、合并与确认
            还用得上的小额动作；按 `(last_ms, last_tid, address, first_tid)` 升序。
        cursor_keys: `cursor_ms` 那一毫秒里已处理的成交 `(tid, address)`，升序。一笔吃单会在同一毫秒
            产生多笔成交，分批投喂时靠它既不漏也不重。
    """

    rule_version: str
    cursor_ms: int
    moves: tuple[Move, ...]
    cursor_keys: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class LiqSuspect:
    """一次疑似强平。

    Attributes:
        row: `status="suspected"` 的记录，可直接落库。
        from_ms, to_ms: 两次观测的时刻；确认查询取 `[from_ms, to_ms]` 之间的成交明细。
    """

    row: HlLiqEventRow
    from_ms: int
    to_ms: int
