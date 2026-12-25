"""score 块 payload（P4 规格 9.1 / 12.3、P6 规格 1.8，`score-1.1`，cadence 3600s）：综合评分。

- 分数是 −100…+100 的整数，越大越偏多；有数据的因子权重占比低于规则门槛时分数与分档都为 null，
  前端显示「数据不足」，**不许显示 0**。
- 正式值只在 UTC 0 / 4 / 8 / 12 / 16 / 20 点产生；其余整点只有 `preview`，不进任何统计。
- 局限说明（`disclosure`）随块下发，前端必须原样展示 `notes` 的每一句。

1.1 相对 1.0 的增量，都带默认值，1.0 的 payload 仍能通过校验：
- `FactorRow.evidence`、`ScoreView.evidence`：长历史检验的结论，模型见 `contract.score_evidence`；
- `FactorRow.prior_sign`：因子集登记的预设方向，与计分方向 `sign` 分开；
- `ScoreView.factor_set_version`：这一版评分绑定的因子集，可以与因子表用的不同；
- `ScoreBlock.shadow_track`：线上与影子两版的并行对照；
- `ScoreBlock.replayed`：事后补算的历史分数，与当时真实发布的 `history` 分开放。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegInt, Share, Symbol
from contract.score_evidence import FactorEvidence, ScorerEvidence, ShadowTrack

ScoreStatus = Literal["experimental", "calibrated"]
"""experimental 实验评分（先验等权或未晋升）；calibrated 回测定权且核对过留出集。"""
ScoreBand = Literal["strong_bear", "bear", "neutral", "bull", "strong_bull"]
"""强空 / 偏空 / 中性 / 偏多 / 强多。"""
FactorFamily = Literal["F", "P", "O", "V", "S", "E"]
"""资金流 / 持仓与杠杆 / 期权 / 波动与量能 / 结构 / 外部。"""
FactorLayer = Literal["core", "satellite", "watch"]
"""核心层 / 卫星层 / 只观察不计分（权重 0）。"""
FactorHistory = Literal["A", "B", "C"]
"""A 可回补 ≥ 2 年；B 30–240 天或长历史是代理口径；C 只能从记录之日起积累。"""
FactorParity = Literal["same", "proxy"]
"""历史口径与线上是否相同；proxy 的计分因子要在页面标出。"""
FactorReason = Literal[
    "no_data", "low_coverage", "stale_input", "short_baseline", "zero_dispersion", "disabled",
    "not_connected",
]  # fmt: skip
"""取不到值的原因：无数据 / 覆盖不足 / 输入过期 / 积累中 / 离散度为 0 / 未启用 / 数据源未接入。"""

MAX_SCORE_HISTORY: Final = 180
MAX_SCORE_REPLAYED: Final = 180
MAX_TOP_FACTORS: Final = 5

SignedScore = Annotated[int, Field(ge=-100, le=100, strict=True)]
Weight100 = Annotated[int, Field(ge=0, le=100, strict=True)]


def _same_null(score: int | None, band: str | None) -> None:
    if (score is None) != (band is None):
        raise ValueError("score 与 band 必须同时为 null 或同时有值")


class TopFactor(FrozenModel):
    """贡献最大的一个因子。"""

    factor_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    points: float = Field(description="得分，范围 ±该因子的权重；正为偏多")


class ScoreConflict(FrozenModel):
    """拥挤冲突提示：方向与资金费率的极端分位同向。只提示，不改分数。"""

    active: bool
    reason: str | None = Field(description="中文一句话；active=false 时为 null")

    @model_validator(mode="after")
    def _reason(self) -> Self:
        if self.active != (self.reason is not None):
            raise ValueError("active 与 reason 是否有值必须一致")
        return self


class TrainedSpan(FrozenModel):
    """回测定权的训练区间。"""

    from_ms: Ms
    to_ms: Ms
    run_id: str = Field(min_length=1)


class ScoreView(FrozenModel):
    """一个评分版本在正式格上的结果。线上与影子版本同一结构，互不影响。"""

    scorer_version: str = Field(min_length=1)
    config_hash: str = Field(
        pattern=r"^[0-9a-f]{12}$", description="规则文件规范 JSON 的 sha256 前 12 位"
    )
    status: ScoreStatus
    score: SignedScore | None
    band: ScoreBand | None
    band_label: str = Field(min_length=1, description="分档中文名；分数为 null 时为「数据不足」")
    coverage: Share = Field(description="有数据的因子权重 ÷ 100")
    core_coverage: Share = Field(description="核心层里有数据的权重 ÷ 核心层权重；只展示")
    n_used: NonNegInt = Field(description="参与计分的因子数")
    n_total: NonNegInt = Field(description="权重大于 0 的因子数")
    top: tuple[TopFactor, ...] = Field(
        max_length=MAX_TOP_FACTORS, description="按 |points| 降序，最多 5 条"
    )
    conflict: ScoreConflict
    trained: TrainedSpan | None = Field(description="先验等权版为 null")
    evidence: ScorerEvidence | None = Field(
        default=None, description="这一版在长历史上的检验；没有做过、或旧快照为 null"
    )
    factor_set_version: Annotated[str, Field(min_length=1)] | None = Field(
        default=None,
        description=(
            "这一版评分绑定的因子集；与块级 factor_set_version（因子表用的那一套）可以不同；"
            "旧快照为 null"
        ),
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _same_null(self.score, self.band)
        if self.n_used > self.n_total:
            raise ValueError("n_used 不能大于 n_total")
        sizes = [abs(item.points) for item in self.top]
        if sizes != sorted(sizes, reverse=True):
            raise ValueError("top 必须按 |points| 降序")
        if self.status == "calibrated" and self.trained is None:
            raise ValueError("status=calibrated 必须给出训练区间")
        return self


class ScorePreview(FrozenModel):
    """线上版本的小时预览：最近一个非正式整点的读数，不落库、不进统计。"""

    as_of_ms: Ms
    score: SignedScore | None
    band: ScoreBand | None
    coverage: Share

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _same_null(self.score, self.band)
        return self


class ScorePoint(FrozenModel):
    """历史曲线上的一点（正式格）。分数为 null 的格不下发，曲线留缺口。"""

    ts_ms: Ms
    score: SignedScore
    band: ScoreBand


class ScoreRange(FrozenModel):
    """线上版本近 30 日正式分数的分布。"""

    min: SignedScore
    max: SignedScore
    p10: float = Field(description="第 10 百分位（线性插值）")
    p90: float = Field(description="第 90 百分位（线性插值）")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.min <= self.p10 <= self.p90 <= self.max:
            raise ValueError("必须满足 min ≤ p10 ≤ p90 ≤ max")
        return self


class FactorRow(FrozenModel):
    """因子表的一行（线上版本的权重与得分）。"""

    id: str = Field(min_length=1, description='如 "F_zspot_24h"')
    family: FactorFamily
    label: str = Field(min_length=1)
    layer: FactorLayer
    history_class: FactorHistory
    parity: FactorParity
    raw: float | None = Field(description="原始读数，单位见 raw_unit；类别因子与缺数据为 null")
    raw_unit: str = Field(
        min_length=1,
        description=(
            "z / btc / share（0–1）/ pct / pp（百分点）/ ratio / x（倍数）/ pctile（0–100）/ "
            "atr / points / sign（[-1, 1]）/ category"
        ),
    )
    norm: Annotated[float, Field(ge=-1, le=1)] | None = Field(description="标准化到 [-1, 1]")
    cat: str | None = Field(description="类别取值；数值因子为 null")
    coverage: Share | None = Field(description="取值窗口里有数据的占比")
    reason: FactorReason | None = Field(
        description="raw 或 norm（类别因子为 cat）为 null 时必填；short_baseline 显示「积累中」"
    )
    as_of_ms: Ms | None = Field(description="用到的最新一项输入的可得时刻")
    weight: Weight100 = Field(description="0 表示只观察不计分")
    sign: Literal[1, -1, 0] = Field(description="计分方向；不计分的因子为先验方向，可为 0")
    points: float | None = Field(description="得分；不计分、缺数据或许可未清时为 null，不是 0")
    baseline_n: NonNegInt = Field(description="标准化基线的样本数")
    seed_share: Share = Field(description="基线里来自长历史回灌的占比")
    evidence: FactorEvidence | None = Field(
        default=None, description="这个因子在长历史上的检验；没有做过、或旧快照为 null"
    )
    prior_sign: Literal[1, -1, 0] | None = Field(
        default=None,
        description=(
            "因子集登记的预设方向：1 越大越偏多、-1 越大越偏空、0 没有预设方向；"
            "计分方向 sign 由回测定时可以与它不同；旧快照为 null"
        ),
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        missing = self.cat is None and (self.raw is None or self.norm is None)
        if missing != (self.reason is not None):
            raise ValueError(f"{self.id}: 缺数据时必须（且只有这时才）给 reason")
        if (self.weight == 0) != (self.layer == "watch"):
            raise ValueError(f"{self.id}: 权重为 0 当且仅当 layer=watch")
        if self.points is not None and (missing or abs(self.points) > self.weight):
            raise ValueError(f"{self.id}: points 超出权重范围，或缺数据却有得分")
        return self


class DisclosureSample(FrozenModel):
    """权重所依据的样本。"""

    span_days: NonNegInt
    n_bars: NonNegInt = Field(description="正式格数")
    n_eff: NonNegInt = Field(description="有效样本数（扣除窗口重叠）")


class DisclosureIc(FrozenModel):
    """留出集上的秩相关。"""

    window_h: Annotated[int, Field(gt=0, strict=True)]
    value: Annotated[float, Field(ge=-1, le=1)]
    t_adj: float = Field(description="Newey–West 调整后的 t 值")
    n_eff: NonNegInt


class Disclosure(FrozenModel):
    """口径与局限：页面抽屉的全部内容都来自这里。"""

    sample: DisclosureSample | None = Field(description="先验等权版为 null")
    ic: DisclosureIc | None = Field(description="没有留出集结果为 null")
    hypotheses_tested: NonNegInt | None = Field(
        description="定权时检验过的假设个数；没有回测为 null"
    )
    holdout_checked: bool
    live_since_ms: Ms = Field(description="线上版本第一次落库的时刻")
    live_days: NonNegInt
    notes: tuple[Annotated[str, Field(min_length=1)], ...] = Field(
        min_length=1, description="固定披露句，逐句原样显示"
    )

    @model_validator(mode="after")
    def _ic_needs_holdout(self) -> Self:
        if self.ic is not None and not self.holdout_checked:
            raise ValueError("没有核对过留出集就不能给 ic")
        return self


class ScoreBlock(FrozenModel):
    """score 块 payload。"""

    symbol: Symbol
    as_of_ms: Ms = Field(description="live / shadow / factors 对应的正式格时刻")
    factor_set_version: str = Field(min_length=1)
    live: ScoreView
    shadow: ScoreView | None = Field(description="没有影子版本为 null")
    preview: ScorePreview | None = Field(
        description="最近整点正好是正式格、或那个整点的面板还没算好时为 null"
    )
    history: tuple[ScorePoint, ...] = Field(
        max_length=MAX_SCORE_HISTORY, description="线上版本近 30 日正式值，按 ts_ms 升序"
    )
    range_30d: ScoreRange | None = Field(description="还没有历史为 null")
    factors: tuple[FactorRow, ...] = Field(description="因子集全部因子，顺序同规则文件")
    disclosure: Disclosure
    shadow_track: ShadowTrack | None = Field(
        default=None, description="线上与影子两版的并行对照；没有影子版本、或旧快照为 null"
    )
    replayed: tuple[ScorePoint, ...] = Field(
        default=(),
        max_length=MAX_SCORE_REPLAYED,
        description=(
            "事后用同一套规则补算的历史分数，按 ts_ms 升序，与 history 没有相同的格；"
            "不是当时发布过的，页面要与 history 分开标；旧快照为空"
        ),
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [row.id for row in self.factors]
        if len(set(ids)) != len(ids):
            raise ValueError("factors 的 id 重复")
        unknown = {item.factor_id for item in self.live.top} - set(ids)
        if unknown:
            raise ValueError(f"live.top 里有不在 factors 中的因子: {sorted(unknown)}")
        times = [point.ts_ms for point in self.history]
        if times != sorted(set(times)):
            raise ValueError("history 必须按 ts_ms 严格升序")
        if self.preview is not None and self.preview.as_of_ms <= self.as_of_ms:
            raise ValueError("preview 必须晚于正式格")
        return self

    @model_validator(mode="after")
    def _shadow_track_matches(self) -> Self:
        if self.shadow_track is None:
            return self
        tracked = [row.scorer_version for row in self.shadow_track.rows]
        shadow = None if self.shadow is None else self.shadow.scorer_version
        if tracked != [self.live.scorer_version, shadow]:
            raise ValueError(f"shadow_track.rows 必须依次为线上、影子两个版本: {tracked}")
        return self

    @model_validator(mode="after")
    def _replayed_consistent(self) -> Self:
        times = [point.ts_ms for point in self.replayed]
        if times != sorted(set(times)):
            raise ValueError("replayed 必须按 ts_ms 严格升序")
        if set(times) & {point.ts_ms for point in self.history}:
            raise ValueError("replayed 与 history 不能重叠")
        return self
