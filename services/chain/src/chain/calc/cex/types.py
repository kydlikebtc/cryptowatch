"""`calc/cex` 的输入与状态。`CexHour`、`BatchState`、`CexBlockInputs`、`VenueReplay` 供运行时使用；
其余是内部类型。状态类用 `chain.calc.state_codec` 编解码：M8 可以增加字段，不许改名或删除已有的。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from chain.domain import DataRes, RatioPoint
from contract import (
    BatchConfidence,
    BatchSide,
    BatchStatus,
    CexVenue,
    ClearedReason,
    CostBand,
    PositionSide,
    RatioKind,
    RetainedMethod,
)

__all__ = [
    "Batch",
    "BatchState",
    "CexBlockInputs",
    "CexHour",
    "CostZone",
    "HourDelta",
    "Lot",
    "Reduction",
    "Signal",
    "VenueReplay",
]


@dataclass(frozen=True, slots=True)
class CostZone:
    """估算成本区：加权 15% 分位、加权均值、加权 85% 分位（分位在规则文件里）。"""

    lo: float
    mid: float
    hi: float


@dataclass(frozen=True, slots=True)
class CexHour:
    """一所一个**已收盘**小时的聚合（规格 6.1）。

    Attributes:
        open_ms: UTC 整点。
        vwap: 该小时成交均价（典型价按成交量加权）；成交量为 0 时取收盘价。
        cvd_base: 1 分钟净量之和；缺了分钟时优先用官方 1 小时值（只有 OKX 有），没有官方值且分钟数
            不够为 None。
        oi_start, oi_end: 整点两端的单边 OI（容差内最近的点）；缺任一端为 None。
        oi_res: OI 点的粒度；没有 OI 为 None。
        cost_long: 以主动买量为权重的成本区；没有买卖量为 None。
        cost_short: 以主动卖量为权重；同上。
        cost_any: 以成交量为权重（方向不明或缺买卖量时用）；成交量为 0 时为 None。
    """

    venue: CexVenue
    open_ms: int
    open: float
    high: float
    low: float
    close: float
    vol_base: float
    vwap: float
    cvd_base: float | None
    oi_start: float | None
    oi_end: float | None
    oi_res: DataRes | None
    cost_long: CostZone | None
    cost_short: CostZone | None
    cost_any: CostZone | None

    @property
    def d_oi(self) -> float | None:
        """该小时的单边 ΔOI；缺任一端为 None。"""
        if self.oi_start is None or self.oi_end is None:
            return None
        return self.oi_end - self.oi_start


@dataclass(frozen=True, slots=True)
class HourDelta:
    """基线窗口里的一个小时：ΔOI 与期末 OI。"""

    open_ms: int
    d_oi: float
    oi_end: float


@dataclass(frozen=True, slots=True)
class Lot:
    """一个可定向的增仓小时（不论是否显著）。"""

    open_ms: int
    side: PositionSide
    size_base: float
    remaining_base: float
    cost_mid: float


@dataclass(frozen=True, slots=True)
class Reduction:
    """一个小时里对某批次的冲减。`where` 是当时的位置：favor 有利 / against 不利 / inside 区内。"""

    open_ms: int
    amount_base: float
    where: str


@dataclass(frozen=True, slots=True)
class Batch:
    """一个估算批次（显著增仓的小时，或相邻几个合并而成）。

    Attributes:
        first_ms, last_ms: 首、末显著小时的开盘时刻；id 由 `first_ms` 决定，合并后不变。
        size_usd: Σ 小时 ΔOI × 该小时成交均价。
        cvd_base, vol_base: 各显著小时合计，用来定置信度；缺买卖量时 `cvd_base` 为 None。
        remaining_base: 剩余量；方向不明的由 OI 净变化推出，其余由 lot 冲减得到。
        retained_method: `net_oi` = 剩余量至少有一段是在缺买卖量的情况下按 OI 净变化推出的。
        oi_at_end: 方向不明的批次按 OI 净变化推剩余量时的基准：末个显著小时的期末 OI，
            加上并入之前已经流失的量。
        reductions: 每小时的冲减明细（判定 `red_3h` 与出清原因）。
        status_since_ms: 进入当前状态的那根 1H 的收盘时刻。
    """

    side: BatchSide
    first_ms: int
    last_ms: int
    hours: int
    size_base: float
    size_usd: float
    cost: CostZone
    range_lo: float
    range_hi: float
    cvd_base: float | None
    vol_base: float
    confidence: BatchConfidence
    remaining_base: float
    retained_method: RetainedMethod
    oi_at_end: float
    reductions: tuple[Reduction, ...]
    status: BatchStatus
    status_since_ms: int
    cleared_reason: ClearedReason | None = None


@dataclass(frozen=True, slots=True)
class Signal:
    """一个有方向的显著小时，只用来判「同一小时多所同向」：批次出清、清走之后它仍然成立。"""

    open_ms: int
    side: PositionSide


@dataclass(frozen=True, slots=True)
class BatchState:
    """一所的批次状态机（`calc_states` 的键 `"cex.batches:<venue>"`）。

    Attributes:
        rule_version: 与当前规则不符即丢弃，从回补的历史重放重建。
        cursor_ms: 下一个待处理小时的开盘时刻；0 表示还没处理过。
        last_close, atr, atr_seed: Wilder ATR 的递推状态；`atr` 在攒够周期前为 None。
        deltas: 基线窗口内的有效小时，升序。
        lots: 跟踪窗口内的在场 lot，按 open_ms 升序。
        batches: 未过展示期的批次（含终态），按 first_ms 升序。
        signals: 近期有方向的显著小时，升序；留存期 = 归档时限 + 出清展示期。
    """

    venue: CexVenue
    rule_version: str
    cursor_ms: int
    last_close: float | None
    atr: float | None
    atr_seed: tuple[float, ...]
    deltas: tuple[HourDelta, ...]
    lots: tuple[Lot, ...]
    batches: tuple[Batch, ...]
    signals: tuple[Signal, ...] = ()


@dataclass(frozen=True, slots=True)
class CexBlockInputs:
    """组装 `cex_positions` 块需要的全部输入。

    Attributes:
        price: 币安 U 本位永续最近一根已收盘 1 分钟条的收盘价；取不到为 None。
        venues: 配置启用的场所（`CHAIN_CEX_VENUES`）；不在里面的行数值为 null、批次 `disabled`。
        states: 各启用场所的批次状态；缺某所按积累中处理。
        ratios: (场所, 口径) → 基线窗口内的多空统计点，升序；缺键视为没有数据。
        hl_cost_bands: 本轮 `hl_positions.cost_bands`；HL 不可用为 None（共振输出 null）。
        max_lag_h: 批次停在当前整点多少小时之前算断更（在场 lot 汇总给 null）；None 不检查。
        tilt_max_periods: 多空统计的最近一点超过自身粒度的多少个周期算停更（分位、z 与共识给
            null）；None 不检查。
    """

    symbol: str
    now_ms: int
    price: float | None
    venues: tuple[CexVenue, ...]
    states: Mapping[CexVenue, BatchState]
    ratios: Mapping[tuple[CexVenue, RatioKind], tuple[RatioPoint, ...]]
    hl_cost_bands: tuple[CostBand, ...] | None
    max_lag_h: int | None = None
    tilt_max_periods: int | None = None


@dataclass(frozen=True, slots=True)
class VenueReplay:
    """`cex-replay` 对一所的回放统计（只作参考，不是达标线）。

    Attributes:
        baseline_base: 回放末尾的显著门槛；有效小时不足为 None。
        baseline_oi_pct: 它占期末 OI 的百分比。
        batches_n: 出现过的批次总数；`concurrent_median` 为滚动 72 小时窗口内批次数的中位。
        unknown_hours_pct: 增仓小时里方向不明的占比。
        retention: `(年龄小时, 留存中位数百分比)`，年龄取 6 / 24 / 72；样本为 0 时为 None。
        status_hours: 各状态累计停留的小时数，按 `BATCH_STATUSES` 的顺序。
    """

    venue: CexVenue
    start_ms: int
    end_ms: int
    hours_n: int
    valid_hours_n: int
    baseline_base: float | None
    baseline_oi_pct: float | None
    batches_n: int
    concurrent_median: float | None
    unknown_hours_pct: float | None
    retention: tuple[tuple[int, float | None], ...]
    status_hours: tuple[tuple[BatchStatus, int], ...]
