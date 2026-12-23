"""X5、X6、X8–X11：复用面板同一格的因子值与 P2 的整点序列，不另算一份。"""

from __future__ import annotations

from typing import Final

from quant.asof import AsOf
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorValue, Reason
from quant.factors.windows import grid_point
from quant.pivots._verdict import Limits, Sign, Verdict

__all__ = [
    "Z_CLIP",
    "basis_extreme",
    "divergence",
    "dvol_jump",
    "funding_extreme",
    "near_structure",
    "spot_against",
]

Z_CLIP: Final = 3.0
"""稳健 z 的裁剪值 = 因子规则 `norm.clip`；面板只存 `norm`，乘它还原成 z。"""
_PCT: Final = 100.0
_DIGITS: Final = 9
"""由 `norm` 还原读数时抹掉浮点尾差，免得恰好在阈值上的读数因舍入判错。"""

_DIV: Final = "p2.div.active_dir"
_EDGE: Final = "p2.range4h.edge_dist_atr"
_SPOT: Final = "F_zspot_4h"
_FUNDING: Final = "P_funding_8h"
_BASIS: Final = "P_basis_z30"
_DVOL: Final = "O_dvol_chg_24h"


def _cell(row: PanelRow | None, factor_id: str) -> FactorValue | None:
    return None if row is None else row.get(factor_id)


def _norm(row: PanelRow | None, factor_id: str) -> float | Reason:
    cell = _cell(row, factor_id)
    if cell is None:
        return "no_data"
    return (cell.reason or "no_data") if cell.norm is None else cell.norm


def _point(reader: AsOf, metric: str, t_ms: int) -> float | Reason:
    found = grid_point(reader, metric, t_ms)
    if isinstance(found, str):
        return found
    return "no_data" if found.value is None else found.value


def divergence(reader: AsOf, t_ms: int, sign: Sign) -> Verdict:
    """X5：存在未过期的看跌（看涨）CVD 背离；读数是背离方向 1 / −1 / 0。"""
    active = _point(reader, _DIV, t_ms)
    if isinstance(active, str):
        return Verdict.missing(active)
    return Verdict.known(active == -sign, active)


def spot_against(row: PanelRow | None, sign: Sign, limits: Limits) -> Verdict:
    """X6：现货近 4 小时净量反向，稳健 z ≤ −`abs_z_gte`（低点一侧 ≥ +）；读数是 z。"""
    norm = _norm(row, _SPOT)
    if isinstance(norm, str):
        return Verdict.missing(norm)
    z = round(norm * Z_CLIP, _DIGITS)
    return Verdict.known(-sign * z >= limits.need("abs_z_gte"), z)


def funding_extreme(row: PanelRow | None, sign: Sign, limits: Limits) -> Verdict:
    """X8：费率 365 日分位 ≥ `pctile_gte`（低点一侧 ≤ 100 − 它）；读数是分位 0–100。"""
    norm = _norm(row, _FUNDING)
    if isinstance(norm, str):
        return Verdict.missing(norm)
    pctile = round((norm + 1) / 2 * _PCT, _DIGITS)
    towards = pctile if sign == 1 else _PCT - pctile
    return Verdict.known(towards >= limits.need("pctile_gte"), pctile)


def basis_extreme(row: PanelRow | None, sign: Sign, limits: Limits) -> Verdict:
    """X9：基差 z ≥ `abs_z_gte`（低点一侧 ≤ −它）；因子的原始读数就是 z，未裁剪。"""
    cell = _cell(row, _BASIS)
    if cell is None or cell.raw is None:
        return Verdict.missing("no_data" if cell is None else (cell.reason or "no_data"))
    return Verdict.known(sign * cell.raw >= limits.need("abs_z_gte"), cell.raw)


def near_structure(reader: AsOf, t_ms: int, limits: Limits) -> Verdict:
    """X10（两侧相同）：离最近的箱体沿、确认位、目标位 ≤ `edge_dist_atr_lte` 倍 ATR。"""
    distance = _point(reader, _EDGE, t_ms)
    if isinstance(distance, str):
        return Verdict.missing(distance)
    return Verdict.known(distance <= limits.need("edge_dist_atr_lte"), distance)


def dvol_jump(row: PanelRow | None, limits: Limits) -> Verdict:
    """X11（两侧相同）：DVOL 24 小时变化的稳健 z ≥ `z_gte`；读数是 z。"""
    norm = _norm(row, _DVOL)
    if isinstance(norm, str):
        return Verdict.missing(norm)
    z = round(norm * Z_CLIP, _DIGITS)
    return Verdict.known(z >= limits.need("z_gte"), z)
