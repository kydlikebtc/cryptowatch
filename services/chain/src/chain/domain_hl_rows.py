"""领域类型 · 地址宇宙与逐户持仓的持久化行（规格第 5.4 节）。经 `chain.domain` 再导出。

单位与可空约定同 `chain.domain_hl`。除 `TrackedPosition` 外，每个类型对应 `chain.db` 的一张表。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from chain.domain_hl import HlPosition, TakerSide
from contract import HlTag, MoveAction, PositionSide

__all__ = [
    "HL_TIERS",
    "AddressSource",
    "ChangeCause",
    "HlAddress",
    "HlAggSample",
    "HlCohortRow",
    "HlLiqEventRow",
    "HlPositionChange",
    "HlPositionCur",
    "HlProfile",
    "HlTier",
    "HlTrackedTrade",
    "LiqEventStatus",
    "TrackedPosition",
]

HlTier = Literal["hot", "warm", "tail", "cold"]
"""地址所在层：热 / 温 / 尾 / 冷（规格 5.3）。"""
AddressSource = Literal["leaderboard", "trades", "seed", "manual"]
"""地址最初从哪里来（规格 5.2）；后来又从别处见到也不改。"""
ChangeCause = Literal["poll", "trade", "liq"]
"""仓位变化是怎么发现的：定时轮询 / 成交触发的轮询 / 已确认的强平。"""
LiqEventStatus = Literal["suspected", "confirmed", "rejected"]
"""强平识别的三个状态；只有 confirmed 对外发布，rejected 是查过之后判定为主动平仓。"""

HL_TIERS: Final[tuple[HlTier, ...]] = ("hot", "warm", "tail", "cold")


@dataclass(frozen=True, slots=True)
class HlAddress:
    """已知地址的登记信息（表 `hl_addresses` 的一行）。内存里的登记表是权威，写库是整行覆盖。

    Attributes:
        last_polled_ms: 最近一次尝试轮询的时刻（含失败的）；从未轮询为 None。
        last_ok_ms: 最近一次轮询成功的时刻；新鲜度按它判断。
        fail_count: 连续失败次数，成功后清零。
        suspended_until_ms: 连续失败过多被暂停到何时；没有暂停为 None。
        btc_size: 配置标的的带符号仓位；从未成功轮询为 None，没有仓位为 0。
        btc_ntl_usd: 配置标的的名义额，≥ 0；同上。
        month_pnl_usd, month_roi_pct, month_vlm_usd: 排行榜的近月表现；不在榜为 None。
        tag: 画像标签；还没完成首次画像为 None。
        is_whale: 鲸标记（按最近一次名义额）。
        tag_version: 打标签时的画像规则版本；tag 为 None 时为 None。
    """

    address: str
    source: AddressSource
    first_seen_ms: int
    tier: HlTier
    pinned: bool = False
    last_polled_ms: int | None = None
    last_ok_ms: int | None = None
    fail_count: int = 0
    suspended_until_ms: int | None = None
    btc_size: float | None = None
    btc_ntl_usd: float | None = None
    account_value_usd: float | None = None
    month_pnl_usd: float | None = None
    month_roi_pct: float | None = None
    month_vlm_usd: float | None = None
    tag: HlTag | None = None
    is_whale: bool = False
    tag_version: str | None = None


@dataclass(frozen=True, slots=True)
class HlPositionCur:
    """某地址在某标的上的最新一份状态（表 `hl_positions_cur`）。

    Attributes:
        ts_ms: 该次轮询的服务端时刻。
        position: 当前仓位；已清零为 None（库里保留一行 size = 0）。
        account_value_usd 等四项与 n_positions: 同 `HlAccountState`。
    """

    address: str
    symbol: str
    ts_ms: int
    position: HlPosition | None
    account_value_usd: float
    total_ntl_usd: float
    maint_margin_usd: float
    withdrawable_usd: float
    n_positions: int

    @property
    def size_base(self) -> float:
        """带符号的仓位；没有仓位为 0。"""
        return 0.0 if self.position is None else self.position.size_base


@dataclass(frozen=True, slots=True)
class HlPositionChange:
    """一次仓位变化（表 `hl_position_changes`；只在数量真的变了时记一行）。

    Attributes:
        prev_size, new_size: 变化前后的带符号仓位，0 表示没有仓位。
        entry_price, liq_price: 变化后的整仓均价与强平价；清零或接口不给为 None。
        mark_price: 观测时的标记价（成本带的近 1 小时加减仓按它归带）。
    """

    ts_ms: int
    address: str
    symbol: str
    prev_size: float
    new_size: float
    entry_price: float | None
    liq_price: float | None
    mark_price: float
    account_value_usd: float | None
    cause: ChangeCause


@dataclass(frozen=True, slots=True)
class HlAggSample:
    """每 60 秒一行的汇总（表 `hl_agg_samples`）。数量只算新鲜仓位。

    Attributes:
        long_base, short_base: 新鲜被追踪仓位的多 / 空合计，都是非负。
        tracked_n: 计入的户数。
        coverage_pct, mark_price, oi_base: 取不到标的上下文时为 None；`oi_base` 是双边之和。
    """

    ts_ms: int
    symbol: str
    long_base: float
    short_base: float
    tracked_n: int
    coverage_pct: float | None
    mark_price: float | None
    oi_base: float | None


@dataclass(frozen=True, slots=True)
class HlTrackedTrade:
    """被追踪地址参与的一笔成交（表 `hl_tracked_trades`，主键 tid + address）。

    Attributes:
        side: 该地址的方向（买加、卖减），不是主动方。
        action: 按 `prev_size_base` 与成交后仓位判定的动作。
        size_base: 成交数量，正数。
        prev_size_base: 成交前的带符号仓位（缓存推算值，可能与实际略有出入）。
    """

    tid: int
    address: str
    symbol: str
    ts_ms: int
    side: TakerSide
    action: MoveAction
    size_base: float
    price: float
    prev_size_base: float

    @property
    def new_size_base(self) -> float:
        """成交后的带符号仓位。"""
        delta = self.size_base if self.side == "buy" else -self.size_base
        return self.prev_size_base + delta


@dataclass(frozen=True, slots=True)
class HlProfile:
    """一个地址在一个窗口上的画像（表 `hl_profiles`，主键 address + window_days）。

    Attributes:
        window_days: 30（判标签用）或 7（动向卡的近 7 天统计）。
        rounds_n: 已平回合数（所有永续标的）。
        win_rate_pct: 盈利回合占比；没有回合为 None。
        net_pnl_usd: 已实现盈亏 − 手续费。
        liq_n: 自己被强平的次数。
        maker_pct: 挂单成交占成交额的比例；没有成交为 None。
        fills_n: 成交条数。
        tag: 只有 30 天窗口有值；7 天窗口恒为 None。
        cursor_ms: 成交明细已经取到的时刻，下次从它之后增量取。
    """

    address: str
    window_days: int
    as_of_ms: int
    rounds_n: int
    win_rate_pct: float | None
    net_pnl_usd: float
    vlm_usd: float
    liq_n: int
    maker_pct: float | None
    fills_n: int
    tag: HlTag | None
    rule_version: str
    cursor_ms: int


@dataclass(frozen=True, slots=True)
class HlCohortRow:
    """成本带「原班地址」登记（表 `hl_cohorts`，主键 band_lo + side + address）。

    Attributes:
        band_lo: 第一次看到仓位（或归零后重开）时，均价所在成本带的下沿。
        first_size_base: 当时的仓位绝对值。
        closed_ms: 该仓位归零或反手的时刻；仍在为 None。同一地址在同一带同方向重开时覆盖旧行。
    """

    band_lo: float
    side: PositionSide
    address: str
    first_ms: int
    first_size_base: float
    closed_ms: int | None = None


@dataclass(frozen=True, slots=True)
class HlLiqEventRow:
    """被追踪大户强平的识别记录（表 `hl_liq_events`，主键 ts_ms + address）。

    Attributes:
        ts_ms: 疑似阶段是发现的时刻；确认后**保持不变**（事件 id 依赖它）。
        side: 被强平的方向。
        size_base, price, ntl_usd: 疑似阶段是估计值（减少量、上次强平价）；确认后为强平成交的合计
            数量、按数量加权的均价、名义额。
        method, closed_pnl_usd: 只有 confirmed 有值。
        prev_account_value_usd: 减仓前最近一次的账户价值。
    """

    ts_ms: int
    address: str
    symbol: str
    side: PositionSide
    size_base: float
    price: float
    ntl_usd: float
    status: LiqEventStatus
    method: str | None = None
    closed_pnl_usd: float | None = None
    prev_account_value_usd: float | None = None


@dataclass(frozen=True, slots=True)
class TrackedPosition:
    """计算器的输入单位：一个被追踪地址当前的仓位及其身份（内存里组装，不落库）。

    Attributes:
        account_value_usd: 最近一次账户价值；没有为 None。
        last_ok_ms: 最近一次轮询成功的时刻，按所在层的时限判断新鲜与否。
    """

    position: HlPosition
    tier: HlTier
    tag: HlTag | None
    is_whale: bool
    account_value_usd: float | None
    last_ok_ms: int
