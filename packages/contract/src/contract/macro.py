"""macro 块 payload（P1 规格 3.6，`macro-1.0`，cadence 3600s）：宏观背景条目。

没有已核实免费数据源的条目保留在列表里，`available=false` 并给出 `reason`，前端显示「未接入」。
"""

from __future__ import annotations

from typing import Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms


class MacroItem(FrozenModel):
    """一个宏观条目。`available=false` 时必须有 reason，且 value / change_7d_pct 为 null。"""

    id: str = Field(min_length=1, description='稳定标识，如 "stablecoin_cap"、"etf_flow"')
    title: str = Field(min_length=1, description="中文标题")
    available: bool = Field(description="本期是否已接入且本轮取到了数据")
    reason: str | None = Field(description="不可用的原因（未接入 / 拉取失败）；可用时为 null")
    value: float | None = Field(description="当前值，单位见 unit")
    unit: str | None = Field(description='value 的单位，如 "usd_bn"（十亿美元）')
    change_7d_pct: float | None = Field(description="较 7 日前的变化幅度")
    as_of_ms: Ms | None = Field(description="数据源给出的数据时刻")
    source: str | None = Field(description='数据来源名，如 "DefiLlama"')

    @model_validator(mode="after")
    def _availability(self) -> Self:
        if self.available:
            if self.value is None:
                raise ValueError("available=true 时 value 不能为 null")
            return self
        if not self.reason:
            raise ValueError("available=false 时必须给出 reason")
        if self.value is not None or self.change_7d_pct is not None:
            raise ValueError("available=false 时 value 与 change_7d_pct 必须为 null")
        return self


class MacroBlock(FrozenModel):
    """macro 块 payload。"""

    items: tuple[MacroItem, ...] = Field(description="固定条目集合，顺序即展示顺序")

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [i.id for i in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError(f"items 的 id 重复: {ids}")
        return self
