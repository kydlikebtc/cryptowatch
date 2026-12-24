"""pivots 块 payload（P2 规格 3.4 / P4 规格 9.3 / P6 规格 1.2，`pivots-1.2`，cadence 900s）：拐点。

ZigZag：小 / 中 / 大三级分别跑在 4H / 1D / 1W；价格从极值回撤 ≥ N × ATR14 即确认。
只用已收盘 K 线；确认时刻 = 触发那根 K 线的收盘时刻，确认后不再改写（无未来函数）。

1.1 相对 1.0 的增量只在 `suspected`（四个并行模型与组合库）：新键全部带默认值，1.0 的 payload
仍能通过本模型校验；`available=false` 时内容与 1.0 相同。信封层仍按版本号精确匹配，中继与计算节点
要同批升级（与 ladder-1.1 当时相同）。
1.2 相对 1.1 的增量是 `PivotPoint.context`（确认那一刻的盘面），默认 null。
"""

from __future__ import annotations

from itertools import pairwise
from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, NonNegInt, PosFloat
from contract.sentinel_stats import Pct100, SampleTag, sample_tag_of

PivotLevelName = Literal["small", "mid", "large"]
PivotTimeframe = Literal["4h", "1d", "1w"]
PivotKind = Literal["high", "low"]

PIVOT_LEVELS: tuple[PivotLevelName, ...] = ("small", "mid", "large")
"""三级的固定顺序。"""
SUSPECT_MODEL_IDS: tuple[str, ...] = ("M1", "M2", "M3", "M4")
"""四个疑似拐点模型的固定顺序：量价衰竭 / CVD 背离 / 杠杆出清 / 拥挤极值。"""
MAX_ACTIVE_COMBOS: Final = 5

ModelScore100 = Annotated[int, Field(ge=0, le=100, strict=True)]


class PivotContext(FrozenModel):
    """拐点确认那一刻的盘面，窗口是「极值那根开盘 → 确认那根收盘」。

    写下后不再改；缺哪项哪项为 null。
    """

    vol_x: NonNegFloat | None = Field(description="确认那根的成交量 ÷ 它之前 30 根同周期均量")
    perp_net_btc: float | None = Field(
        description="窗口内币安永续的主动净买入；有买卖量的分钟占比低于规则下限时为 null"
    )
    spot_net_btc: float | None = Field(description="窗口内币安现货的主动净买入；同上")
    oi_chg_pct: float | None = Field(
        description="窗口两端持仓量的变化，百分数；两端只用同一组场所，凑不齐为 null"
    )
    liq_long_usd_m: NonNegFloat | None = Field(description="窗口内多头强平额，百万美元")
    liq_short_usd_m: NonNegFloat | None = Field(description="窗口内空头强平额，百万美元")
    funding_pctile: Pct100 | None = Field(description="确认时刻资金费率在近 30 日里的分位")

    @model_validator(mode="after")
    def _has_something(self) -> Self:
        if all(value is None for value in self.__dict__.values()):
            raise ValueError("七项不能全为 null：全缺时整个 context 应为 null")
        if (self.liq_long_usd_m is None) != (self.liq_short_usd_m is None):
            raise ValueError("两个强平额必须同时为 null 或同时有值")
        return self


class PivotPoint(FrozenModel):
    """一个已确认拐点。"""

    kind: PivotKind
    price: PosFloat = Field(description="极值价（high 取 K 线最高，low 取最低）")
    extreme_ms: Ms = Field(description="极值所在 K 线的开盘时刻")
    confirmed_ms: Ms = Field(description="触发确认的那根 K 线的收盘时刻")
    swing_pct: float | None = Field(
        description="相对上一个已确认拐点的涨跌幅（high 为正、low 为负）；第一个拐点为 null"
    )
    swing_atr: NonNegFloat | None = Field(
        description="相对上一个已确认拐点的价差 ÷ 确认时的 ATR14；第一个拐点为 null"
    )
    context: PivotContext | None = Field(
        default=None, description="确认那一刻的盘面；没有特征的旧拐点、旧快照为 null"
    )

    @model_validator(mode="after")
    def _confirmed_after_extreme(self) -> Self:
        if self.confirmed_ms <= self.extreme_ms:
            raise ValueError("confirmed_ms 必须晚于 extreme_ms")
        return self


class PendingPivot(FrozenModel):
    """当前未确认的极值（候选拐点）。"""

    kind: PivotKind
    price: PosFloat
    ms: Ms = Field(description="极值所在 K 线的开盘时刻")
    retrace_atr: NonNegFloat = Field(description="最近收盘价自该极值的回撤 ÷ ATR14")
    need_atr: PosFloat = Field(description="确认所需的回撤倍数 N（即本级的 n）")


class PivotLevel(FrozenModel):
    """一级拐点。"""

    level: PivotLevelName
    timeframe: PivotTimeframe
    unit_usd: PosFloat | None = Field(
        description="波动单位 = 该周期当前 ATR14，美元；K 线不足为 null"
    )
    n: PosFloat = Field(description="确认倍数 N（规则配置：小 2.0 / 中 2.0 / 大 1.5）")
    confirmed: tuple[PivotPoint, ...] = Field(
        description="最近 5 个已确认拐点，按 confirmed_ms 升序（最后一个是最新的），高低交替"
    )
    pending: PendingPivot | None = Field(description="K 线不足以起算时为 null")

    @model_validator(mode="after")
    def _alternating(self) -> Self:
        kinds = [p.kind for p in self.confirmed]
        if any(a == b for a, b in pairwise(kinds)):
            raise ValueError("confirmed 必须高低交替")
        times = [p.confirmed_ms for p in self.confirmed]
        if times != sorted(times):
            raise ValueError("confirmed 必须按 confirmed_ms 升序")
        return self


