"""综合评分的证据与影子对照（P6 规格 1.8），`score` 块 1.1 新增的模型，单独成文件只为控制文件长度。

- 证据：因子或评分版本在长历史上的检验结论，来自离线回测，随结论文件更新，不随小时计算变化；
- 影子对照：线上与影子两版在同一批正式格上的累计表现，用来判断换版的条件是否已经满足。
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegInt, Share
from contract.sentinel_stats import SAMPLE_MIN_N

EvidenceVerdict = Literal["supports", "opposite", "not_significant", "insufficient"]
"""与计分方向同向且显著 / 相反且显著 / 不显著 / 样本不足。"""

PosInt = Annotated[int, Field(gt=0, strict=True)]
Pct100 = Annotated[float, Field(ge=0, le=100)]


def _require_ascending(windows: tuple[EvidenceWindow, ...]) -> None:
    hours = [cell.window_h for cell in windows]
    if hours != sorted(set(hours)):
        raise ValueError(f"windows 必须按窗口升序且不重复: {hours}")


class EvidenceWindow(FrozenModel):
    """一个未来窗口上的检验结果。"""

    window_h: PosInt = Field(description="未来收益的窗口，小时")
    ic: Annotated[float, Field(ge=-1, le=1)] = Field(
        description="标准化值与未来收益的秩相关；方向与计分方向是否相反由 verdict 说明"
    )
    t_adj: float = Field(description="按窗口重叠调整后的 t 值")
    n_eff: NonNegInt = Field(description="有效样本数（扣除窗口重叠）")
    same_sign_folds: NonNegInt = Field(description="各折里与整体同号的折数，不大于 folds")
    folds: PosInt = Field(description="向前验证的折数")
    passed_fdr: bool = Field(description="是否过了多重检验校正")

    @model_validator(mode="after")
    def _folds(self) -> Self:
        if self.same_sign_folds > self.folds:
            raise ValueError("same_sign_folds 不能大于 folds")
        return self


class FactorEvidence(FrozenModel):
    """一个因子在长历史上的检验结论。"""

    verdict: EvidenceVerdict
    windows: tuple[EvidenceWindow, ...] = Field(
        description=(
            "窗口升序不重复；verdict=insufficient 时可为空，其余至少一个。"
            "样本太少、算不出 IC 或 t 的窗口不列"
        )
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _require_ascending(self.windows)
        if self.verdict != "insufficient" and not self.windows:
            raise ValueError("结论不是样本不足时必须给出至少一个窗口")
        return self


class ScorerEvidence(FrozenModel):
    """一个评分版本在长历史上的检验结论。"""

    from_ms: Ms
    to_ms: Ms
    run_id: str = Field(min_length=1, description="产出这份结论的回测编号")
    data_hash: str = Field(min_length=1, description="回测所用数据集的指纹")
    verdict: EvidenceVerdict
    windows: tuple[EvidenceWindow, ...] = Field(
        description="窗口升序不重复；算不出 IC 或 t 的窗口不列，可为空"
    )
    in_sample: bool = Field(description="权重就是在这段历史上定的；为 true 时页面必须写明")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _require_ascending(self.windows)
        return self


class VersionTrack(FrozenModel):
    """并行期间一个评分版本的累计表现。"""

    scorer_version: str = Field(min_length=1)
    slots: NonNegInt = Field(description="并行期内的正式格数，含没有分数的")
    null_slots: NonNegInt = Field(description="其中分数为 null 的格数")
    avg_coverage: Share | None = Field(description="平均覆盖率；没有格为 null")
    band_changes: NonNegInt = Field(description="分档变化的次数")
    filled_24h: NonNegInt = Field(description="偏多、偏空各档里已回填 24 小时收益的格数")
    aligned_ret_24h_pct: float | None = Field(
        description="顺着分档方向的 24 小时平均收益，只算偏多、偏空各档；样本不足 30 为 null"
    )

    @model_validator(mode="after")
    def _honest(self) -> Self:
        if self.null_slots > self.slots:
            raise ValueError("null_slots 不能大于 slots")
        if self.filled_24h < SAMPLE_MIN_N and self.aligned_ret_24h_pct is not None:
            raise ValueError(f"filled_24h < {SAMPLE_MIN_N} 时 aligned_ret_24h_pct 必须为 null")
        return self


class ShadowTrack(FrozenModel):
    """线上与影子两版的并行对照。"""

    since_ms: Ms = Field(description="两版开始并行的时刻")
    days: NonNegInt = Field(description="已并行的天数")
    days_need: PosInt = Field(description="换版要求的天数")
    agree_pct: Pct100 | None = Field(description="两版分档相同的格数占比；没有可比的格为 null")
    rows: tuple[VersionTrack, VersionTrack] = Field(description="依次为线上、影子")
