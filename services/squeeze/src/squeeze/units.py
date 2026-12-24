"""两所价格换算到同一个单位再比（纯函数）。

两所给低价币的合约加倍数前缀的习惯不同：币安 `1000PEPEUSDT` 报的是 1000 个币的价，OKX
`PEPE-USDT-SWAP` 报的是 1 个币的价。`sym` 已经去掉了前缀（见 `squeeze.collectors`），所以倍数就是
合约标识里 `sym` 前面多出来的那一段。OKX 的合约面值（`ctVal`）只影响张数，不影响报价，不用换算。

认不出来的写法按 1 倍算：真有倍数的话，价差会大到配不上对，不会误配。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

_QUOTE: Final = "USDT"
_MULTIPLIER: Final = re.compile(r"(\d+)([KM]?)")
_SUFFIX: Final[Mapping[str, int]] = MappingProxyType({"": 1, "K": 1_000, "M": 1_000_000})


def contract_multiplier(inst_id: str, sym: str) -> int:
    """合约报价对应多少个币：`1000PEPEUSDT` → 1000，`1MBABYDOGEUSDT` → 1000000，其余为 1。"""
    base = inst_id.upper().split("-", 1)[0].removesuffix(_QUOTE)
    found = _MULTIPLIER.fullmatch(base.removesuffix(sym.upper()))
    if found is None or not base.endswith(sym.upper()):
        return 1
    return max(1, int(found[1]) * _SUFFIX[found[2]])


def price_diff_pct(sym: str, *, binance: tuple[str, float], okx: tuple[str, float]) -> float:
    """换算到 1 个币之后 (OKX 价 ÷ 币安价 − 1) × 100，不舍入；两侧都是（合约标识, 最新价）。"""
    unit_binance = binance[1] / contract_multiplier(binance[0], sym)
    unit_okx = okx[1] / contract_multiplier(okx[0], sym)
    return (unit_okx / unit_binance - 1) * 100
