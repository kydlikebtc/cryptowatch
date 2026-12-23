"""实时价（P1 规格第 4 节）：market 服务每秒最多一次推给中继 `POST /ingest/price`。"""

from __future__ import annotations

from pydantic import Field

from contract.base import FrozenModel, Ms, PosFloat, Symbol


class PriceTick(FrozenModel):
    """一条实时价。不走信封：请求体就是本模型的规范 JSON，签名用的 block 名固定为 `price`。"""

    symbol: Symbol
    price: PosFloat = Field(description="最新成交价，美元（币安 U 本位永续）")
    ts_ms: Ms = Field(description="该价格的行情时刻（交易所事件时间；REST 兜底时为取数时刻）")
