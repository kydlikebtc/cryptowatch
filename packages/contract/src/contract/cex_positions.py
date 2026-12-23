"""cex_positions 块 payload（P3 规格 9.2，`cex_positions-1.0`，cadence 300s）：CEX 估算层。

全部是由公开聚合数据推算的**估算**，不是逐户实测：
- 大户倾向（`tilt`）是比例型指标，各所「大户」的定义不同（写在 `notes` 里），不许叫聪明钱；
- 估算批次（`batches`）的规模是下限（文案写「不少于」），方向指**主动方**的方向。

行数固定，不随 `CHAIN_CEX_VENUES` 变化：被剔除的场所保留原有的行、数值全为 null，
`batches` 里该所 `state="disabled"`，并在 `unavailable` 里给出 `venue_disabled:<venue>`。
单位：`*_btc` 币数量、`*_usd_m` 百万美元、`*_pct` 百分数、价格美元。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, NonNegInt, PosFloat, Symbol
from contract.chain_base import CEX_VENUES, CexVenue, UnavailableItem

RatioKind = Literal["top_position", "top_account", "all_account"]
"""多空统计口径：大户持仓量 / 大户账户数 / 全体账户数。"""
TiltLabel = Literal["aligned_long", "aligned_short", "split", "neutral"]
BatchSide = Literal["long", "short", "unknown"]
BatchesState = Literal["ok", "warming", "disabled"]
BatchConfidence = Literal["high", "mid", "low"]
RetainedMethod = Literal["lots", "net_oi"]
ClearedReason = Literal["stop", "profit", "flat"]
BatchStatus = Literal[
    "cleared", "expired", "unlabeled", "stopping_out", "underwater_holding", "underwater_reducing",
    "taking_profit", "in_profit_holding", "in_profit_reduced", "back_to_cost", "fresh", "contested",
]  # fmt: skip
"""批次状态（规格 6.3），顺序即判定优先级；`cleared` 与 `expired` 是终态。"""

BATCH_STATUSES: Final[tuple[BatchStatus, ...]] = (
    "cleared", "expired", "unlabeled", "stopping_out", "underwater_holding", "underwater_reducing",
    "taking_profit", "in_profit_holding", "in_profit_reduced", "back_to_cost", "fresh", "contested",
)  # fmt: skip
TILT_ROWS: Final[tuple[tuple[CexVenue, RatioKind], ...]] = (
    ("binance", "top_position"), ("binance", "top_account"), ("binance", "all_account"),
    ("okx", "top_position"), ("okx", "top_account"), ("okx", "all_account"),
    ("bybit", "all_account"),
)  # fmt: skip
"""倾向表的固定 7 行。"""
TILT_DERIVED_VENUES: Final[tuple[CexVenue, ...]] = ("binance", "okx")
MAX_BATCH_ITEMS: Final = 6

Pct100 = Annotated[float, Field(ge=0, le=100)]


class TiltRow(FrozenModel):
    """一所一口径的多头占比。"""

    venue: CexVenue
    kind: RatioKind
    long_share_pct: Pct100 | None = Field(description="多头占比（多 ÷ (多 + 空)）")
    d1h: float | None = Field(description="较 1 小时前的变化，百分点")
    d24h: float | None = Field(description="较 24 小时前的变化，百分点")
    pctl: Pct100 | None = Field(description="在自身历史里的分位；样本不足或已停更为 null")
    z: float | None = Field(
        description="相对自身历史的 z 值；样本不足、标准差为 0 或已停更时为 null"
    )
    as_of_ms: Ms | None = Field(description="数据点时刻；停更时明显早于块的 as_of_ms")


class TiltDerived(FrozenModel):
    """由三个口径推出的指标（只有币安与 OKX 有大户口径）。"""

    venue: CexVenue
    size_ratio: PosFloat | None = Field(
        description="户均仓位比：大户里平均一个多头户的仓位是一个空头户的几倍"
    )
    divergence_pp: float | None = Field(description="大户账户占比 − 全体账户占比，百分点")
    net_long_index: Annotated[float, Field(ge=-1, le=1)] | None = Field(
        description="净多指数 2p − 1；只是指数，不能换算成币数量"
    )


class TiltConsensus(FrozenModel):
    """跨所共识：比较两所 top_position 口径各自的 z 值，不比较原始比值。"""

    label: TiltLabel | None = Field(description="缺任一所的 z 值时为 null")
    z_binance: float | None
    z_okx: float | None
    z_min: PosFloat = Field(description="判定门槛：|z| 不小于它才算偏向（自定基线）")

    @model_validator(mode="after")
    def _label_needs_both(self) -> Self:
        if self.label is not None and (self.z_binance is None or self.z_okx is None):
            raise ValueError("缺任一所的 z 值时 consensus.label 必须为 null")
        return self


class CexTilt(FrozenModel):
    """大户倾向（比例口径）。"""

    rows: tuple[TiltRow, ...] = Field(description="固定 7 行，顺序见 TILT_ROWS")
    derived: tuple[TiltDerived, ...] = Field(description="固定 2 行：binance、okx")
    consensus: TiltConsensus
    notes: tuple[str, ...] = Field(description="各所「大户」的定义与口径说明")

    @model_validator(mode="after")
    def _fixed_rows(self) -> Self:
        if tuple((r.venue, r.kind) for r in self.rows) != TILT_ROWS:
            raise ValueError(f"tilt.rows 必须依次为 {list(TILT_ROWS)}")
        if tuple(d.venue for d in self.derived) != TILT_DERIVED_VENUES:
            raise ValueError(f"tilt.derived 必须依次为 {list(TILT_DERIVED_VENUES)}")
        return self


class BatchItem(FrozenModel):
    """一个估算批次：显著增仓的小时（或相邻几个小时合并）。"""

    id: str = Field(
        pattern=r"^(binance|bybit|okx):(long|short|unknown):\d+$",
        description='"{venue}:{side}:{首小时开盘时刻}"',
    )
    side: BatchSide = Field(description="主动方的方向；价格与主动量反向或缺买卖量为 unknown")
    first_ms: Ms = Field(description="首小时的开盘时刻")
    hours: Annotated[int, Field(ge=1, strict=True)] = Field(description="合并进来的显著小时数")
    size_btc: PosFloat = Field(description="OI 净增量，单边；是下限（不少于）")
    size_usd_m: NonNegFloat = Field(description="Σ 小时 ΔOI × 该小时成交均价")
    cost_lo: PosFloat = Field(description="估算成本区下沿（加权 15% 分位）")
    cost_mid: PosFloat = Field(
        description="估算成本中值（加权均值；分布极端偏斜时可能略超出 cost_lo–cost_hi）"
    )
    cost_hi: PosFloat = Field(description="估算成本区上沿（加权 85% 分位）")
    range_lo: PosFloat = Field(description="整小时最低价（对照用）")
    range_hi: PosFloat = Field(description="整小时最高价（对照用）")
    confidence: BatchConfidence = Field(description="方向置信度：|主动净量| ÷ 成交量分档")
    retained_pct: Pct100 | None = Field(description="留存比例；算不出为 null")
    retained_method: RetainedMethod = Field(
        description="lots 按在场 lot 分摊；net_oi 缺买卖量时退化为 OI 净变化"
    )
    pnl_pct: float | None = Field(description="现价相对成本中值的盈亏；方向不明为 null")
    status: BatchStatus
    status_label: str = Field(min_length=1, description="中文标签（规则文件）")
    status_since_ms: Ms = Field(description="进入当前状态的那根 1H 的收盘时刻")
    cleared_reason: ClearedReason | None = Field(description="只有 cleared 有值")
    cross_venue: bool = Field(description="同一小时另有场所出现同向批次")
    hl_resonance: bool | None = Field(
        description="成本区与同方向的 HL 头部成本带重叠 ≥ 50%；HL 数据不可用为 null"
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.cost_lo > self.cost_hi or self.range_lo > self.range_hi:
            raise ValueError("须满足 cost_lo ≤ cost_hi 且 range_lo ≤ range_hi")
        if (self.cleared_reason is not None) != (self.status == "cleared"):
            raise ValueError("cleared_reason 只在 status=cleared 时有值，且必须有值")
        if self.side == "unknown" and (
            self.pnl_pct is not None or self.cleared_reason not in (None, "flat")
        ):
            raise ValueError("方向不明的批次不给盈亏；出清时原因只能是 flat")
        if self.id.split(":")[1:] != [self.side, str(self.first_ms)]:
            raise ValueError("id 须等于 {venue}:{side}:{first_ms}")
        return self


class VenueLots(FrozenModel):
    """该所全部在场 lot 的汇总（估算）；含不显著、不对外展示的增仓小时。"""

    long_btc: NonNegFloat
    short_btc: NonNegFloat
    long_in_profit_pct: Pct100 | None = Field(
        description="成本中值低于现价的多头 lot 占比（按数量）；没有多头 lot 为 null"
    )
    short_in_profit_pct: Pct100 | None = Field(description="空头同理（成本中值高于现价）")
    window_h: PosFloat = Field(description="lot 的跟踪窗口，小时")


class VenueBatches(FrozenModel):
    """一所的估算批次。"""

    venue: CexVenue
    state: BatchesState = Field(description="warming 积累中（有效小时不足）；disabled 已被配置剔除")
    baseline_btc: PosFloat | None = Field(description="显著小时的 ΔOI 门槛；积累中为 null")
    valid_hours: NonNegInt = Field(description="基线窗口内的有效小时数")
    items: tuple[BatchItem, ...] = Field(
        max_length=MAX_BATCH_ITEMS,
        description="规模最大的至多 6 个，按 size_btc 降序；已归档（expired）的不列",
    )
    lots: VenueLots | None = Field(
        description="在场 OI 汇总；没有样本，或该所数据断更（unavailable 有 venue_stale）时为 null"
    )

    @model_validator(mode="after")
    def _empty_unless_ok(self) -> Self:
        if self.state != "ok" and (self.items or self.lots is not None):
            raise ValueError("state 不是 ok 时 items 必须为空、lots 必须为 null")
        if any(not item.id.startswith(f"{self.venue}:") for item in self.items):
            raise ValueError("items 的 id 必须以本所名开头")
        sizes = [item.size_btc for item in self.items]
        if sizes != sorted(sizes, reverse=True):
            raise ValueError("items 必须按 size_btc 降序")
        return self


class CexPositionsBlock(FrozenModel):
    """cex_positions 块 payload。"""

    symbol: Symbol
    price: PosFloat | None = Field(description="币安 U 本位永续最近一根已收盘 1 分钟条的收盘价")
    as_of_ms: Ms = Field(description="本轮计算的时刻")
    rule_version: str = Field(min_length=1)
    tilt: CexTilt
    batches: tuple[VenueBatches, ...] = Field(description="固定顺序 binance、bybit、okx")
    unavailable: tuple[UnavailableItem, ...] = Field(
        description="cex_account_level（逐户口径未接入）、被剔除的场所（venue_disabled:）"
        "与启用着但数据断更的场所（venue_stale:，它的 lots 为 null）"
    )

    @model_validator(mode="after")
    def _fixed_venues(self) -> Self:
        if tuple(b.venue for b in self.batches) != CEX_VENUES:
            raise ValueError(f"batches 必须依次为 {list(CEX_VENUES)}")
        return self
