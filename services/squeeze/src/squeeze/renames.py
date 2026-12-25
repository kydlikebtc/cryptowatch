"""改过名的合约：币安换代号时合约换了新名字，现货与 OKX 仍用原来的代号，按名字对就成了两个币。

两边不对上的后果有两个：有现货的合约被当成没有现货、多给分；两所的同一个币配不成对。

表里只收逐个核对过的（2026-12-25：该合约的指数成分里有币安同币现货，价格一致），不按「长得像」猜。
新增一条时，网页的 `web/src/features/squeeze/renamedSyms.ts` 要一起改：关注名单与搜索靠它认旧代号。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

RENAMED_SYMS: Final[Mapping[str, str]] = MappingProxyType(
    {"RAYSOL": "RAY", "LUNA2": "LUNA", "DODOX": "DODO"}
)
"""合约里的代号 → 现货与另一所用的代号。"""


def current_sym(sym: str) -> str:
    """换成两所一致的代号；表里没有的原样返回。

    库里旧信号、旧打分输入存的是换之前的代号，读出来时也要过一遍，否则同一个币会被当成两个。
    """
    return RENAMED_SYMS.get(sym, sym)
