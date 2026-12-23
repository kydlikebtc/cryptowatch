"""core 块 payload：数据源健康与公告（规格 2.3）。"""

from __future__ import annotations

from pydantic import Field

from contract.base import FrozenModel, Ms, NonNegInt


class DataHealth(FrozenModel):
    """一个数据源的健康状态。"""

    source: str = Field(min_length=1, description='数据源名，如 "binance.rest"')
    ok: bool
    last_ok_ms: Ms | None = Field(description="最近一次成功的时刻；从未成功为 null")
    latency_ms: NonNegInt | None = Field(description="最近一次成功请求的耗时，毫秒")
    error: str | None = Field(description="ok=false 时的简短原因")


class CoreBlock(FrozenModel):
    """core 块 payload。"""

    data_health: tuple[DataHealth, ...]
    notices: tuple[str, ...] = Field(description="面向用户的公告文案")
