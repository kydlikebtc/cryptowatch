"""清算地图与清算磁力（规格 5.5）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final, Literal

from chain.calc.hl._units import notional, usd_m
from chain.calc.levels import liq_level
from chain.calc.mathx import floor_bin
from chain.domain import HlPosition, TrackedPosition
from chain.rules import HlCalcRules
from common.logging import get_logger
from contract import LiqMagnet, LiqMap, LiqMapBin, MagnetLabel

__all__ = ["build_liq_map", "build_magnet"]

_log = get_logger(__name__)

_MILLION: Final = 1e6
_PCT: Final = 100.0
_BIAS_DIGITS: Final = 4
_USD_M_DIGITS: Final = 3


def _on_right_side(position: HlPosition, liq_price: float, price: float) -> bool:
    """多头的强平价应在现价下方、空头的应在上方；恰好等于现价也算异常。"""
    return liq_price < price if position.side == "long" else liq_price > price


def _bin(px: float, positions: Sequence[HlPosition], price: float) -> LiqMapBin:
    def side_usd(side: Literal["long", "short"]) -> float:
        return math.fsum(notional(p, price) for p in positions if p.side == side)

    return LiqMapBin(
        px=px,
        long_usd_m=usd_m(side_usd("long")),
        short_usd_m=usd_m(side_usd("short")),
        n=len(positions),
    )


def build_liq_map(
    fresh: Sequence[TrackedPosition], price: float, coverage_pct: float | None, rules: HlCalcRules
) -> LiqMap:
    """按强平价归档的待清算额，含磁力。

    只取名义额（按 `price` 重算）≥ `min_pos_usd` 且 `liq_price` 非空的仓位；多头的强平价在现价上方、
    空头的在现价下方（或等于现价）属于异常，丢弃并记一条带计数的日志。只输出强平价在现价
    ± `range_pct` 以内的非空档，按 px 升序；金额单位百万美元，保留 3 位小数。

    Args:
        fresh: 新鲜仓位。
        price: HL 标记价。
        coverage_pct: 传给 `build_magnet`。
    """
    cfg = rules.liq_map
    reach = price * cfg.range_pct / _PCT
    wrong: list[HlPosition] = []
    by_bin: dict[float, list[HlPosition]] = {}
    for position in (row.position for row in fresh):
        liq_price = position.liq_price
        if liq_price is None or notional(position, price) < cfg.min_pos_usd:
            continue
        if not _on_right_side(position, liq_price, price):
            wrong.append(position)
        elif abs(liq_price - price) <= reach:
            by_bin.setdefault(floor_bin(liq_price, cfg.bin_usd), []).append(position)
    if wrong:
        _log.info("hl_liq_wrong_side_dropped", n=len(wrong), price=price,
                  ntl_usd=math.fsum(notional(p, price) for p in wrong))  # fmt: skip
    bins = tuple(_bin(px, by_bin[px], price) for px in sorted(by_bin))
    return LiqMap(
        bin_usd=cfg.bin_usd,
        min_pos_usd=cfg.min_pos_usd,
        range_pct=cfg.range_pct,
        bins=bins,
        magnet=build_magnet(bins, price, coverage_pct, rules),
    )


def _heaviest(levels: Sequence[tuple[float, float]], price: float) -> float | None:
    """`(价位, 金额)` 里最重的一档；并列取离现价近的。"""
    if not levels:
        return None
    return min(levels, key=lambda level: (-level[1], abs(level[0] - price)))[0]


def _label(bias: float, threshold: float) -> MagnetLabel:
    if bias >= threshold:
        return "up"
    return "down" if bias <= -threshold else "balanced"


def build_magnet(
    bins: Sequence[LiqMapBin], price: float, coverage_pct: float | None, rules: HlCalcRules
) -> LiqMagnet | None:
    """现价上下 `magnet.range_pct` 以内（按档的中点判断，上下对称）待清算额的偏向。

    `bias = (上方空头 − 下方多头) ÷ (上方空头 + 下方多头)`；`≥ threshold` 为 up，
    `≤ −threshold` 为 down，其余 balanced。`up_px` / `dn_px` 是各侧最重一档的
    代表价位（中点，且一定在该侧，见 `chain.calc.levels`），并列时取离现价近的；该侧没有为 None。

    Returns:
        两侧合计低于 `min_usd`、或覆盖率为 None / 低于 `min_coverage_pct` 时整体为 None。
    """
    cfg = rules.magnet
    if coverage_pct is None or coverage_pct < cfg.min_coverage_pct:
        return None
    reach = price * cfg.range_pct / _PCT
    width = rules.liq_map.bin_usd
    near = [b for b in bins if abs(b.px + width / 2 - price) <= reach]
    ups = [(liq_level(b.px, width, price, "short"), b.short_usd_m) for b in near if b.short_usd_m]
    downs = [(liq_level(b.px, width, price, "long"), b.long_usd_m) for b in near if b.long_usd_m]
    up_w = math.fsum(amount for _, amount in ups)
    dn_w = math.fsum(amount for _, amount in downs)
    if (up_w + dn_w) * _MILLION < cfg.min_usd:
        return None
    bias = round((up_w - dn_w) / (up_w + dn_w), _BIAS_DIGITS)
    return LiqMagnet(
        bias=bias,
        up_w_m=round(up_w, _USD_M_DIGITS),
        dn_w_m=round(dn_w, _USD_M_DIGITS),
        up_px=_heaviest(ups, price),
        dn_px=_heaviest(downs, price),
        label=_label(bias, cfg.threshold),
        range_pct=cfg.range_pct,
    )
