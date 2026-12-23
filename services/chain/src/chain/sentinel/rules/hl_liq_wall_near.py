"""规则 `hl_liq_wall_near`：现价临近清算地图上的大档位（规格第 10 节，清算地图见 5.5）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import (
    MEASURED,
    SIDE_LABELS,
    fmt_m,
    fmt_price,
    fmt_share,
    fmt_span,
    price_key,
)
from contract import HlPositionsBlock, LiqMap, PositionSide
from sentinelkit import Candidate, RuleCfg

__all__ = ["hl_liq_wall_near"]

RULE_ID = "hl_liq_wall_near"
_USD_PER_M: Final = 1_000_000.0
_SIDES: Final[tuple[PositionSide, ...]] = ("long", "short")


@dataclass(frozen=True, slots=True)
class _Wall:
    """某一侧的一档。`rank` 是它在该侧按名义额的名次（1 起）；现价已到该档时 `dist_pct` 为 0。"""

    side: PositionSide
    lo: float
    hi: float
    usd_m: float
    holders: int
    rank: int
    dist_pct: float


def _distance_pct(side: PositionSide, lo: float, hi: float, price: float) -> float | None:
    """现价到该档**近端**的距离，%；档位落在错误一侧（多头档在上方、空头档在下方）返回 None。"""
    gap = price - hi if side == "long" else lo - price
    wrong_side = lo > price if side == "long" else hi <= price
    return None if wrong_side else max(gap, 0.0) / price * 100


def _side_walls(side: PositionSide, liq_map: LiqMap, price: float) -> list[_Wall]:
    """某一侧全部有效档位，按名义额从大到小（同额取价位低的在前）。"""
    rows: list[tuple[float, float, int, float]] = []
    for item in liq_map.bins:
        usd_m = item.long_usd_m if side == "long" else item.short_usd_m
        dist = _distance_pct(side, item.px, item.px + liq_map.bin_usd, price)
        if usd_m > 0 and dist is not None:
            rows.append((usd_m, item.px, item.n, dist))
    rows.sort(key=lambda row: (-row[0], row[1]))
    return [
        _Wall(side, px, px + liq_map.bin_usd, usd_m, n, rank, dist)
        for rank, (usd_m, px, n, dist) in enumerate(rows, start=1)
    ]


def _candidate(wall: _Wall, price: float, block: HlPositionsBlock, rule_cfg: RuleCfg) -> Candidate:
    side, where = SIDE_LABELS[wall.side], "下方" if wall.side == "long" else "上方"
    limit, amount = f"{rule_cfg.param('dist_pct'):g}%", fmt_m(wall.usd_m)
    distance = "现价已到该档" if wall.dist_pct == 0 else f"距离 {wall.dist_pct:.2f}%"
    return Candidate(
        rule_id=RULE_ID,
        dir=-1 if wall.side == "long" else 1,
        severity=rule_cfg.severity,
        title=f"HL 清算密集位临近：{where} {fmt_price(wall.lo)}",
        lines=(
            f"{fmt_span(wall.lo, wall.hi)} 有{side}待清算 {amount}，是{where}第 {wall.rank} 大档",
            f"现价 {fmt_price(price)}，{distance}（触发线 {limit}）",
        ),
        kv=(
            ("方向", side),
            ("价位", fmt_span(wall.lo, wall.hi)),
            ("待清算额", amount),
            ("户数", str(wall.holders)),
            ("该侧名次", str(wall.rank)),
            ("距离", f"{wall.dist_pct:.2f}%"),
            ("覆盖率", fmt_share(block.coverage.pct, 1)),
            ("口径", MEASURED),
        ),
        dedup_key=f"{RULE_ID}:{wall.side}:{price_key(wall.lo)}",
        price=price,
    )


def hl_liq_wall_near(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """某一侧名义额前 `top_n` 大的档位里，离现价不足 `dist_pct`% 且 ≥ `min_usd` 的，每档一条。

    距离量到该档的近端（下方档位的上沿、上方档位的下沿），现价已到该档为 0。水位型：只看本轮，
    临近期间每轮都出同一个键，由引擎去重；去重期过后仍然临近会再提醒一次。

    dir：下方多头档为 -1，上方空头档为 1（价格去触碰它的方向）。
    dedup_key：`hl_liq_wall_near:{long|short}:{档位下沿}`，价格在触发线两侧抖动不会重复。
    """
    block = snapshot.hl
    if block is None or block.liq_map is None or block.price is None:
        return []
    top_n, min_usd_m = int(rule_cfg.param("top_n")), rule_cfg.param("min_usd") / _USD_PER_M
    return [
        _candidate(wall, block.price, block, rule_cfg)
        for side in _SIDES
        for wall in _side_walls(side, block.liq_map, block.price)[:top_n]
        if wall.usd_m >= min_usd_m and wall.dist_pct < rule_cfg.param("dist_pct")
    ]
