"""options 块 payload（P1 规格 3.4，`options-1.0`，cadence 300s）：Deribit 期权链衍生指标。

波动率字段（`dvol`、`atm_iv`、`skew_25d_7d`）一律是年化波动率的百分数或百分点（55.2 表示 55.2%）。
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from contract.base import ExpiryDate, FrozenModel, NonNegFloat, PosFloat, Share, Symbol

OptionLevelKind = Literal[
    "call_wall",
    "put_wall",
    "gamma_flip",
    "max_pain",
    "exp_move_up",
    "exp_move_dn",
    "pos_gamma_peak",
    "neg_gamma_peak",
]


class ExpiryRow(FrozenModel):
    """一个交割日的汇总。"""

    expiry: ExpiryDate
    rem_h: NonNegFloat = Field(description="距交割（当日 08:00 UTC）的剩余小时")
    oi_btc: NonNegFloat = Field(description="该交割日看涨 + 看跌未平仓量，币数量")
    oi_share: Share = Field(description="oi_btc ÷ 全链 OI")
    max_pain: PosFloat | None = Field(description="使期权买方总内在价值最小的行权价")
    call_wall: PosFloat | None = Field(description="看涨 OI 最大的行权价")
    put_wall: PosFloat | None = Field(description="看跌 OI 最大的行权价")
    expected_move_up: PosFloat | None = Field(
        description="预期波动上沿价位 = S + S × atm_iv/100 × sqrt(T)，T 为剩余年数"
    )
    expected_move_dn: PosFloat | None = Field(
        description="预期波动下沿价位 = S − S × atm_iv/100 × sqrt(T)"
    )
    atm_iv: PosFloat | None = Field(description="平值隐含波动率，年化百分数")


class GexPoint(FrozenModel):
    """某个行权价上的做市商净 Gamma 敞口（全部交割日合计）。"""

    strike: PosFloat
    gex_m: float = Field(description="每 1% 标的波动的 Gamma 敞口，百万美元；正为做市商净多 Gamma")


class OptionLevel(FrozenModel):
    """由期权链得到的关键价位，供梯度图使用。"""

    kind: OptionLevelKind
    price: PosFloat
    label: str = Field(min_length=1, description="中文短标签，如「看涨墙 12-25」")
    expiry: ExpiryDate | None = Field(
        description="全链口径的价位（gamma_flip、正负 Gamma 峰）为 null"
    )


class OptionsBlock(FrozenModel):
    """options 块 payload。"""

    underlying: Symbol
    dvol: float | None = Field(description="Deribit DVOL 指数")
    skew_25d_7d: float | None = Field(
        description="IV(25Δ put) − IV(25Δ call)，取最接近 7 日的两个交割日按剩余时间线性插值"
    )
    pc_ratio_oi: NonNegFloat | None = Field(description="全链 Put OI ÷ Call OI")
    gex_total_m: float | None = Field(description="gex_profile 各行权价之和，百万美元")
    gamma_flip: PosFloat | None = Field(
        description="在标的价格网格上重算全链净 GEX 的符号翻转点（线性插值）；网格内无翻转为 null"
    )
    dealer_assumption: str = Field(
        min_length=1, description="做市商持仓方向假设的中文说明（自定基线）"
    )
    rule_version: str = Field(min_length=1)
    expiries: tuple[ExpiryRow, ...] = Field(description="按 expiry 升序，每个交割日一行")
    gex_profile: tuple[GexPoint, ...] = Field(description="按 strike 严格升序")
    levels: tuple[OptionLevel, ...] = Field(description="按 price 降序")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        dates = [e.expiry for e in self.expiries]
        if dates != sorted(set(dates)):
            raise ValueError("expiries 必须按 expiry 升序且不重复")
        strikes = [g.strike for g in self.gex_profile]
        if strikes != sorted(set(strikes)):
            raise ValueError("gex_profile 必须按 strike 严格升序")
        return self
