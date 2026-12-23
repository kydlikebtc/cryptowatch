"""宏观计算器（规格 3.6）：稳定币总市值 + 未接入条目。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from common.logging import get_logger
from contract import MacroBlock, MacroItem
from market.calc._lookup import HOUR_MS, nearest, pct_change
from market.calc.types import MacroInputs
from market.domain import StablecoinCap
from market.rules.model import MacroRules

__all__ = ["build_macro_block"]

_log = get_logger(__name__)

_STABLECOIN_ID: Final = "stablecoin_cap"
_UNIT_USD_BN: Final = "usd_bn"
_USD_PER_BN: Final = 1e9
_DAY_MS: Final = 24 * HOUR_MS
# 序列是日度点：参考点必须落在目标日的半天之内，否则就是相邻的另一天，不拿来冒充。
_REFERENCE_TOLERANCE_MS: Final = _DAY_MS // 2
_NO_DATA: Final = "暂无数据"


def _cap_ts(cap: StablecoinCap) -> int:
    return cap.ts_ms


def _unavailable(item_id: str, title: str, reason: str) -> MacroItem:
    return MacroItem(
        id=item_id, title=title, available=False, reason=reason, value=None, unit=None,
        change_7d_pct=None, as_of_ms=None, source=None,
    )  # fmt: skip


def _change_pct(caps: Sequence[StablecoinCap], days: int) -> float | None:
    """最新一点相对 `days` 天前那一点的变化百分比；找不到那一天的点、或其值 ≤ 0 为 None。"""
    latest = caps[-1]
    reference = nearest(caps, latest.ts_ms - days * _DAY_MS, _REFERENCE_TOLERANCE_MS, _cap_ts)
    if reference is None:
        return None
    return pct_change(latest.total_usd, reference.total_usd)


def _stablecoin_item(inputs: MacroInputs, rules: MacroRules) -> MacroItem:
    caps = inputs.stablecoin_caps
    if not caps:
        reason = inputs.stablecoin_error or _NO_DATA
        _log.debug("macro_stablecoin_unavailable", reason=reason)
        return _unavailable(_STABLECOIN_ID, rules.stablecoin_title, reason)
    latest = caps[-1]
    return MacroItem(
        id=_STABLECOIN_ID,
        title=rules.stablecoin_title,
        available=True,
        reason=None,
        value=latest.total_usd / _USD_PER_BN,
        unit=_UNIT_USD_BN,
        change_7d_pct=_change_pct(caps, rules.change_days),
        as_of_ms=latest.ts_ms,
        source=rules.stablecoin_source,
    )


def build_macro_block(inputs: MacroInputs, rules: MacroRules) -> MacroBlock:
    """第一项是 `stablecoin_cap`，其后按 `rules.unavailable` 的顺序列出未接入条目。

    - 有数据：`value` = 最新一点的 `total_usd ÷ 1e9`，`unit = "usd_bn"`，`as_of_ms` = 该点时刻，
      `source = rules.stablecoin_source`；`change_7d_pct` 相对 `change_days` 天前最近的一点，
      序列不够长为 null。
    - 没数据：`available=false`，`reason` 取 `inputs.stablecoin_error`（为 None 时写「暂无数据」）。
    """
    rest = tuple(_unavailable(item.id, item.title, item.reason) for item in rules.unavailable)
    return MacroBlock(items=(_stablecoin_item(inputs, rules), *rest))
