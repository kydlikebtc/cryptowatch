"""领域类型 · Hyperliquid 接口数据与权重占用（规格第 4.1 节）。经 `chain.domain` 再导出。

约定（与 `market.domain` 相同）：时间一律 UTC 毫秒；`*_base` 是标的币数量；`*_usd` 是美元（不是
百万）；`*_pct` 是百分数；价格是美元；可空字段为 None 表示「不提供 / 没取到」，不是 0。
地址一律是小写的 0x + 40 位十六进制，**只在服务内部与日志里出现**，进入对外的块之前必须换成
`contract.addr_id` / `contract.addr_short`。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from contract import PositionSide

__all__ = [
    "BUDGET_CATEGORIES",
    "BudgetCategory",
    "BudgetUsage",
    "HlAccountState",
    "HlCtx",
    "HlFill",
    "HlLeaderRow",
    "HlPosition",
    "HlTrade",
    "LeaderWindow",
    "LeaderboardResult",
    "MarginMode",
    "StreamGap",
    "TakerSide",
]

TakerSide = Literal["buy", "sell"]
MarginMode = Literal["cross", "isolated"]
BudgetCategory = Literal["event", "hot", "probe", "warm", "profile", "tail", "cold"]
"""权重预算的类别（规格 5.1 的表），顺序即默认优先级。"""

BUDGET_CATEGORIES: Final[tuple[BudgetCategory, ...]] = (
    "event", "hot", "probe", "warm", "profile", "tail", "cold",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class HlCtx:
    """标的上下文（WS `activeAssetCtx`，断线时退回 REST）。

    Attributes:
        ts_ms: 收到的时刻（报文不带时间）。
        mark_price: 标记价；HL 持仓层的「现价」一律用它。
        oracle_price: 预言机价。
        mid_price: 盘口中间价；盘口单边为空时接口不给。
        oi_base: 全市场 OI，**多空两侧之和**（接口原值）；与 CEX 单边 OI 比较前先除以 2。
        funding_rate_pct: 每小时资金费率，百分数。
        day_volume_usd: 近 24 小时成交额。
    """

    symbol: str
    ts_ms: int
    mark_price: float
    oracle_price: float
    mid_price: float | None
    oi_base: float
    funding_rate_pct: float
    day_volume_usd: float | None = None


@dataclass(frozen=True, slots=True)
class HlPosition:
    """一个地址在一个标的上的仓位。

    Attributes:
        ts_ms: 所在 `HlAccountState.ts_ms`。
        size_base: **带符号**：多为正、空为负；不会是 0（没有仓位就没有这个对象）。
        entry_price: 整仓均价。
        position_usd: 接口给的名义额，≥ 0。
        unrealized_usd: 接口给的浮盈亏；计算器一律按当前标记价重算，不直接用它。
        liq_price: 强平价；统一账户 / 组合保证金、杠杆不超过 1 倍的多头没有，为 None。
        leverage: 杠杆倍数。
        funding_since_open_usd: 开仓以来累计资金费，付出为正（接口口径）。
    """

    address: str
    symbol: str
    ts_ms: int
    size_base: float
    entry_price: float
    position_usd: float
    unrealized_usd: float
    liq_price: float | None
    margin_mode: MarginMode
    leverage: float
    margin_used_usd: float
    funding_since_open_usd: float

    @property
    def side(self) -> PositionSide:
        """持仓方向。"""
        return "long" if self.size_base > 0 else "short"


@dataclass(frozen=True, slots=True)
class HlAccountState:
    """一个地址的账户状态（一次轮询的结果）。

    Attributes:
        ts_ms: 响应里的服务端时刻。
        account_value_usd: 永续账户价值。
        total_ntl_usd: 全部标的的名义额合计。
        withdrawable_usd: 可提金额。
        positions: **只保留配置标的**的仓位；没有仓位为空。
        n_positions: 全部标的的仓位数（含没有保留的）。
    """

    address: str
    ts_ms: int
    account_value_usd: float
    total_ntl_usd: float
    maint_margin_usd: float
    withdrawable_usd: float
    positions: tuple[HlPosition, ...]
    n_positions: int


@dataclass(frozen=True, slots=True)
class HlTrade:
    """公开成交流里的一笔成交。

    Attributes:
        taker_side: 主动方方向（买 / 卖）；与接口 `side` 取值的对应关系写在解析函数里。
        buyer, seller: 买方、卖方地址（小写）。
        tid: 成交编号，全市场唯一。
        hash: 链上交易哈希。
    """

    symbol: str
    ts_ms: int
    price: float
    size_base: float
    taker_side: TakerSide
    buyer: str
    seller: str
    tid: int
    hash: str


@dataclass(frozen=True, slots=True)
class StreamGap:
    """断线 / 重连造成的成交流缺口 `[from_ms, to_ms]`；收到后要对热层补扫一轮。"""

    symbol: str
    from_ms: int
    to_ms: int


@dataclass(frozen=True, slots=True)
class HlFill:
    """一个地址的一笔成交明细（`userFillsByTime`）。

    Attributes:
        side: 该地址的方向（买 / 卖），不是主动方。
        dir: 接口原文，如 "Open Long"、"Close Short"、"Long > Short"、"Buy"（现货）。
        start_position_base: 成交前的仓位，带符号。
        closed_pnl_usd: 这一笔实现的盈亏，不含手续费。
        fee_usd: 手续费，付出为正；手续费币种不是美元稳定币时为 None。
        crossed: True 为吃单，False 为挂单。
        liq_user: 这笔成交若是强平，被强平的地址；否则 None。
        liq_method: 强平方式原文，如 "market"、"backstop"。
    """

    address: str
    symbol: str
    ts_ms: int
    price: float
    size_base: float
    side: TakerSide
    dir: str
    start_position_base: float
    closed_pnl_usd: float
    fee_usd: float | None
    crossed: bool
    oid: int
    tid: int
    hash: str
    liq_user: str | None = None
    liq_method: str | None = None


@dataclass(frozen=True, slots=True)
class LeaderWindow:
    """排行榜一个窗口的表现。"""

    pnl_usd: float
    roi_pct: float
    vlm_usd: float


@dataclass(frozen=True, slots=True)
class HlLeaderRow:
    """排行榜的一行。`account_value_usd` 含现货资产，不能直接用来分层。"""

    address: str
    account_value_usd: float
    display_name: str | None
    day: LeaderWindow
    week: LeaderWindow
    month: LeaderWindow
    all_time: LeaderWindow


@dataclass(frozen=True, slots=True)
class LeaderboardResult:
    """一次排行榜条件请求的结果。

    Attributes:
        rows: 文件里的全部行（顺序不保证）；`not_modified=True` 时为空。
        validator: 下次条件请求用的校验值（ETag 或 Last-Modified），存 `kv_meta`；对方不给为 None。
        not_modified: 文件没变化。
    """

    rows: tuple[HlLeaderRow, ...]
    validator: str | None
    not_modified: bool


@dataclass(frozen=True, slots=True)
class BudgetUsage:
    """权重预算的当前占用（近 60 秒滚动窗口）。

    Attributes:
        used_60s: 近 60 秒已花的权重。
        by_category: 近 60 秒各类别的权重；没花过的类别可以缺键。
        rate_per_s: 当前生效的回补速率（半速期间是一半）。
        capacity: 桶容量。
        paused_until_ms: 429 之后全体暂停到何时；没有暂停为 None。
        half_speed_until_ms: 半速运行到何时；正常为 None。
        n_429_24h: 近 24 小时收到的 429 次数。
    """

    ts_ms: int
    used_60s: int
    by_category: Mapping[str, int]
    rate_per_s: float
    capacity: float
    paused_until_ms: int | None
    half_speed_until_ms: int | None
    n_429_24h: int
