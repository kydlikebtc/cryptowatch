"""structure 块 payload（P1 规格 3.3，`structure-1.0`，cadence 60s）：成交量分布三线与裸 POC。

周期按 UTC 切分：日 = UTC 自然日；周 = 周一 00:00 UTC 起；月 = 每月 1 日 00:00 UTC 起。
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, PosFloat

VpPeriod = Literal["month", "week", "day"]
VaRel = Literal["above", "inside", "below"]


class VpLevels(FrozenModel):
    """一个周期的成交量分布三线。"""

    val: PosFloat = Field(description="价值区下沿（Value Area Low），该档的下沿价，美元")
    poc: PosFloat = Field(description="成交量最大的价格档的下沿价（Point of Control），美元")
    vah: PosFloat = Field(description="价值区上沿（Value Area High），该档的上沿价，美元")
    bin_usd: PosFloat = Field(description="档宽，美元：日 10、周 25、月 50")
    volume_btc: NonNegFloat = Field(description="该周期参与计算的合成成交量，币数量")
    va_rel: VaRel | None = Field(
        description="现价相对价值区：> vah 为 above，< val 为 below，其余 inside；现价缺失为 null"
    )

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.val <= self.poc <= self.vah:
            raise ValueError(f"必须满足 val ≤ poc ≤ vah: {self.val}, {self.poc}, {self.vah}")
        return self


class VpPair(FrozenModel):
    """当前周期与上一个完整周期。数据没覆盖满该周期（回补不足）时为 null，不许用残缺窗口冒充。"""

    cur: VpLevels | None = Field(description="当前（未走完的）周期，从周期起点到现在")
    prev: VpLevels | None = Field(description="上一个完整周期")


class VpSet(FrozenModel):
    """月 / 周 / 日三组。"""

    month: VpPair
    week: VpPair
    day: VpPair


class NakedPoc(FrozenModel):
    """裸 POC：某个历史周期的 POC，此后价格从未触及（任何 1m 条的 [low, high] 都没覆盖它）。"""

    period: VpPeriod
    period_start_ms: Ms = Field(description="该历史周期的起点")
    price: PosFloat
    age_periods: Annotated[int, Field(ge=1, strict=True)] = Field(
        description="距今多少个周期：上一个完整周期为 1"
    )


class StructureBlock(FrozenModel):
    """structure 块 payload。"""

    vp: VpSet
    naked_pocs: tuple[NakedPoc, ...] = Field(
        description="回看日 30 / 周 12 / 月 6 个周期；按 period（月、周、日）再按 age_periods 升序"
    )
    venues_used: tuple[str, ...] = Field(
        description='本轮实际参与合成成交量的永续场所，如 ["binance", "bybit", "okx"]；缺的不在内'
    )
