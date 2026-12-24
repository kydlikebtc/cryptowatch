"""sentinel_stats 块 payload（P4 规格 9.2 / P6 规格 1.9，`sentinel_stats-1.1`，cadence 900s）。

哨兵的事后表现。`chain_sentinel_stats` 块（P5 规格 1.5，由 chain 服务发布）复用同一个
`SentinelStatsBlock`，版本也一起升。

每行是一个聚合键：规则 × 规则版本 × 方向 × 严重度 × 来源 × 周期。线上（live）与长回放（replay）
分开成行、永不合并。样本不足 30 时只给样本数，**不给任何统计值**：20 次事件的「胜率 65%」与
抛硬币分不开，这条由本模型强制，不留给前端自觉。

1.1 相对 1.0 的增量是 `BaselineRow.source`，默认 `live`（1.0 的基准都是线上那段的）。回放样本与它
自己那段历史的基准比，不与线上基准比：两段行情的涨跌不同，混着比等于把行情当成规则的功劳。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, NonNegFloat, NonNegInt
from contract.range import Dir3
from contract.sentinels import Severity

SampleTag = Literal["insufficient", "low_confidence", "ok"]
"""样本分级：filled < 30 样本不足 / 30–99 低置信 / ≥ 100 正常。"""
StatsSource = Literal["live", "replay"]
"""live 线上真实触发；replay 长回放重放的历史样本（规则看着这段历史调出来的，属于样本内）。"""
StatsPeriod = Literal["30d", "all"]

SAMPLE_MIN_N: Final = 30
SAMPLE_OK_N: Final = 100
MAX_STATS_ROWS: Final = 400

Pct100 = Annotated[float, Field(ge=0, le=100)]
WindowH = Annotated[int, Field(gt=0, strict=True, description="窗口长度，小时")]


def sample_tag_of(filled: int) -> SampleTag:
    """按已回填的样本数给出分级（前后端共用的唯一口径）。"""
    if filled < SAMPLE_MIN_N:
        return "insufficient"
    return "low_confidence" if filled < SAMPLE_OK_N else "ok"


class WindowStats(FrozenModel):
    """一行统计在一个窗口上的数字。收益都是顺着事件方向的口径，百分数。

    `filled < 30` 时除 `window_h` / `filled` / `sample_tag` 外全部为 null；
    无方向事件（`dir = 0`）没有胜率、区间、顺向收益与相对基准的差。
    """

    window_h: WindowH
    filled: NonNegInt = Field(description="已回填的事件数（到期且数据齐全）")
    n_eff: NonNegInt | None = Field(description="互不重叠的事件数；胜率区间按它算")
    sample_tag: SampleTag
    win_rate_pct: Pct100 | None = Field(description="顺向收益 > 0 的占比")
    ci_low_pct: Pct100 | None = Field(description="胜率的 Wilson 95% 下界")
    ci_high_pct: Pct100 | None = Field(description="胜率的 Wilson 95% 上界")
    avg_ret_pct: float | None = Field(description="平均顺向收益")
    med_ret_pct: float | None = Field(description="顺向收益中位数")
    avg_mfe_pct: float | None = Field(description="平均最大有利幅度")
    avg_mae_pct: float | None = Field(description="平均最大不利幅度，通常 ≤ 0")
    avg_abs_ret_pct: NonNegFloat | None = Field(description="平均 |收益|")
    edge_pct: float | None = Field(description="平均顺向收益 − 方向 × 同期无条件基准的平均收益")
    cluster_share_pct: Pct100 | None = Field(description="与前一次触发间隔小于窗口的占比")

    @model_validator(mode="after")
    def _honest(self) -> Self:
        if self.sample_tag != sample_tag_of(self.filled):
            raise ValueError(f"sample_tag 与 filled={self.filled} 不符")
        stats = (self.n_eff, self.win_rate_pct, self.ci_low_pct, self.ci_high_pct,
                 self.avg_ret_pct, self.med_ret_pct, self.avg_mfe_pct, self.avg_mae_pct,
                 self.avg_abs_ret_pct, self.edge_pct, self.cluster_share_pct)  # fmt: skip
        if self.sample_tag == "insufficient" and any(v is not None for v in stats):
            raise ValueError(f"filled < {SAMPLE_MIN_N} 时除样本数外的统计字段必须全为 null")
        interval = (self.win_rate_pct, self.ci_low_pct, self.ci_high_pct)
        if len({v is None for v in interval}) != 1:
            raise ValueError("胜率必须与区间一起给出，或都为 null")
        return self


class StatsRow(FrozenModel):
    """一个聚合键的统计。"""

    rule_id: str = Field(min_length=1)
    rule_version: str = Field(min_length=1, description="哨兵规则文件版本；不同版本不混算")
    dir: Dir3 = Field(description="1 偏多、-1 偏空、0 无方向")
    severity: Severity
    source: StatsSource
    period: StatsPeriod = Field(description="近 30 日 / 全部")
    n: Annotated[int, Field(ge=1, strict=True)] = Field(
        description="事件总数，含还没到期、没回填上的"
    )
    by_window: tuple[WindowStats, ...] = Field(description="顺序同 windows_h")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if any(w.filled > self.n for w in self.by_window):
            raise ValueError("filled 不能大于 n")
        directional = ("win_rate_pct", "avg_ret_pct", "med_ret_pct", "edge_pct")
        if self.dir == 0 and any(
            getattr(w, key) is not None for w in self.by_window for key in directional
        ):
            raise ValueError("无方向事件不算胜率与顺向收益")
        return self


class BaselineRow(FrozenModel):
    """无条件基准：同期全部正式格（每 4 小时一格）的同窗口表现。"""

    period: StatsPeriod
    window_h: WindowH
    n: NonNegInt
    up_share_pct: Pct100 | None = Field(description="上涨占比；n = 0 为 null")
    avg_ret_pct: float | None
    avg_abs_ret_pct: NonNegFloat | None
    source: StatsSource = Field(
        default="live", description="基准取自哪一段历史；同来源的统计行才与它比"
    )

    @model_validator(mode="after")
    def _null_when_empty(self) -> Self:
        values = (self.up_share_pct, self.avg_ret_pct, self.avg_abs_ret_pct)
        if any((v is None) != (self.n == 0) for v in values):
            raise ValueError("n = 0 时三个数字必须为 null，否则必须有值")
        return self


class SentinelStatsBlock(FrozenModel):
    """sentinel_stats 块 payload。"""

    rule_version: str = Field(min_length=1, description="事后表现规则文件版本，如 outcomes-v1")
    windows_h: tuple[WindowH, ...] = Field(min_length=1, description="统计窗口，升序")
    baseline: tuple[BaselineRow, ...] = Field(description="来源 × 周期 × 窗口")
    rows: tuple[StatsRow, ...] = Field(
        max_length=MAX_STATS_ROWS, description="只含各规则的当前版本；按 n 降序"
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if list(self.windows_h) != sorted(set(self.windows_h)):
            raise ValueError("windows_h 必须升序且不重复")
        if any(tuple(w.window_h for w in row.by_window) != self.windows_h for row in self.rows):
            raise ValueError("每行的 by_window 必须依次覆盖 windows_h")
        keys = [
            (r.rule_id, r.rule_version, r.dir, r.severity, r.source, r.period) for r in self.rows
        ]
        if len(set(keys)) != len(keys):
            raise ValueError("rows 的聚合键重复")
        cells = [(b.source, b.period, b.window_h) for b in self.baseline]
        if len(set(cells)) != len(cells) or {h for *_, h in cells} - set(self.windows_h):
            raise ValueError("baseline 的（来源, 周期, 窗口）不许重复、窗口必须在 windows_h 里")
        return self
