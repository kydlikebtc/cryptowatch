"""OKX 响应 → 领域类型的纯函数。

**统计接口的时刻语义**（2026-12-23 实测，官方文档只写「timestamp」）：持仓量与三个多空比的行
标的是**周期起点**，值却是**周期末**的——1H 序列里 T 的值等于 5m 序列里 T+55 分钟的值，
正在进行的周期也会出现在第一行并持续变化。领域类型的 `ts_ms` 是「该点代表的时刻」，所以这里
统一加一个周期，并丢掉还没走完的行；否则 1H 的 ΔOI 会整整错开一小时。
主动买卖量是周期累计，`ts_ms` 按约定保留周期起点，同样丢掉没走完的行（调用方把 `now_ms` 往回拨，
就能连同还没定稿的周期一起丢掉）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from chain.collectors.cex.parsing import (
    as_list,
    as_mapping,
    as_row,
    need_float,
    need_int,
    need_positive,
    need_share,
)
from chain.domain import (
    DataRes,
    LiqOrder,
    MmrTier,
    OiPoint,
    PositionSide,
    RatioKind,
    RatioPoint,
    TakerPoint,
)
from netkit import ResponseFormatError

__all__ = ["parse_liq_orders", "parse_oi", "parse_ratios", "parse_taker", "parse_tiers"]

_VENUE: Final = "okx"
_LIQ_SIDES: Final[Mapping[str, PositionSide]] = {"sell": "long", "buy": "short"}
"""强平单的下单方向 → 被强平的方向：平多是卖单，平空是买单。"""


def _ended_rows(
    rows: Iterable[object], width: int, step_ms: int, now_ms: int, what: str
) -> list[tuple[int, list[Any]]]:
    """已经走完的周期：[(周期起点, 整行), …]。"""
    parsed = ((need_int(row[0], what), row) for row in (as_row(raw, width, what) for raw in rows))
    return [(ts, row) for ts, row in parsed if ts + step_ms <= now_ms]


def parse_oi(
    rows: Iterable[object], symbol: str, res: DataRes, *, step_ms: int, now_ms: int, factor: float
) -> list[OiPoint]:
    """行为 `[ts, oi(张), oiCcy(币), oiUsd]`；取币数量与美元，乘 `factor` 成单边。"""
    what = "okx open-interest-history"
    return [
        OiPoint(
            venue=_VENUE,
            symbol=symbol,
            ts_ms=ts + step_ms,
            oi_base=need_positive(row[2], what) * factor,
            oi_usd=need_positive(row[3], what) * factor,
            res=res,
        )
        for ts, row in _ended_rows(rows, 4, step_ms, now_ms, what)
    ]


def parse_ratios(
    rows: Iterable[object],
    symbol: str,
    kind: RatioKind,
    period: DataRes,
    *,
    step_ms: int,
    now_ms: int,
) -> list[RatioPoint]:
    """行为 `[ts, 多 ÷ 空]`；r 换算成多头占比 r ÷ (1 + r)。"""
    what = f"okx {kind}"
    points: list[RatioPoint] = []
    for ts, row in _ended_rows(rows, 2, step_ms, now_ms, what):
        ratio = need_float(row[1], what)
        points.append(RatioPoint(_VENUE, symbol, kind, ts + step_ms, period, ratio / (1.0 + ratio)))
    return points


def parse_taker(
    rows: Iterable[object], symbol: str, res: DataRes, *, step_ms: int, now_ms: int
) -> list[TakerPoint]:
    """行为 `[ts, 主动卖, 主动买]`（`unit=0` 时单位为币）——卖在前。"""
    what = "okx taker-volume-contract"
    return [
        TakerPoint(
            venue=_VENUE,
            symbol=symbol,
            ts_ms=ts,
            res=res,
            buy_base=need_float(row[2], what),
            sell_base=need_float(row[1], what),
        )
        for ts, row in _ended_rows(rows, 3, step_ms, now_ms, what)
    ]


def parse_tiers(
    rows: Iterable[object], symbol: str, *, face_base: float, mark_price: float, as_of_ms: int
) -> list[MmrTier]:
    """`maxSz` 是张数：× 面值 × 标记价折成名义额上限。按档位升序。"""
    what = "okx position-tiers"
    tiers = [
        MmrTier(
            venue=_VENUE,
            symbol=symbol,
            tier=need_int(row.get("tier"), what),
            notional_cap_usd=need_positive(row.get("maxSz"), what) * face_base * mark_price,
            mmr=need_share(row.get("mmr"), what),
            max_leverage=need_positive(row.get("maxLever"), what),
            as_of_ms=as_of_ms,
            source="api",
        )
        for row in (as_mapping(raw, what) for raw in rows)
    ]
    if not tiers:
        raise ResponseFormatError(f"{what}: 返回了空的档位表")
    return sorted(tiers, key=lambda tier: tier.tier)


def parse_liq_orders(
    groups: Iterable[object], symbol: str, inst_id: str, *, face_base: float
) -> list[LiqOrder]:
    """`data[].details[]` 里属于 `inst_id` 的强平单；`sz` 张数 × 面值 = 币数量。

    `posSide` 为 long / short 时必须与下单方向一致（实测 1,200 笔全部一致），不一致说明口径变了，
    直接报错；单向持仓模式（net）只看下单方向。
    """
    what = "okx liquidation-orders"
    orders: list[LiqOrder] = []
    for raw in groups:
        group = as_mapping(raw, what)
        if group.get("instId") != inst_id:
            continue
        for item in as_list(group.get("details"), what):
            row = as_mapping(item, what)
            orders.append(
                LiqOrder(
                    venue=_VENUE,
                    symbol=symbol,
                    ts_ms=need_int(row.get("ts"), what),
                    side=_liq_side(row, what),
                    size_base=need_positive(row.get("sz"), what) * face_base,
                    price=need_positive(row.get("bkPx"), what),
                    price_kind="bankruptcy",
                )
            )
    return orders


def _liq_side(row: Mapping[str, Any], what: str) -> PositionSide:
    side = _LIQ_SIDES.get(str(row.get("side")))
    pos_side = row.get("posSide")
    if side is None or (pos_side in ("long", "short") and pos_side != side):
        raise ResponseFormatError(f"{what}: 方向非法 side={row.get('side')!r} posSide={pos_side!r}")
    return side
