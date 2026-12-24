"""range 块 payload（P2 3.1–3.3 / 第 5 节、P6 规格 1.1，`range-1.1`，60s）：箱体、破位、波段。

箱体识别、波段阶段都是自定基线（`rule_version` 标明规则文件版本，前端须注明口径）；
破位确认位与目标位的三个系数（0.25 / 0.75 / 1.15 倍箱宽）是已验证的固定口径。

通用约定：
- 全部只依赖**已收盘** K 线；`*_ms` 为 UTC 毫秒，`*_h` 为小时，价格美元。
- 方向 `dir`：1 向上 / 偏多，-1 向下 / 偏空，0 无方向。
- 缺数据为 null（键必填）。

1.1 相对 1.0 的增量，都带默认值，1.0 的 payload 仍能通过校验：
- `Breakout.tp1_on_break_bar`：破位那根 K 线自己就越过了 TP1；
- `RangeInfo.prior_breakout`：新箱体已经成立、但上一次破位仍在跟踪。
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, NonNegInt, PosFloat

RangeTimeframe = Literal["4h", "1h"]
Dir = Literal[1, -1]
Dir3 = Literal[1, -1, 0]
DevState = Literal["above_vah", "inside", "below_val", "outside_high", "outside_low"]
VolTag = Literal["thin", "warm", "hot"]
PhaseCode = Literal["forming", "mature", "breakout", "expansion", "target", "failed"]
PhaseNo = Annotated[int, Field(ge=1, le=6, strict=True)]
BoosterId = Literal[
    "F_zperp_24h", "F_zperp_7d", "F_spot_perp24", "O_dvol_pct", "V_mkt24h", "E_btc_qqq"
]  # fmt: skip

PHASE_CODES: tuple[PhaseCode, ...] = (
    "forming", "mature", "breakout", "expansion", "target", "failed",
)  # fmt: skip
"""波段 6 阶段，下标 + 1 即 `phase`（1–6）。"""
BOOSTER_IDS: tuple[BoosterId, ...] = (
    "F_zperp_24h", "F_zperp_7d", "F_spot_perp24", "O_dvol_pct", "V_mkt24h", "E_btc_qqq",
)  # fmt: skip
"""助推因子的固定集合与顺序。"""


class PrevRange(FrozenModel):
    """上一个已结束（被破位）的箱体。"""

    start_ms: Ms = Field(description="箱体第一根 K 线的开盘时刻")
    end_ms: Ms = Field(description="破位那根 K 线的收盘时刻")
    high: PosFloat
    low: PosFloat
    mid: PosFloat
    width_usd: PosFloat = Field(description="high − low")
    duration_h: NonNegFloat = Field(description="(end_ms − start_ms) 折成小时")
    exit_dir: Dir = Field(description="破位方向：1 向上，-1 向下")


class DurationStats(FrozenModel):
    """历史箱体持续时间分布（同一周期、已结束的箱体）。"""

    n: NonNegInt = Field(description="参与统计的历史箱体个数")
    cur_h: NonNegFloat | None = Field(description="当前箱体已持续小时数；无箱体为 null")
    median_h: NonNegFloat | None = Field(description="n = 0 时为 null")
    mean_h: NonNegFloat | None
    min_h: NonNegFloat | None
    max_h: NonNegFloat | None
    vs_med_pct: float | None = Field(description="(cur_h ÷ median_h − 1) × 100；缺任一项为 null")
    verdict: str | None = Field(
        description="相对历史分布的一句结论（中文）；样本数不足规则下限（n < 5）或无箱体时为 null"
    )


class Breakout(FrozenModel):
    """一次破位及其后续跟踪（规格 3.2）。箱宽 w 取被破位箱体的 high − low。"""

    dir: Dir = Field(description="1 向上破位，-1 向下破位")
    brk_px: PosFloat = Field(
        description="被越过的破位确认位：向上为 high + 0.25w，向下为 low − 0.25w"
    )
    brk_ms: Ms = Field(description="破位那根 K 线的收盘时刻（确认时刻）")
    tp1: PosFloat = Field(description="边沿 ± 0.75w")
    tp2: PosFloat = Field(description="边沿 ± 1.15w")
    vol_rel: NonNegFloat | None = Field(
        description="破位那根 K 线成交量 ÷ 同周期 30 日均量；基线不足为 null"
    )
    vol_tag: VolTag | None = Field(
        description="< 1.5 thin（缩量，先按假）、1.5–2.5 warm、> 2.5 hot；vol_rel 为 null 时为 null"
    )
    age_h: NonNegFloat = Field(description="距 brk_ms 的小时数")
    in_golden_window: bool = Field(description="破位后 8–24 小时（含两端）")
    ext_w: NonNegFloat = Field(description="破位后顺向最大延伸（自被破的边沿量起）÷ 箱宽")
    tp1_hit: bool
    tp2_hit: bool
    failed: bool = Field(description="破位后有 K 线收盘回到箱内（[low, high]）")
    tp1_on_break_bar: bool | None = Field(
        default=None, description="破位那根 K 线自己就越过了 TP1；旧快照为 null"
    )

    @model_validator(mode="after")
    def _targets_ordered(self) -> Self:
        ordered = (
            self.brk_px < self.tp1 < self.tp2
            if self.dir == 1
            else self.brk_px > self.tp1 > self.tp2
        )
        if not ordered:
            raise ValueError("brk_px / tp1 / tp2 必须沿破位方向依次排开")
        if (self.vol_rel is None) != (self.vol_tag is None):
            raise ValueError("vol_rel 与 vol_tag 必须同时为 null 或同时有值")
        return self


class TrackedBreakout(FrozenModel):
    """仍在跟踪的上一次破位，连同它结束的那个箱体。"""

    range: PrevRange = Field(description="被这次破位结束的箱体")
    breakout: Breakout

    @model_validator(mode="after")
    def _same_event(self) -> Self:
        if self.range.exit_dir != self.breakout.dir:
            raise ValueError("range.exit_dir 与 breakout.dir 必须一致")
        if self.breakout.brk_ms != self.range.end_ms:
            raise ValueError("breakout.brk_ms 必须等于 range.end_ms")
        return self


class RangeInfo(FrozenModel):
    """一个周期的动态箱体（规格 3.1）。

    `in_range=true`：`start_ms … mid` 描述当前箱体，`wait_h` 为 null。
    `in_range=false`：这些字段全为 null；`prev_range` 给出上一个箱体，`wait_h` 是它结束后已等待的
    小时数（从未出现过箱体时两者都为 null）。
    """

    in_range: bool
    start_ms: Ms | None = Field(description="当前箱体第一根 K 线的开盘时刻")
    age_h: NonNegFloat | None = Field(description="当前箱体已持续小时数（生成时刻 − start_ms）")
    wait_h: NonNegFloat | None = Field(description="无箱体时：距上一个箱体结束的小时数")
    width_usd: PosFloat | None = Field(description="high − low")
    width_atr: PosFloat | None = Field(description="箱宽 ÷ 箱体成立时的 ATR14")
    high: PosFloat | None
    low: PosFloat | None
    mid: PosFloat | None
    poc: PosFloat | None = Field(description="箱内成交量分布的 POC；口径同 structure 块")
    vah: PosFloat | None
    val: PosFloat | None
    pos_range_pct: float | None = Field(
        description="现价在箱内的位置：(price − low) ÷ 箱宽 × 100，可小于 0 或大于 100"
    )
    dev_state: DevState | None = Field(
        description=(
            "现价相对箱体与价值区：高于 high 为 outside_high，低于 low 为 outside_low；"
            "箱内再分 above_vah / inside / below_val；缺现价、无箱体或缺成交量分布时为 null"
        )
    )
    prev_range: PrevRange | None
    duration_stats: DurationStats
    breakout: Breakout | None = Field(
        description="本周期最近一次破位的跟踪；不在破位后流程中（或已有新箱体）为 null"
    )
    prior_breakout: TrackedBreakout | None = Field(
        default=None,
        description=(
            "新箱体已经成立、但上一次破位仍在跟踪时给出；in_range=false 时必为 null"
            "（此时破位在 breakout 里）；没有在跟踪、规则没开或旧快照为 null"
        ),
    )

    @model_validator(mode="after")
    def _shape(self) -> Self:
        box = (self.start_ms, self.age_h, self.width_usd, self.width_atr, self.high, self.low,
               self.mid)  # fmt: skip
        if self.in_range:
            if any(v is None for v in box):
                raise ValueError("in_range=true 时箱体字段不能为 null")
            if self.wait_h is not None:
                raise ValueError("in_range=true 时 wait_h 必须为 null")
            if self.breakout is not None:
                raise ValueError("in_range=true 时 breakout 必须为 null")
            return self
        if self.prior_breakout is not None:
            raise ValueError("in_range=false 时 prior_breakout 必须为 null")
        if any(v is not None for v in (*box, self.poc, self.vah, self.val, self.pos_range_pct)):
            raise ValueError("in_range=false 时箱体字段必须全为 null")
        if (self.wait_h is None) != (self.prev_range is None):
            raise ValueError("wait_h 与 prev_range 必须同时为 null 或同时有值")
        return self


class WavePhase(FrozenModel):
    """波段当前阶段（规格 3.3）。无箱体且不在破位后流程中时 phase / phase_code 为 null。"""

    dir: Dir3 = Field(description="阶段 1–2 为 0；阶段 3–6 为破位方向")
    phase: PhaseNo | None = Field(description="1–6；等待新箱体为 null")
    phase_code: PhaseCode | None
    phase_label: str = Field(min_length=1, description="中文阶段名；null 阶段为「等待新箱体」一类")
    tip: str = Field(description="一句操作提示（中文，自定基线口径），可为空串")

    @model_validator(mode="after")
    def _phase_matches_code(self) -> Self:
        if (self.phase is None) != (self.phase_code is None):
            raise ValueError("phase 与 phase_code 必须同时为 null 或同时有值")
        if self.phase is not None and PHASE_CODES[self.phase - 1] != self.phase_code:
            raise ValueError(f"phase {self.phase} 与 phase_code {self.phase_code!r} 不对应")
        return self


class PhaseDuration(FrozenModel):
    """当前阶段已持续时间，对比历史上同一阶段的持续时间。"""

    cur_h: NonNegFloat | None = Field(description="null 阶段时为 null")
    median_h: NonNegFloat | None = Field(description="历史同阶段持续时间中位数；无样本为 null")
    n: NonNegInt = Field(description="历史同阶段样本数")


class WaveRange(FrozenModel):
    """波段所依据的 4H 箱体的五个价位（破位后沿用被破位的那个箱体）。"""

    lo: PosFloat
    mid: PosFloat
    hi: PosFloat
    brk_up_px: PosFloat = Field(description="hi + 0.25 × 箱宽")
    brk_dn_px: PosFloat = Field(description="lo − 0.25 × 箱宽")


class Booster(FrozenModel):
    """一个助推因子。`available=false` 时 value 为 null、reading 说明原因。"""

    id: BoosterId
    label: str = Field(min_length=1, description="中文名")
    value: float | None = Field(
        description="z 值 / 分位（0–100）/ 倍数 / 百分点（仅 E_btc_qqq），见各因子口径"
    )
    available: bool
    reading: str = Field(description="一句解读或不可用原因（中文）")

    @model_validator(mode="after")
    def _availability(self) -> Self:
        if self.available != (self.value is not None):
            raise ValueError("available 与 value 是否有值必须一致")
        if not self.available and not self.reading:
            raise ValueError("available=false 时 reading 必须给出原因")
        return self


class WaveSegment(FrozenModel):
    """波段历程里的一段（一个阶段从进入到离开）。"""

    phase_code: PhaseCode
    dir: Dir3
    start_ms: Ms
    end_ms: Ms
    change_pct: float = Field(description="该段首尾收盘价的涨跌幅")
    duration_h: NonNegFloat


class WaveInfo(FrozenModel):
    """波段信息（基于 4H 箱体）。"""

    wave: WavePhase
    phase_duration: PhaseDuration
    range: WaveRange | None = Field(description="null 阶段且从未有过箱体时为 null")
    breakout: Breakout | None = Field(
        description="与 range_4h.breakout 相同；不在破位后流程为 null"
    )
    boosters: tuple[Booster, ...] = Field(description="固定 6 个，顺序同 BOOSTER_IDS")
    history: tuple[WaveSegment, ...] = Field(
        description="最近 30 段已结束的阶段，按 start_ms 升序（最后一个是最近结束的）"
    )

    @model_validator(mode="after")
    def _boosters_fixed(self) -> Self:
        if tuple(b.id for b in self.boosters) != BOOSTER_IDS:
            raise ValueError(f"boosters 必须依次为 {list(BOOSTER_IDS)}")
        return self


class RangeBlock(FrozenModel):
    """range 块 payload。"""

    range_4h: RangeInfo
    range_1h: RangeInfo
    wave: WaveInfo
    rule_version: str = Field(min_length=1, description="结构规则文件版本（structure_v1.json）")

    @model_validator(mode="after")
    def _wave_breakout_is_4h(self) -> Self:
        if self.wave.breakout != self.range_4h.breakout:
            raise ValueError("wave.breakout 必须与 range_4h.breakout 相同")
        return self
