"""squeeze 块 payload：`SqueezeBlock` 及其组成部分（规格 2.2）。"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from contract.base import (
    CrossPrio,
    Exchange,
    FrozenModel,
    Ms,
    NonNegFloat,
    NonNegInt,
    PosFloat,
    Score,
    StageCode,
)
from contract.rules import SqueezeRules

Pct0To100 = Annotated[float, Field(ge=0, le=100)]


class ExchangeCounts(FrozenModel):
    """按交易所计数。"""

    binance: NonNegInt
    okx: NonNegInt


class RunInfo(FrozenModel):
    """一轮扫描的元信息。"""

    id: str = Field(min_length=1, description="本轮扫描的唯一标识（不透明字符串）")
    started_ms: Ms
    finished_ms: Ms
    duration_ms: NonNegInt
    rule_version: str
    universe: ExchangeCounts = Field(description="每所全市场 USDT 永续数量")
    deep_scanned: ExchangeCounts = Field(description="每所深扫数量")
    errors: tuple[str, ...] = Field(description="本轮非致命错误的简短描述")


class FactorScores(FrozenModel):
    """6 个因子各自的得分；缺失输入的因子为 0。"""

    f1: NonNegInt
    f2: NonNegInt
    f3: NonNegInt
    f4: NonNegInt
    f5: NonNegInt
    f6: NonNegInt


class SqueezeCandidate(FrozenModel):
    """榜单里的一行：某交易所的一个合约。所有键必填，标 `| None` 的字段缺数据时给 null。"""

    exchange: Exchange
    sym: str = Field(min_length=1, description="base 币种代号，两所口径一致")
    inst_id: str = Field(min_length=1, description="交易所原生合约标识")
    price: PosFloat = Field(description="最新价，USDT")
    chg_4h_pct: float | None = Field(description="4h 涨跌幅，百分数")
    chg_24h_pct: float = Field(description="24h 涨跌幅，百分数")
    vol_24h_m: NonNegFloat = Field(description="24h 成交额，百万美元")
    oi_m: NonNegFloat | None = Field(description="持仓量，百万美元")
    oi_vol_ratio: NonNegFloat | None = Field(description="oi_m ÷ vol_24h_m")
    doi_24h_pct: float | None = Field(description="OI 24h 变化，百分数")
    doi_48h_pct: float | None = Field(description="OI 48h 变化，百分数")
    has_spot: bool = Field(description="该所是否有同币种现货")
    fr_int_h: Annotated[int, Field(gt=0)] | None = Field(description="资金费率结算间隔，小时")
    funding_pct: float | None = Field(description="单期资金费率，百分数")
    basis_pct: float | None = Field(description="基差 (标记价 ÷ 指数价 − 1)，百分数")
    top_ls: NonNegFloat | None = Field(description="大户多空比")
    glb_ls: NonNegFloat | None = Field(description="全体账户多空比")
    ls_div: NonNegFloat | None = Field(description="top_ls ÷ glb_ls")
    taker_bs: NonNegFloat | None = Field(description="主动买卖量比")
    dd_7d_pct: float | None = Field(description="近 7 日自高点回撤，百分数（≤ 0）")
    max_3d_30d_pct: float | None = Field(description="近 30 日内最大的 3 日涨幅，百分数")
    squeeze_score: Score = Field(description="总分，封顶 rules.score_cap")
    factor_scores: FactorScores
    stage_code: StageCode
    stage_label: str
    triggers: tuple[str, ...] = Field(description="命中因子的中文说明")
    action_hint: str
    rule_version: str
    updated_ms: Ms
    is_dual: bool = Field(description="另一所是否也入围")
    cross_tag: str | None = Field(description="双所标签文案；非双所为 null")
    cross_prio: CrossPrio | None = Field(description="双所标签优先级；非双所为 null")
    peer_score: Score | None = Field(description="另一所的总分；非双所为 null")
    peer_stage: StageCode | None = Field(description="另一所的阶段；非双所为 null")
    trade_url: str = Field(min_length=1, description="交易所合约交易页外链")


class CandidateBrief(FrozenModel):
    """双所比对里单侧交易所的摘要。"""

    inst_id: str = Field(min_length=1)
    price: PosFloat
    chg_24h_pct: float
    vol_24h_m: NonNegFloat
    oi_m: NonNegFloat | None
    funding_pct: float | None
    squeeze_score: Score
    stage_code: StageCode
    stage_label: str
    trade_url: str = Field(min_length=1)


class DualRow(FrozenModel):
    """两所都入围的标的。"""

    sym: str = Field(min_length=1)
    cross_tag: str
    cross_prio: CrossPrio
    binance: CandidateBrief
    okx: CandidateBrief
    funding_diff_pct: float | None = Field(
        description="binance.funding_pct − okx.funding_pct，百分点；任一侧缺失为 null"
    )


class Outcome(FrozenModel):
    """一个窗口的归因结果（做多视角，百分数）。"""

    ret_pct: float = Field(description="窗口末收盘 ÷ 触发价 − 1")
    mfe_pct: float = Field(description="窗口内最高价 ÷ 触发价 − 1（最大有利波动）")
    mae_pct: float = Field(description="窗口内最低价 ÷ 触发价 − 1（最大不利波动）")
    filled_ms: Ms = Field(description="回填时刻")


class SignalOutcomes(FrozenModel):
    """四个窗口的归因；JSON 键是 "4h" / "24h" / "48h" / "72h"，null 表示待回填。"""

    h4: Outcome | None = Field(alias="4h")
    h24: Outcome | None = Field(alias="24h")
    h48: Outcome | None = Field(alias="48h")
    h72: Outcome | None = Field(alias="72h")


class SignalRow(FrozenModel):
    """一条信号：候选进入非 WATCH 阶段时记录。"""

    id: str = Field(min_length=1, description="信号唯一标识（不透明字符串）")
    exchange: Exchange
    sym: str = Field(min_length=1)
    stage_code: StageCode
    score: Score = Field(description="触发时的总分")
    price: PosFloat = Field(description="触发价")
    triggered_ms: Ms
    outcomes: SignalOutcomes


class StageStat(FrozenModel):
    """近 N 日某阶段信号的统计；24h 指标在 sample_24h = 0 时为 null。"""

    stage_code: StageCode
    count: NonNegInt = Field(description="该阶段信号总数")
    win_rate_24h_pct: Pct0To100 | None = Field(description="24h 收益 > 0 的占比，百分数")
    avg_ret_24h_pct: float | None
    avg_mfe_24h_pct: float | None
    avg_mae_24h_pct: float | None
    sample_24h: NonNegInt = Field(description="已回填 24h 的信号数")


class SqueezeBlock(FrozenModel):
    """squeeze 块 payload。"""

    run: RunInfo
    rules: SqueezeRules
    candidates: tuple[SqueezeCandidate, ...] = Field(
        description="仅 stage != WATCH 或 score >= rules.list_min_score 的候选"
    )
    dual: tuple[DualRow, ...]
    signals: tuple[SignalRow, ...] = Field(description="最近 N 条，按触发时间倒序")
    stage_stats: tuple[StageStat, ...]
