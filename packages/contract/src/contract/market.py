"""market 块 payload（P1 规格 3.1，`market-1.0`，cadence 60s）：KPI 条。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from contract.base import ExpiryDate, FrozenModel, PosFloat, Share, Symbol
from contract.core import DataHealth

Ma55Bias = Literal["long_only", "short_only"]
"""MA55 趋势滤网：现价在日线 MA55 之上只做多，之下只做空。"""


class OptionsKpi(FrozenModel):
    """期权 KPI，取自最近一次期权计算（options 块每 300s 才更新一次）。还没算出过时全部为 null。"""

    dvol: float | None = Field(description="Deribit DVOL 指数，年化波动率百分数（52.3 表示 52.3%）")
    skew_25d_7d: float | None = Field(
        description="7 日 25Δ 偏度 = IV(25Δ put) − IV(25Δ call)，波动率百分点；正值表示看跌更贵"
    )
    pc_ratio_oi: float | None = Field(description="全链 Put OI ÷ Call OI（按合约张数）")
    gex_m: float | None = Field(
        description="全链做市商净 Gamma 敞口（每 1% 波动），百万美元；可为负"
    )
    gamma_flip: float | None = Field(description="净 GEX 符号翻转价，美元；网格内无翻转为 null")


class MaxpainPull(FrozenModel):
    """痛点磁吸 = `dist_atr × decay_w × oi_share`；取剩余 ≤ 168h 的交割日里 OI 最大的一个。"""

    pull: float = Field(description="磁吸值；正值表示痛点在现价上方（向上吸），负值向下")
    mp_px: PosFloat = Field(description="该交割日的 Max Pain 行权价，美元")
    rem_h: Annotated[float, Field(ge=0, le=168)] = Field(description="距交割的剩余小时")
    expiry: ExpiryDate
    oi_share: Share = Field(description="该交割日 OI 占全链 OI 的比例")
    dist_atr: float = Field(description="(mp_px − price) ÷ atr_4h，带符号")
    decay_w: Share = Field(description="时间衰减权重（自定基线）：1 − rem_h/168，截断到 [0,1]")


class MarketBlock(FrozenModel):
    """market 块 payload。"""

    symbol: Symbol
    price: float | None = Field(description="现价，美元（币安 U 本位永续最新价）")
    change_24h_pct: float | None = Field(description="滚动 24h 涨跌幅")
    atr_1h: float | None = Field(description="1h K 线的 Wilder ATR(14)，美元")
    atr_4h: float | None = Field(description="4h K 线的 Wilder ATR(14)，美元")
    ma55_daily: float | None = Field(description="日线收盘价 MA55（只用已收盘日线），美元")
    ma55_dist_pct: float | None = Field(description="(price ÷ ma55_daily − 1) × 100")
    ma55_bias: Ma55Bias | None = Field(
        description="price ≥ ma55_daily 为 long_only，否则 short_only"
    )
    cb_premium_usd: float | None = Field(
        description="Coinbase 溢价 = Coinbase 现货价 − 币安现货价，美元；负值为折价"
    )
    cb_premium_pct: float | None = Field(description="cb_premium_usd ÷ 币安现货价 × 100")
    options_kpi: OptionsKpi
    maxpain_pull: MaxpainPull | None = Field(
        description="没有剩余 ≤ 168h 的交割日，或 price / atr_4h / 期权数据缺失时为 null"
    )
    data_health: tuple[DataHealth, ...] = Field(
        description='market 服务自己的数据源健康，source 如 "binance.rest"、"binance.ws"'
    )
