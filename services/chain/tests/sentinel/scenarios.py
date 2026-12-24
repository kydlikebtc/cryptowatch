"""「大忙轮」：同一轮里 11 条规则全部触发（规则共性测试与整条链路测试共用）。"""

from __future__ import annotations

from typing import Final

from chain.sentinel import ChainSnapshot

from .factories import (
    HOUR_CLOSE,
    MIN,
    NOW,
    H,
    band,
    batch,
    cell,
    cex_block,
    consensus,
    hl_block,
    liq_est_block,
    liq_event,
    magnet,
    smart_event,
    snap,
    swept,
    taker_window,
    wall,
)

PREV: Final = NOW - MIN
_OLD: Final = HOUR_CLOSE - 9 * H


def busy_round() -> tuple[ChainSnapshot, ChainSnapshot]:
    """返回（上一轮，本轮）。"""
    old = batch("okx", first_ms=_OLD, status="underwater_holding", status_label="浮亏扛单")
    stopped = batch(
        "okx", first_ms=_OLD, status="stopping_out", status_label="疑似止损",
        status_since_ms=HOUR_CLOSE, retained_pct=55.0,
    )  # fmt: skip
    prev = snap(
        PREV,
        hl=hl_block(mag=magnet(), now_ms=PREV),
        cex=cex_block([old], as_of_ms=PREV),
        liq_est=liq_est_block(major=[band(96_200)], as_of_ms=PREV),
        magnet_label_rounds=2,
    )
    now = snap(
        hl=hl_block(
            mag=magnet(),
            bins=[wall(97_250, short_m=45.0)],
            smart=[smart_event(), smart_event(2, action="add")],
            liqs=[liq_event(ntl_usd_m=12.0)],
        ),
        cex=cex_block([batch(), stopped], tilt=consensus("aligned_long", 1.4, 1.2)),
        liq_est=liq_est_block(swept_rows=[swept(96_250)]),
        magnet_label_rounds=3,
        big_trades_window=taker_window(cell(buy=60.0)),
        hl_429_10m=1,
    )
    return prev, now
