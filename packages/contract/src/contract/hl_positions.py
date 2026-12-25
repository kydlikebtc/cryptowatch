"""hl_positions 块 payload（P3 9.1 / P6 规格 1.5，`hl_positions-1.1`，60s）：HL 逐户持仓层。

全部是**实测**：来自被追踪地址的逐户持仓与成交。单位：`*_usd_m` 百万美元、`*_btc` 标的币数量、
`*_pct` 百分数、价格美元；缺数据为 null（键必填）。现价一律是 HL 标记价。

`coverage.state` 决定哪些部分可用（本模型强制）：
- census（覆盖率 < 30% 或算不出）：`liq_map`、`quadrants`、`net_upnl_pct`、`cost_bands` 都为 null；
- warming（30%–70%）：只有 `liq_map.magnet` 为 null；
- ok / degraded（曾经 ok 而过期仓位过多）：都给，覆盖率低于 70% 时 `magnet` 仍为 null。
`tags` 与两个事件列表在任何状态下照常给。

1.1 相对 1.0 的增量都在 `TagGroup`：两侧的户数、均价、浮盈亏、浮盈占比，以及近 1 / 24 小时净仓位
变化的两个来源。全部默认 null，1.0 的 payload 仍能通过校验。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, NonNegInt, PosFloat, Symbol
from contract.chain_base import AddrId, AddrShort, EventId, PositionSide
from contract.core import DataHealth

CoverageState = Literal["census", "warming", "ok", "degraded"]
MagnetLabel = Literal["up", "down", "balanced"]
QuadrantId = Literal["long_profit", "long_underwater", "short_profit", "short_underwater"]
CostBandState = Literal[
    "at_price", "mixed", "long_profit_below", "long_trapped_above",
    "short_trapped_below", "short_profit_above",
]  # fmt: skip
HlTag = Literal["smart", "weak", "mm", "neutral"]
"""画像标签：常盈利 / 常亏损 / 做市类 / 其余（自定基线 · 实验规则）。"""
HlGroup = Literal["smart", "weak", "mm", "neutral", "whale"]
"""群体：四个标签加鲸群体。鲸是独立标记，与标签群体**有重叠**，不能相加。"""
MoveAction = Literal["open", "add", "reduce", "close", "flip"]

QUADRANT_IDS: Final[tuple[QuadrantId, ...]] = (
    "long_profit", "long_underwater", "short_profit", "short_underwater",
)  # fmt: skip
HL_GROUPS: Final[tuple[HlGroup, ...]] = ("smart", "weak", "mm", "neutral", "whale")
COST_BAND_STATES: Final[tuple[CostBandState, ...]] = (
    "at_price", "mixed", "long_profit_below", "long_trapped_above",
    "short_trapped_below", "short_profit_above",
)  # fmt: skip
MAX_SMART_EVENTS: Final = 40
MAX_HL_LIQ_EVENTS: Final = 20
MAX_COST_BANDS: Final = 40
MAX_RECENT_MOVES: Final = 5

Pct100 = Annotated[float, Field(ge=0, le=100)]
Bias = Annotated[float, Field(ge=-1, le=1)]


class HlCoverage(FrozenModel):
    """覆盖率：被追踪地址的持仓占全市场的多少。分子分母都是**多空两侧之和**。"""

    pct: NonNegFloat | None = Field(
        description="Σ|仓位| ÷ 全市场 OI × 100；取不到 OI 为 null。可能略超过 100，原样输出"
    )
    tracked_usd_m: NonNegFloat | None = Field(
        description="新鲜的被追踪仓位名义额合计；取不到标记价为 null"
    )
    oi_usd_m: NonNegFloat | None = Field(description="全市场 OI（双边之和）折美元")
    oi_basis: Literal["two_sided"] = Field(description="OI 口径：恒为多空两侧之和")
    tracked_n: NonNegInt = Field(description="计入的新鲜仓位户数")
    hot_n: NonNegInt = Field(description="热层地址数（含暂无仓位的）")
    stale_n: NonNegInt = Field(description="有仓位但超过新鲜度时限、未计入的户数")
    universe_n: NonNegInt = Field(description="已知地址总数")
    liq_px_missing_pct: Pct100 | None = Field(
        description="达到清算地图门槛而强平价为空的名义额占比；没有达到门槛的仓位时为 null"
    )
    state: CoverageState

    @model_validator(mode="after")
    def _state_needs_pct(self) -> Self:
        if self.pct is None and self.state != "census":
            raise ValueError("coverage.pct 为 null 时 state 只能是 census")
        return self


class LiqMapBin(FrozenModel):
    """清算地图的一档：强平价落在 `[px, px + bin_usd)` 的仓位。"""

    px: PosFloat = Field(description="价位桶下沿")
    long_usd_m: NonNegFloat = Field(description="多头待清算额（应在现价下方）")
    short_usd_m: NonNegFloat = Field(description="空头待清算额（应在现价上方）")
    n: Annotated[int, Field(ge=1, strict=True)] = Field(description="户数")


class LiqMagnet(FrozenModel):
    """清算磁力：现价上下 `range_pct`% 以内待清算额的偏向。"""

    bias: Bias = Field(description="(up_w − dn_w) ÷ (up_w + dn_w)")
    up_w_m: NonNegFloat = Field(description="上方空头待清算额")
    dn_w_m: NonNegFloat = Field(description="下方多头待清算额")
    up_px: PosFloat | None = Field(
        description="上方最重一档的价位（档中点，且一定高于现价）；上方没有为 null"
    )
    dn_px: PosFloat | None = Field(
        description="下方最重一档的价位（档中点，且一定低于现价）；下方没有为 null"
    )
    label: MagnetLabel
    range_pct: PosFloat


class LiqMap(FrozenModel):
    """清算地图（实测）。"""

    bin_usd: PosFloat
    min_pos_usd: PosFloat = Field(description="只计名义额不小于它的仓位")
    range_pct: PosFloat = Field(description="只输出现价 ±range_pct% 内的档")
    bins: tuple[LiqMapBin, ...] = Field(description="非空档，按 px 升序")
    magnet: LiqMagnet | None = Field(
        description="待清算额合计低于门槛或覆盖率不足 70% 时为 null，不是「平衡」"
    )

    @model_validator(mode="after")
    def _ascending(self) -> Self:
        prices = [b.px for b in self.bins]
        if prices != sorted(set(prices)):
            raise ValueError("liq_map.bins 必须按 px 严格升序")
        return self


class PnlQuadrant(FrozenModel):
    """盈亏四象限之一（按当前标记价重算浮盈亏）。"""

    id: QuadrantId
    n: NonNegInt = Field(description="户数")
    ntl_usd_m: NonNegFloat = Field(description="名义额")
    upnl_usd_m: float = Field(description="浮盈亏，亏损为负")
    share_pct: Pct100 | None = Field(description="占全部名义额的比例；没有仓位时为 null")
    top_band_lo: PosFloat | None = Field(
        description="名义额最大的成本带下沿（带宽同 cost_bands）；该象限没有仓位为 null"
    )


class CostBand(FrozenModel):
    """一条 $1,000 成本带：开仓均价落在 `[lo, hi)` 的仓位。"""

    lo: NonNegFloat
    hi: PosFloat
    long_usd_m: NonNegFloat
    short_usd_m: NonNegFloat
    n: Annotated[int, Field(ge=1, strict=True)] = Field(description="户数")
    state_code: CostBandState
    state_label: str = Field(min_length=1, description="中文标签（规则文件）")
    cohort_remain_pct: Pct100 | None = Field(
        description="「原班地址」的剩仓比例；样本不足（默认 5 户）为 null"
    )
    add_1h_usd_m: NonNegFloat | None = Field(
        description="近 1 小时在该价位内的加仓额；只有现价所在带有值，其余为 null"
    )
    sub_1h_usd_m: NonNegFloat | None = Field(description="近 1 小时的减仓额；同上")

    @model_validator(mode="after")
    def _flow_only_at_price(self) -> Self:
        if self.lo >= self.hi:
            raise ValueError("成本带须满足 lo < hi")
        flows = (self.add_1h_usd_m, self.sub_1h_usd_m)
        if self.state_code != "at_price" and flows != (None, None):
            raise ValueError("只有现价所在带才有 add_1h / sub_1h")
        return self


class GroupFlow(FrozenModel):
    """窗口内一个群体净仓位的变化，拆成两个来源；两者之和就是净仓位的变化。多为正。"""

    traded_net_btc: float = Field(description="这些地址自己加减仓造成的净变化")
    enrolled_net_btc: float = Field(
        description="因为新纳入追踪、或标签变化进出本群体造成的净变化，不是谁买卖了"
    )
    traded_n: NonNegInt = Field(description="窗口内加减过仓的户数")


class TagGroup(FrozenModel):
    """一个群体当前的持仓。1.1 新增的键为 null 表示旧快照不知道，或该项算不出。"""

    tag: HlGroup
    n: NonNegInt = Field(description="当前有仓位的户数")
    long_usd_m: NonNegFloat
    short_usd_m: NonNegFloat
    long_n: NonNegInt | None = Field(default=None, description="多头户数；与 short_n 合计等于 n")
    short_n: NonNegInt | None = Field(default=None, description="空头户数")
    long_avg_px: PosFloat | None = Field(
        default=None, description="多头按仓位数量加权的开仓均价；没有多头仓位为 null"
    )
    short_avg_px: PosFloat | None = Field(
        default=None, description="空头按仓位数量加权的开仓均价；没有空头仓位为 null"
    )
    long_upnl_usd_m: float | None = Field(default=None, description="多头浮盈亏，亏损为负")
    short_upnl_usd_m: float | None = Field(default=None, description="空头浮盈亏，亏损为负")
    long_win_pct: Pct100 | None = Field(
        default=None, description="多头里浮盈户数的占比；没有多头为 null，不是 0"
    )
    short_win_pct: Pct100 | None = Field(
        default=None, description="空头里浮盈户数的占比；没有空头为 null，不是 0"
    )
    flow_1h: GroupFlow | None = Field(
        default=None, description="近 1 小时净仓位的变化；数据不满整个窗口时为 null"
    )
    flow_24h: GroupFlow | None = Field(default=None, description="近 24 小时净仓位的变化；同上")

    @model_validator(mode="after")
    def _sides_add_up(self) -> Self:
        if self.long_n is None and self.short_n is None:
            return self
        if self.long_n is None or self.short_n is None:
            raise ValueError("long_n 与 short_n 必须同时为 null 或同时有值")
        if self.long_n + self.short_n != self.n:
            raise ValueError(f"{self.tag}: long_n 与 short_n 合计必须等于 n")
        if self.long_n == 0 and (self.long_avg_px, self.long_win_pct) != (None, None):
            raise ValueError(f"{self.tag}: 没有多头时 long_avg_px 与 long_win_pct 必须为 null")
        if self.short_n == 0 and (self.short_avg_px, self.short_win_pct) != (None, None):
            raise ValueError(f"{self.tag}: 没有空头时 short_avg_px 与 short_win_pct 必须为 null")
        return self


class RecentMove(FrozenModel):
    """某地址之前的一次动作。"""

    ts_ms: Ms
    action: MoveAction
    side: PositionSide = Field(description="动作后的持仓方向；平仓为被平掉的方向")
    delta_btc: NonNegFloat = Field(description="变动数量的绝对值")


class RecentPnl(FrozenModel):
    """某地址近 7 天的已平回合统计。"""

    pnl_usd: float = Field(description="已实现净盈亏（扣手续费）")
    rounds_n: NonNegInt
    win_rate_pct: Pct100 | None = Field(description="回合数为 0 时为 null")


class SmartEvent(FrozenModel):
    """带标签或鲸标记的地址的一次动作（实测；标签是自定基线 · 实验规则）。"""

    id: EventId
    ts_ms: Ms = Field(description="事件最后一笔成交的时刻")
    addr_id: AddrId
    addr_short: AddrShort
    tag: HlTag | None = Field(description="画像未完成为 null（此时必为鲸）")
    is_whale: bool
    action: MoveAction
    side: PositionSide = Field(description="动作后的持仓方向；平仓为被平掉的方向")
    delta_btc: NonNegFloat = Field(description="变动数量的绝对值；反手为旧仓与新仓之和")
    delta_usd_m: NonNegFloat = Field(description="delta_btc × price")
    pos_btc: NonNegFloat = Field(description="动作后的仓位绝对值；平仓为 0")
    pos_usd_m: NonNegFloat = Field(description="pos_btc × price")
    price: PosFloat = Field(description="成交均价（按数量加权）")
    leverage: PosFloat | None = Field(
        description="确认轮询完成前为 null；已无仓位为 null；轮询之前又有新动作的，"
        "这一笔之后的仓位没有单独查到，也为 null"
    )
    entry_px: PosFloat | None = Field(description="整仓均价；同上")
    liq_px: PosFloat | None = Field(description="强平价；同上，接口不给时也为 null")
    confirmed: bool = Field(
        description="是否已被触发后的持仓轮询确认；同一地址连着几个动作时，只有最近一个的仓位以实际"
        "为准，更早的仍是按成交推算的，entry_px 为 null"
    )
    recent: tuple[RecentMove, ...] = Field(
        max_length=MAX_RECENT_MOVES, description="该地址之前的至多 5 次动作，按 ts_ms 降序"
    )
    d7: RecentPnl | None = Field(description="画像未完成为 null")


class HlLiqEvent(FrozenModel):
    """被追踪地址的一次**已确认**强平。大仓位常分几步强平，分在几轮发现的各为一条，金额互不重复。"""

    id: EventId
    ts_ms: Ms = Field(
        description="发现的时刻（查到仓位变少的那次轮询），不是成交时刻；实际强平略早，"
        "通常早几秒到两分钟，查得慢的地址可能早十分钟以上"
    )
    addr_id: AddrId
    addr_short: AddrShort
    side: PositionSide = Field(description="被强平的方向")
    size_btc: PosFloat
    price: PosFloat = Field(description="强平成交均价")
    ntl_usd_m: NonNegFloat
    method: str | None = Field(description='接口给出的强平方式原文，如 "market"')
    closed_pnl_usd: float | None = Field(description="已实现盈亏")
    prev_account_value_usd: NonNegFloat | None = Field(description="强平前最近一次账户价值")
    damage_pct: NonNegFloat | None = Field(description="|已实现盈亏| ÷ 之前的账户价值 × 100")


def _descending(rows: tuple[SmartEvent, ...] | tuple[HlLiqEvent, ...], name: str) -> None:
    keys = [(-r.ts_ms, r.id) for r in rows]
    if keys != sorted(set(keys)):
        raise ValueError(f"{name} 必须按 ts_ms 降序、同刻按 id 升序且不重复")


class HlPositionsBlock(FrozenModel):
    """hl_positions 块 payload。"""

    symbol: Symbol
    price: PosFloat | None = Field(description="HL 标记价")
    as_of_ms: Ms = Field(description="本轮计算的时刻；新鲜度按它判断")
    rule_version: str = Field(min_length=1, description="hl_calc 规则文件版本")
    profile_rule_version: str = Field(min_length=1, description="画像规则文件版本（实验规则）")
    coverage: HlCoverage
    liq_map: LiqMap | None
    quadrants: tuple[PnlQuadrant, ...] | None = Field(
        description="固定 4 行：long_profit、long_underwater、short_profit、short_underwater"
    )
    net_upnl_pct: float | None = Field(description="Σ 浮盈亏 ÷ Σ 名义额 × 100")
    cost_bands: tuple[CostBand, ...] | None = Field(
        max_length=MAX_COST_BANDS, description="现价 ±15% 内的非空带，按 lo 降序"
    )
    tags: tuple[TagGroup, ...] = Field(
        description="固定 5 行，顺序 smart / weak / mm / neutral / whale；画像中的地址不进标签行"
    )
    smart_events: tuple[SmartEvent, ...] = Field(
        max_length=MAX_SMART_EVENTS, description="按 ts_ms 降序，同刻按 id 升序"
    )
    liq_events: tuple[HlLiqEvent, ...] = Field(
        max_length=MAX_HL_LIQ_EVENTS, description="只含已确认的，按 ts_ms 降序，同刻按 id 升序"
    )
    attributions: tuple[str, ...] = Field(description="数据署名文案；没有为空")
    data_health: tuple[DataHealth, ...] = Field(description="chain 服务的全部数据源")

    @model_validator(mode="after")
    def _coverage_gates(self) -> Self:
        state = self.coverage.state
        gated = (self.liq_map, self.quadrants, self.net_upnl_pct, self.cost_bands)
        if state == "census" and any(part is not None for part in gated):
            raise ValueError("覆盖率处于 census 时清算地图、四象限、成本带都必须为 null")
        if state == "warming" and self.liq_map is not None and self.liq_map.magnet is not None:
            raise ValueError("覆盖率处于 warming 时清算磁力必须为 null")
        return self

    @model_validator(mode="after")
    def _ordering(self) -> Self:
        if self.quadrants is not None and tuple(q.id for q in self.quadrants) != QUADRANT_IDS:
            raise ValueError(f"quadrants 必须依次为 {list(QUADRANT_IDS)}")
        if tuple(t.tag for t in self.tags) != HL_GROUPS:
            raise ValueError(f"tags 必须依次为 {list(HL_GROUPS)}")
        if self.cost_bands is not None:
            lows = [b.lo for b in self.cost_bands]
            if lows != sorted(set(lows), reverse=True):
                raise ValueError("cost_bands 必须按 lo 严格降序")
        _descending(self.smart_events, "smart_events")
        _descending(self.liq_events, "liq_events")
        return self
