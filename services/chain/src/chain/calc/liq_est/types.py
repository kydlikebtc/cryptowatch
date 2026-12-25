"""`calc/liq_est` 的输入、状态与校准结果。

状态类用 `chain.calc.state_codec` 编解码：M9 可以增加字段，不许改名或删除已有的。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from chain.domain import DataRes, LiqMinute, LiqOrder
from contract import BandStrength, CalibrationStatus, CexVenue, LiqProfileId, PositionSide
from contract.liq_est import CalibrationGap

__all__ = [
    "Bucket5m",
    "BucketMinute",
    "CalibrationAttempt",
    "CalibrationInputs",
    "CalibrationResult",
    "CalibrationSample",
    "LiqEstInputs",
    "LiqEstState",
    "LotBook",
    "OiTrack",
    "SweptLot",
    "SweptPart",
]


@dataclass(frozen=True, slots=True)
class BucketMinute:
    """桶内的一根 1 分钟成交条：入场价取典型价，新增量按成交量分摊。"""

    typical: float
    vol_base: float


@dataclass(frozen=True, slots=True)
class Bucket5m:
    """一所一个**已走完**的 5 分钟桶（模型的唯一输入单位）。

    Attributes:
        high, low: 触价判定用的最高 / 最低价：优先标记价条，没有就用成交价。
        oi_start, oi_end: 桶两端的单边 OI；没有 5 分钟点时用 1 小时 ΔOI 按成交量分摊出来，
            `oi_res="1h"`。两端都没有为 None（该桶只做触价移除与衰减）。
        taker_buy_share: 主动买 ÷ (主动买 + 主动卖)，未截断；没有买卖量为 None。
        minutes: 桶内各 1 分钟成交条，升序；可能不足 5 根。
    """

    venue: CexVenue
    open_ms: int
    high: float
    low: float
    oi_start: float | None
    oi_end: float | None
    oi_res: DataRes | None
    taker_buy_share: float | None
    minutes: tuple[BucketMinute, ...]


@dataclass(frozen=True, slots=True)
class SweptPart:
    """一条移除记录里某所某个杠杆档的部分。

    Attributes:
        unit_usd: 按**权重 1** 计的名义额；乘以该档权重（与校准折扣）才是模型额。
    """

    venue: CexVenue
    lev: float
    unit_usd: float


@dataclass(frozen=True, slots=True)
class SweptLot:
    """触价移除的一条记录（同桶、同档、同侧、同价位合并，各所合计）。

    Attributes:
        ts_ms: 该桶的结束时刻。
        px: $50 价位桶的下沿。
        model_usd: 被移除的模型名义额（未校准时**不许**对外）。
        rel: 被移除前该价位的相对强度 0–100。
        strength: 被移除前该价位达到的强度；没到 med 为 None（块里只列有强度的）。
        parts: 按场所与杠杆的拆分，只有 `strength` 非空的记录才带（算已校准的金额用）。
    """

    ts_ms: int
    px: float
    side: PositionSide
    profile: LiqProfileId
    model_usd: float
    rel: float
    strength: BandStrength | None = None
    parts: tuple[SweptPart, ...] = ()


@dataclass(frozen=True, slots=True)
class LotBook:
    """一档 × 一所 × 一侧 × 一个杠杆的在场 lot，按 $50 强平价位桶与开仓批号归并。

    名义额一律按**权重 1** 记，权重在输出时才乘：同一份状态既能按规则文件的先验权重出图，也能按
    校准拟合出的权重出图。

    Attributes:
        scale: 全部格子的公共乘数（衰减与平仓缩减只改它）。
        total_usd: 格子名义额之和，未乘 `scale`。
        cells: `(价位桶序号, 开仓批号, 名义额加权强平价, 名义额)`，名义额未乘 `scale`；
            按 (桶, 批号) 升序。价位桶下沿 = 序号 × `bands.model_bin_usd`。
    """

    profile: LiqProfileId
    venue: CexVenue
    side: PositionSide
    lev: float
    scale: float
    total_usd: float
    cells: tuple[tuple[int, int, float, float], ...]


@dataclass(frozen=True, slots=True)
class OiTrack:
    """一档 × 一所在窗口内的有效 OI 桶数，按开仓批号计；判该所是否够格参与合成。"""

    profile: LiqProfileId
    venue: CexVenue
    counts: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class LiqEstState:
    """模型状态（`calc_states` 的键 "liq_est"）。在场 lot 的内部表示由 M9 决定并加字段。

    Attributes:
        rule_version: 与当前规则不符即丢弃，从回补的历史重建。
        cursor_ms: 下一个待处理桶的开盘时刻；0 表示还没处理过。
        swept: 近 `swept.window_h` 小时的移除记录，按 `(ts_ms, profile, side, px)` 升序。
        books: 非空的在场账本，按 (档, 场所, 侧, 杠杆) 的固定顺序。
        tracks: 各所的 OI 桶计数，同一顺序。
    """

    rule_version: str
    cursor_ms: int
    swept: tuple[SweptLot, ...]
    books: tuple[LotBook, ...] = ()
    tracks: tuple[OiTrack, ...] = ()


@dataclass(frozen=True, slots=True)
class CalibrationResult:
    """一次校准的结果（`calc_states` 的键 "liq_est.calibration"）。

    Attributes:
        status: 门槛全部达到才是 calibrated；样本天数不足时恒为 uncalibrated。
        rule_version: 做校准时的规则版本；与当前不符按 stale 处理。
        days: 参与校准的实际强平数据天数。
        lift, spearman: 样本外指标；样本不足以计算为 None。
        discounts: 各场所的总量折扣（模型额 × 折扣 = 预计实际强平额），按场所升序。
        weights: (档, ((杠杆, 权重), …))，拟合出的杠杆权重。
        half_life_h, taker_clip, noise_oi_pct: 网格搜索选中的参数；没有跑网格为 None。
        reasons: 没有达标的原因（中文）；达标为空。
        profile_discounts: (档, 各场所折扣)。两档是对同一批强平的两套独立解释，折扣各不相同；
            `discounts` 等于 major 档的那一份。
    """

    status: CalibrationStatus
    rule_version: str
    as_of_ms: int
    days: int
    lift: float | None
    spearman: float | None
    discounts: tuple[tuple[CexVenue, float], ...]
    weights: tuple[tuple[LiqProfileId, tuple[tuple[float, float], ...]], ...]
    half_life_h: float | None
    taker_clip: tuple[float, float] | None
    noise_oi_pct: float | None
    reasons: tuple[str, ...]
    profile_discounts: tuple[tuple[LiqProfileId, tuple[tuple[CexVenue, float], ...]], ...] = ()


@dataclass(frozen=True, slots=True)
class CalibrationSample:
    """拟合之前就能看出来的样本状况。

    Attributes:
        days: 拟合场所实际观测到的天数，两位小数、向下取。
        volatile_days: 其中振幅超过门槛的 UTC 日数。
        gaps, reasons: 样本不够的归类与说明；够了都为空。
    """

    days: float
    volatile_days: int
    gaps: tuple[CalibrationGap, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CalibrationAttempt:
    """最近一次尝试校准的进度（`calc_states` 的键 "liq_est.progress"）。

    与 `CalibrationResult` 分开存：没通过的尝试只更新这一份，不碰仍在用的校准结果。

    Attributes:
        rule_version: 尝试时的规则版本；与当前不符时进度不再显示，并马上重新尝试一次。
        blocked_by: 没通过的归类，按契约的固定顺序。
    """

    rule_version: str
    last_try_ms: int
    days: float
    volatile_days: int
    blocked_by: tuple[CalibrationGap, ...]


@dataclass(frozen=True, slots=True)
class LiqEstInputs:
    """组装 `liq_est` 块需要的全部输入。

    Attributes:
        price: 同 `CexBlockInputs.price`；None 时两档的 bands / bins 为空。
        state: 模型状态；None（没有任何可用数据）时两档为空、`venues_used` 为空。
        oi_base: 各参与场所最新的单边 OI；用来算 `model_share_pct`。
        mmr: `mmr_by_venue` 的结果。
        liq_minutes: 近 `swept.window_h` 小时的强平桶；只读市场库不可用为 None。
        liq_orders: 同窗口的带价强平单（OKX）；没有为空。
        calibration: 最近一次校准结果；从未跑过为 None。
        lagging: 行情断更、落后太多的场所：它们的旧仓位没有经过断更期间的触价移除，不许参与合成。
        attempt: 最近一次尝试校准的进度；从没尝试过为 None。
    """

    symbol: str
    now_ms: int
    price: float | None
    state: LiqEstState | None
    oi_base: Mapping[CexVenue, float]
    mmr: Mapping[CexVenue, float]
    liq_minutes: tuple[LiqMinute, ...] | None
    liq_orders: tuple[LiqOrder, ...]
    calibration: CalibrationResult | None
    lagging: tuple[CexVenue, ...] = ()
    attempt: CalibrationAttempt | None = None


@dataclass(frozen=True, slots=True)
class CalibrationInputs:
    """`liq-calibrate` 的输入：同一段历史上的模型输入与实际强平。

    Attributes:
        buckets: 全部场所的 5 分钟桶，按 `(open_ms, venue)` 升序。
        liq_minutes, liq_orders: 同窗口的实际强平，升序。
    """

    symbol: str
    now_ms: int
    buckets: tuple[Bucket5m, ...]
    mmr: Mapping[CexVenue, float]
    liq_minutes: tuple[LiqMinute, ...]
    liq_orders: tuple[LiqOrder, ...]
