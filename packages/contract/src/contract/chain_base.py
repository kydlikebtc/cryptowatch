"""链上持仓层（P3）各块共用的基础类型，以及地址脱敏的**唯一实现**。

块里不许出现完整钱包地址：只放 `addr_id`（稳定标识）与 `addr_short`（展示用截断形式）。
"""

from __future__ import annotations

import hashlib
import re
from typing import Annotated, Final, Literal

from pydantic import Field

from contract.base import FrozenModel

CexVenue = Literal["binance", "bybit", "okx"]
"""CEX 估算层的场所，均指 U 本位永续。"""
CEX_VENUES: Final[tuple[CexVenue, ...]] = ("binance", "bybit", "okx")
"""三所的固定顺序（各块里按场所排列的数组都用它，倾向表除外，见 `TILT_ROWS`）。"""

PositionSide = Literal["long", "short"]
"""持仓方向：多 / 空。"""

ADDR_ID_LEN: Final = 12
FULL_ADDRESS_PATTERN: Final = re.compile(r"0x[0-9a-fA-F]{40}")
"""完整钱包地址的样子；对外的块、梯度条目、哨兵文案里都不许匹配到它。"""
_ADDRESS: Final = re.compile(r"0x[0-9a-f]{40}")

AddrId = Annotated[
    str,
    Field(pattern=r"^[0-9a-f]{12}$", description="地址的稳定标识：小写地址 sha256 的前 12 位"),
]
AddrShort = Annotated[
    str,
    Field(
        pattern=r"^0x[0-9a-f]{4}…[0-9a-f]{4}$",
        description='截断地址：前 6 位 + "…" + 后 4 位，如 "0x12ab…9f3c"',
    ),
]
EventId = Annotated[
    str, Field(pattern=r"^[0-9a-f]{12}:\d+$", description="事件标识，见 `hl_event_id`")
]


def _checked(address: str) -> str:
    if not _ADDRESS.fullmatch(address):
        raise ValueError("地址必须是小写的 0x + 40 位十六进制")
    return address


def addr_id(address: str) -> str:
    """地址的稳定标识：`sha256(小写地址)` 的前 12 个十六进制字符。

    Raises:
        ValueError: 不是小写的完整地址（消息里不带地址原文）。
    """
    return hashlib.sha256(_checked(address).encode("ascii")).hexdigest()[:ADDR_ID_LEN]


def addr_short(address: str) -> str:
    """展示用的截断地址：前 6 位 + "…" + 后 4 位。

    Raises:
        ValueError: 不是小写的完整地址（消息里不带地址原文）。
    """
    checked = _checked(address)
    return f"{checked[:6]}…{checked[-4:]}"


def hl_event_id(address: str, key: int) -> str:
    """动向事件与强平事件的 id：`"{addr_id}:{key}"`。

    Args:
        address: 小写完整地址。
        key: 动向事件取**首笔成交的 `tid`**，强平事件取该事件的 `ts_ms`；同一事件在确认前后、
            重启前后都不变（哨兵的去重键用它）。

    Raises:
        ValueError: 地址不合法，或 key 为负。
    """
    if key < 0:
        raise ValueError(f"key 不能为负数: {key}")
    return f"{addr_id(address)}:{key}"


class UnavailableItem(FrozenModel):
    """一个「未接入 / 不可用」的条目：前端显示原因，不许留空洞。"""

    id: str = Field(min_length=1, description='稳定标识，如 "defi_liq"、"venue_disabled:okx"')
    title: str = Field(min_length=1, description="中文标题")
    reason: str = Field(min_length=1, description="不可用的原因")
