"""已扫的带与实际强平额对照（规格 7.4 末与 9.3 的 `swept`）。"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc.liq_est._engine import STEP_MS
from chain.calc.liq_est.types import LiqEstInputs, SweptLot
from chain.domain import LiqMinute, LiqOrder
from chain.rules import LiqEstRules
from contract import CexVenue, LiqProfileId, PositionSide, SweptBand

__all__ = ["Coef", "swept_bands"]

_MINUTE_MS: Final = 60_000
_USD_PER_M: Final = 1e6
_USD_M_DP: Final = 4
_REL_DP: Final = 2

Coef = Callable[[LiqProfileId, CexVenue, float], float]
"""(档, 场所, 杠杆) → 乘在「权重 1」名义额上的系数；不参与合成的场所为 0。"""


@dataclass(frozen=True, slots=True)
class _Lot:
    source: SweptLot
    usd: float


def swept_bands(
    inputs: LiqEstInputs, coef: Coef, rules: LiqEstRules, *, calibrated: bool
) -> tuple[SweptBand, ...]:
    """把连续扫掉的相邻价位合成一条，按 `ts_ms` 降序，至多 `swept.max_items` 条。

    只看被扫前达到 med 以上的价位；某条全部来自没有参与合成的场所时不列。
    """
    if inputs.state is None:
        return ()
    groups: dict[tuple[LiqProfileId, PositionSide], list[_Lot]] = {}
    for lot in inputs.state.swept:
        usd = math.fsum(
            coef(lot.profile, part.venue, part.lev) * part.unit_usd for part in lot.parts
        )
        if lot.strength is not None and usd > 0:
            groups.setdefault((lot.profile, lot.side), []).append(_Lot(lot, usd))
    width = rules.bands.model_bin_usd
    chains = [chain for lots in groups.values() for chain in _chains(lots, width)]
    bands = [_band(chain, inputs, rules, calibrated=calibrated) for chain in chains]
    bands.sort(key=lambda band: (-band.ts_ms, band.profile, band.side, -band.px))
    return tuple(bands[: rules.swept.max_items])


def _chains(lots: Sequence[_Lot], width: float) -> list[list[_Lot]]:
    """同档同侧：同一个或紧接着的 5 分钟桶里、价位相邻的移除连成一条。"""
    chains: list[list[_Lot]] = []
    for lot in sorted(lots, key=lambda item: (item.source.ts_ms, item.source.px)):
        home = next((chain for chain in reversed(chains) if _adjacent(chain, lot, width)), None)
        if home is None:
            chains.append([lot])
        else:
            home.append(lot)
    return chains


def _adjacent(chain: Sequence[_Lot], lot: _Lot, width: float) -> bool:
    if lot.source.ts_ms - max(item.source.ts_ms for item in chain) > STEP_MS:
        return False
    prices = [item.source.px for item in chain]
    return min(prices) - width <= lot.source.px <= max(prices) + width


def _band(
    chain: Sequence[_Lot], inputs: LiqEstInputs, rules: LiqEstRules, *, calibrated: bool
) -> SweptBand:
    first = chain[0].source
    end_ms = max(item.source.ts_ms for item in chain)
    prices = [item.source.px for item in chain]
    heaviest = max(chain, key=lambda item: (item.usd, item.source.px))
    actual, is_lower = _actual_usd((first.ts_ms, end_ms), first.side, inputs, rules)
    return SweptBand(
        ts_ms=first.ts_ms,
        px=heaviest.source.px,
        side=first.side,
        profile=first.profile,
        rel=round(max(item.source.rel for item in chain), _REL_DP),
        model_usd_m=round(math.fsum(item.usd for item in chain) / _USD_PER_M, _USD_M_DP)
        if calibrated
        else None,
        actual_usd_m=None if actual is None else round(actual / _USD_PER_M, _USD_M_DP),
        actual_lower_bound=is_lower,
        end_ms=end_ms,
        px_lo=min(prices),
        px_hi=max(prices) + rules.bands.model_bin_usd,
    )


def _actual_usd(
    swept_ms: tuple[int, int], side: PositionSide, inputs: LiqEstInputs, rules: LiqEstRules
) -> tuple[float | None, bool]:
    """从开始扫到扫完、前后各加 `actual_window_min` 分钟的同侧实际强平额，以及它是不是下限。

    窗口必须盖住整条带：模型预计额加总的是整条，最重的一档也常常不在第一个桶里。
    有逐分钟强平桶的场所用桶，没有的才用带价强平单。窗口内一条数据都没有时金额为 None。

    Args:
        swept_ms: （首桶时刻，末桶时刻），都是 5 分钟桶的结束时刻。
    """
    if inputs.liq_minutes is None:
        return None, False
    span_ms = rules.swept.actual_window_min * _MINUTE_MS
    since_ms, until_ms = swept_ms[0] - span_ms, swept_ms[1] + span_ms
    streamed = {row.venue for row in inputs.liq_minutes}
    rows = [row for row in inputs.liq_minutes if since_ms <= row.open_ms < until_ms]
    orders = [
        order
        for order in inputs.liq_orders
        if order.venue not in streamed and since_ms <= order.ts_ms < until_ms
    ]
    if not rows and not orders:
        return None, False
    amounts = [row.long_usd if side == "long" else row.short_usd for row in rows]
    amounts += [order.size_base * order.price for order in orders if order.side == side]
    minutes = (until_ms - since_ms) // _MINUTE_MS
    return math.fsum(amounts), _is_lower_bound(rows, orders, streamed, minutes)


def _is_lower_bound(
    rows: Sequence[LiqMinute], orders: Sequence[LiqOrder], streamed: set[CexVenue], minutes: int
) -> bool:
    """含抽样流、断流分钟、非全量的强平单，或某所在窗口里缺分钟。"""
    seen: Mapping[CexVenue, int] = {
        venue: sum(1 for row in rows if row.venue == venue) for venue in streamed
    }
    return (
        bool(orders)
        or any(row.lower_bound or not row.complete for row in rows)
        or any(count < minutes for count in seen.values())
    )
