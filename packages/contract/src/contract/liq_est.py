"""liq_est 块 payload（P3 规格 9.3 / P6 规格 1.6，`liq_est-1.1`，cadence 300s）：清算估算带。

**模型估算，不是真实持仓**：把 OI 正增量当作新开仓、按假设的杠杆分布推算强平价并按价位累加。
强度（`rel`）只在同一张图内可比。未校准（`calibration.status != "calibrated"`）时任何金额都是
null——本模型强制，前端、梯度条目、哨兵文案都不许自行折算美元。

方向：`side="long"` 是**多头的强平价位**（在现价下方），`side="short"` 是空头的（在上方）。
数据不足（OI 历史没覆盖窗口、只读市场库不可用）时：`venues_used` 为空、`model_share_pct` 为 null，
两档的 `bands` / `bins` 为空数组，前端显示「积累中」。

1.1 相对 1.0 的增量是 `LiqCalibration.progress`（校准的积累进度），以及 `SweptBand` 的 `end_ms`、
`px_lo`、`px_hi`（一次扫除到哪一刻、扫过哪段价位），都默认 null。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self, get_args

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, NonNegInt, PosFloat, Share, Symbol
from contract.chain_base import CEX_VENUES, CexVenue, PositionSide, UnavailableItem

LiqProfileId = Literal["short", "major"]
"""两档参数：short 短线带（窗口 3 天），major 大级别带（窗口 30 天）。"""
CalibrationStatus = Literal["uncalibrated", "calibrated", "stale"]
BandStrength = Literal["high", "med"]
CalibrationGap = Literal["days", "volatile_days", "lift", "spearman", "params", "no_data"]
"""还没通过校准的原因：天数 / 大波动日 / 命中提升 / 相关系数不够，没有合格的参数，没有数据。"""

CALIBRATION_GAPS: Final[tuple[CalibrationGap, ...]] = get_args(CalibrationGap)
LIQ_PROFILES: Final[tuple[LiqProfileId, ...]] = ("short", "major")
MAX_BANDS_PER_SIDE: Final = 5
MAX_SWEPT: Final = 60

Rel = Annotated[float, Field(ge=0, le=100, description="相对强度 0–100，只在同一张图内可比")]


class CalibrationProgress(FrozenModel):
    """校准的积累进度与还没通过的原因。"""

    days: NonNegFloat = Field(
        description="已积累的强平数据天数：按实际观测到的时间折算，不是首末两点的跨度"
    )
    days_need: Annotated[int, Field(gt=0, strict=True)] = Field(description="规则要求的天数")
    volatile_days: NonNegInt = Field(description="其中的大波动日数")
    volatile_days_need: NonNegInt = Field(description="规则要求的大波动日数")
    last_try_ms: Ms | None = Field(description="最近一次尝试校准的时刻；从未尝试为 null")
    blocked_by: tuple[CalibrationGap, ...] = Field(
        description=(
            "没通过的原因，按 CALIBRATION_GAPS 的顺序、不重复；空表示没有已知的障碍。"
            "沿用中的校准结果仍有效（status=calibrated）时恒为空，哪怕最近一次重新尝试没通过"
        )
    )

    @model_validator(mode="after")
    def _gaps_ordered(self) -> Self:
        if self.blocked_by != tuple(g for g in CALIBRATION_GAPS if g in self.blocked_by):
            raise ValueError(f"blocked_by 必须按固定顺序、不重复: {self.blocked_by}")
        return self


class LiqCalibration(FrozenModel):
    """模型的校准状态（规格 7.4）。"""

    status: CalibrationStatus = Field(
        description="calibrated 达到门槛；stale 曾达标但规则已变或结果过旧，按未校准对待"
    )
    as_of_ms: Ms | None = Field(description="最近一次校准的时刻；从未跑过为 null")
    lift: NonNegFloat | None = Field(description="样本外带级命中提升倍数")
    spearman: Annotated[float, Field(ge=-1, le=1)] | None = Field(description="样本外桶级相关系数")
    days: NonNegInt | None = Field(description="参与校准的实际强平数据天数")
    progress: CalibrationProgress | None = Field(
        default=None, description="积累进度；旧快照为 null"
    )

    @model_validator(mode="after")
    def _nothing_blocks_calibrated(self) -> Self:
        blocked = self.progress is not None and bool(self.progress.blocked_by)
        if self.status == "calibrated" and blocked:
            raise ValueError("status=calibrated 时 blocked_by 必须为空")
        return self


class LeverageWeight(FrozenModel):
    """一个假设的杠杆档及其权重。"""

    lev: Annotated[float, Field(gt=1)] = Field(description="杠杆倍数")
    w: Share = Field(description="权重，全部档合计为 1")


class VenueMmr(FrozenModel):
    """某所用的维持保证金率。"""

    venue: CexVenue
    mmr: Annotated[float, Field(gt=0, lt=1)] = Field(description="小数，0.004 表示 0.4%")


class LiqBand(FrozenModel):
    """一条估算带。"""

    px_lo: PosFloat
    px_hi: PosFloat
    side: PositionSide = Field(description="哪一侧的强平：long 在现价下方，short 在上方")
    rel: Rel
    strength: BandStrength
    amount_m: NonNegFloat | None = Field(description="估算名义额；未校准恒为 null")
    resonance: bool = Field(description="两档参数在同一个 $250 桶都进前 10%")

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        if self.px_lo >= self.px_hi:
            raise ValueError("估算带须满足 px_lo < px_hi")
        return self


class LiqEstBin(FrozenModel):
    """相对强度的一档（按 $250 汇总），`px` 是下沿。"""

    px: PosFloat
    long_rel: Rel
    short_rel: Rel


class LiqProfile(FrozenModel):
    """一档参数的估算结果。"""

    id: LiqProfileId
    window_h: PosFloat
    half_life_h: PosFloat
    leverage: tuple[LeverageWeight, ...] = Field(min_length=1, description="按 lev 升序")
    mmr: tuple[VenueMmr, ...] = Field(description="实际参与计算的场所，顺序 binance、bybit、okx")
    bands: tuple[LiqBand, ...] = Field(
        max_length=2 * MAX_BANDS_PER_SIDE, description="每侧至多 5 条，按 px_lo 降序"
    )
    bins: tuple[LiqEstBin, ...] = Field(description="现价 ±15% 内的非空档，按 px 升序")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        lows = [b.px_lo for b in self.bands]
        if lows != sorted(lows, reverse=True):
            raise ValueError("bands 必须按 px_lo 降序")
        for side in ("long", "short"):
            if sum(1 for b in self.bands if b.side == side) > MAX_BANDS_PER_SIDE:
                raise ValueError(f"bands 每侧至多 {MAX_BANDS_PER_SIDE} 条")
        prices = [b.px for b in self.bins]
        if prices != sorted(set(prices)):
            raise ValueError("bins 必须按 px 严格升序")
        return self


class SweptBand(FrozenModel):
    """一条被价格扫掉的估算带，与当时实际强平额对照。

    一条带由相邻价位、前后脚被扫的几档合成，所以**时间与价位不是同一档的**：`ts_ms` 是开始扫的那档，
    `px` 是最重的那档，价格到 `px` 可能要晚几个 5 分钟桶。整段的范围看 `end_ms`、`px_lo`、`px_hi`。
    """

    ts_ms: Ms = Field(description="扫除开始的那个 5 分钟桶的结束时刻")
    px: PosFloat = Field(description="最重一档的下沿；价格到这一档的时刻可能晚于 ts_ms")
    side: PositionSide
    profile: LiqProfileId
    rel: Rel = Field(description="被扫前的相对强度")
    model_usd_m: NonNegFloat | None = Field(description="模型预计额；未校准恒为 null")
    actual_usd_m: NonNegFloat | None = Field(
        description=(
            "从开始扫到扫完、前后各加 5 分钟的实际强平额（同侧、各所合计），"
            "与 model_usd_m 同为整条带；没有强平数据为 null"
        )
    )
    actual_lower_bound: bool = Field(
        description="实际额只是下限：含抽样流（币安），或这段时间收得不全"
    )
    end_ms: Ms | None = Field(
        default=None,
        description="扫完的那个 5 分钟桶的结束时刻，一个桶扫完时等于 ts_ms；旧快照为 null",
    )
    px_lo: PosFloat | None = Field(
        default=None, description="扫过的价位范围：最低一档的下沿；旧快照为 null"
    )
    px_hi: PosFloat | None = Field(
        default=None, description="扫过的价位范围：最高一档的上沿；旧快照为 null"
    )

    @model_validator(mode="after")
    def _whole_sweep(self) -> Self:
        if self.end_ms is not None and self.end_ms < self.ts_ms:
            raise ValueError("end_ms 不能早于 ts_ms")
        lo, hi = self.px_lo, self.px_hi
        if (lo is None) != (hi is None):
            raise ValueError("px_lo 与 px_hi 必须同时有或同时为 null")
        if lo is not None and hi is not None and not lo <= self.px < hi:
            raise ValueError("最重一档必须在 [px_lo, px_hi) 内")
        return self


class LiqEstBlock(FrozenModel):
    """liq_est 块 payload。"""

    symbol: Symbol
    price: PosFloat | None = Field(description="币安 U 本位永续最近一根已收盘 1 分钟条的收盘价")
    as_of_ms: Ms = Field(description="模型推进到的 5 分钟桶的结束时刻")
    rule_version: str = Field(min_length=1)
    venues_used: tuple[CexVenue, ...] = Field(description="参与合成的场所，顺序同 CEX_VENUES")
    model_share_pct: NonNegFloat | None = Field(
        description="major 档在场名义额 ÷ 参与场所 OI 合计 × 100（模型自检用，不应超过 100）"
    )
    calibration: LiqCalibration
    profiles: tuple[LiqProfile, ...] = Field(description="固定两档，顺序 short、major")
    swept: tuple[SweptBand, ...] = Field(
        max_length=MAX_SWEPT,
        description="近 72 小时被扫的 high / med 带，按 ts_ms 降序；同一条带连续被扫只记一条",
    )
    unavailable: tuple[UnavailableItem, ...] = Field(description="未接入的条目，如 defi_liq")
    disclaimer: str = Field(min_length=1, description="口径说明，卡片必须展示")

    @model_validator(mode="after")
    def _no_amount_unless_calibrated(self) -> Self:
        if self.calibration.status == "calibrated":
            return self
        amounts = [b.amount_m for p in self.profiles for b in p.bands]
        if any(a is not None for a in (*amounts, *(s.model_usd_m for s in self.swept))):
            raise ValueError("未校准时 amount_m 与 model_usd_m 必须为 null")
        return self

    @model_validator(mode="after")
    def _ordering(self) -> Self:
        if tuple(p.id for p in self.profiles) != LIQ_PROFILES:
            raise ValueError(f"profiles 必须依次为 {list(LIQ_PROFILES)}")
        if self.venues_used != tuple(v for v in CEX_VENUES if v in self.venues_used):
            raise ValueError("venues_used 必须按 CEX_VENUES 的顺序且不重复")
        times = [s.ts_ms for s in self.swept]
        if times != sorted(times, reverse=True):
            raise ValueError("swept 必须按 ts_ms 降序")
        return self