class SuspectFeature(FrozenModel):
    """模型里的一个条件在当前这根 4H K 线上的取值。"""

    id: str = Field(min_length=1, description='条件编号，如 "X2"')
    label: str = Field(min_length=1)
    hit: bool | None = Field(description="是否成立；null = 数据不可用（不是未命中）")
    value: float | None = Field(description="用来比较的读数；不可用为 null")


class SuspectModel(FrozenModel):
    """一个疑似拐点模型的当前得分与历史精度。"""

    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    kind: PivotKind | None = Field(
        description="当前评估的是见顶还是见底；这根 K 线没创新高 / 新低（门槛不成立）为 null"
    )
    score: ModelScore100 = Field(description="命中条件的分值之和，封顶 100")
    threshold: ModelScore100
    fired: bool = Field(description="score ≥ threshold")
    features: tuple[SuspectFeature, ...]
    precision_pct: Pct100 | None = Field(description="历史统计：过去 n 次触发里命中的占比")
    n: NonNegInt = Field(description="触发且已决的次数")
    ci_low_pct: Pct100 | None = Field(description="Wilson 95% 下界")
    ci_high_pct: Pct100 | None = Field(description="Wilson 95% 上界")
    lift: NonNegFloat | None = Field(description="精度 ÷ 样本行基准率（base_rate_rows_pct）")
    sample_tag: SampleTag
    in_sample: bool = Field(description="true = 样本外不足 30 次，这里给的是样本内数字")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.fired != (self.kind is not None and self.score >= self.threshold):
            raise ValueError("fired 必须等于（门槛成立且 score ≥ threshold）")
        if self.sample_tag != sample_tag_of(self.n):
            raise ValueError(f"sample_tag 与 n={self.n} 不符")
        interval = (self.precision_pct, self.ci_low_pct, self.ci_high_pct)
        if len({v is None for v in interval}) != 1:
            raise ValueError("精度必须与区间一起给出，或都为 null")
        if self.sample_tag == "insufficient" and self.precision_pct is not None:
            raise ValueError("样本不足时不给精度")
        return self


class ComboHit(FrozenModel):
    """当前这根 K 线命中的一个已激活组合。"""

    combo_id: str = Field(min_length=1, description='如 "X2+X5+X8"')
    label: str = Field(min_length=1)
    kind: PivotKind


class SuspectCombos(FrozenModel):
    """组合库摘要（每周一重估）。"""

    active: NonNegInt = Field(description="已激活的组合数（两个方向合计）")
    total: NonNegInt = Field(description="参与重估的组合数（两个方向合计）")
    rows_total: NonNegInt = Field(description="样本行数（创新高 / 新低的 4H K 线）")
    rows_done: NonNegInt = Field(description="其中已决的行数")
    reestimated_ms: Ms | None = Field(description="最近一次重估时刻；从未重估为 null")
    next_ms: Ms | None = Field(description="下一次重估时刻")
    active_hits: tuple[ComboHit, ...] = Field(max_length=MAX_ACTIVE_COMBOS)

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        if self.active > self.total or self.rows_done > self.rows_total:
            raise ValueError("active ≤ total 且 rows_done ≤ rows_total")
        return self


class Suspected(FrozenModel):
    """疑似拐点（提前预警）。总览写「x / 4 个模型触发」，不合成一个总概率。

    `available=false` 时只有 `reason` 有意义，其余键取默认值（与 1.0 相同）。
    """

    available: bool
    reason: str | None
    as_of_ms: Ms | None = Field(default=None, description="所依据的 4H K 线的收盘时刻")
    rule_version: str | None = Field(default=None, description="疑似拐点规则文件版本")
    base_rate_all_pct: Pct100 | None = Field(default=None, description="全部 4H K 线里的命中率")
    base_rate_rows_pct: Pct100 | None = Field(
        default=None, description="样本行（已创新高 / 新低）里的命中率；提升倍数对照它"
    )
    fired_high: NonNegInt = Field(default=0, description="当前触发「疑似见顶」的模型数")
    fired_low: NonNegInt = Field(default=0, description="当前触发「疑似见底」的模型数")
    models: tuple[SuspectModel, ...] = Field(
        default=(), description="可用时固定 4 个，顺序同 SUSPECT_MODEL_IDS；不可用时为空"
    )
    combos: SuspectCombos | None = Field(default=None, description="不可用时为 null")

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if not self.available:
            if self.models or self.combos is not None or self.fired_high or self.fired_low:
                raise ValueError("available=false 时不许带模型与组合库")
            return self
        if tuple(model.id for model in self.models) != SUSPECT_MODEL_IDS:
            raise ValueError(f"available=true 时 models 必须依次为 {list(SUSPECT_MODEL_IDS)}")
        if self.combos is None or self.as_of_ms is None or self.rule_version is None:
            raise ValueError("available=true 时必须给出 combos、as_of_ms 与 rule_version")
        fired = [model.kind for model in self.models if model.fired]
        if (fired.count("high"), fired.count("low")) != (self.fired_high, self.fired_low):
            raise ValueError("fired_high / fired_low 与 models 不符")
        return self


class PivotsBlock(FrozenModel):
    """pivots 块 payload。"""

    levels: tuple[PivotLevel, ...] = Field(description="固定三级，顺序 small / mid / large")
    suspected: Suspected
    rule_version: str = Field(min_length=1)

    @model_validator(mode="after")
    def _three_levels(self) -> Self:
        if tuple(level.level for level in self.levels) != PIVOT_LEVELS:
            raise ValueError(f"levels 必须依次为 {list(PIVOT_LEVELS)}")
        return self
