"""跨规则测试用的整轮场景：一对快照，15 条规则在这一轮全部命中。

每类数据只放刚好触发的最小样本；数字沿用各规则自己测试里验证过的那几组。
"""

from __future__ import annotations

from typing import Literal

from market.domain_p2 import BarAgg, LiqBucket
from market.sentinel.types import (
    SERIES_PERP_1H,
    SERIES_PERP_4H,
    SERIES_PERP_15M,
    SERIES_SPOT_4H,
    Snapshot,
)

from .factories import (
    DAY,
    MIN,
    T0,
    H,
    bar,
    box,
    breakout,
    broken,
    derivatives,
    divergence,
    expiry_stat,
    health,
    liq,
    options,
    pivot,
    pivots_block,
    range_block,
    snapshot,
    trap,
    wave,
)

NOW = T0 + 20_000
PREV = NOW - MIN
EXPIRY = "2026-12-25"


def _bars() -> dict[str, list[BarAgg]]:
    """15m 急涨 1,000 美元（1H ATR 400）、现货 4H 净量 z = +3、永续 z = +1.5。"""
    spike_open, slot = T0 - 15 * MIN, T0 - 4 * H
    quarter = [bar("15m", spike_open - d * DAY, vol=100.0) for d in reversed(range(1, 31))]
    quarter.append(bar("15m", spike_open, open_px=97_000.0, close=98_000.0, vol=310.0))
    hourly = [bar("1h", T0 - i * H, high=97_200.0, low=96_800.0) for i in reversed(range(1, 25))]
    return {
        SERIES_PERP_15M: quarter,
        SERIES_PERP_1H: hourly,
        SERIES_SPOT_4H: _flow("spot", slot, 300.0),
        SERIES_PERP_4H: _flow("perp", slot, 150.0),
    }


def _flow(market: Literal["spot", "perp"], slot: int, last_net: float) -> list[BarAgg]:
    """30 天同时段 4H 条（净量 ±100 交替：均值 0、标准差 100）加最后一根。"""
    history = [
        bar("4h", slot - d * DAY, net=100.0 if d % 2 else -100.0, vol=1_000.0, market=market)
        for d in reversed(range(1, 31))
    ]
    return [*history, bar("4h", slot, net=last_net, vol=1_000.0, market=market)]


def _liq() -> tuple[LiqBucket, ...]:
    """币安三天基线（每分钟 2 万美元）之后，五分钟内 400 万美元强平、多头占多。"""
    start = T0 - 5 * MIN
    base = [liq(start - i * MIN, 10_000.0, 10_000.0) for i in reversed(range(1, 3 * 1440 + 1))]
    burst = [liq(start + i * MIN, 600_000.0, 200_000.0) for i in range(5)]
    return (*base, *burst)


def busy_round() -> tuple[Snapshot, Snapshot]:
    """返回 `(上一轮, 本轮)`：本轮 15 条规则各至少出一条候选（`maxpain_shift` 出两条）。"""
    seen_pivot = pivot("high", 99_000.0, T0 - 40 * H)
    known_trap, known_div = trap("long"), divergence("bearish", second_ms=T0 - 9 * H)
    up = breakout(1, age_h=0.01, tp1_hit=True)
    prev = snapshot(
        PREV,
        range_block=range_block(box(), broken(breakout(-1, brk_ms=T0 - 6 * H, age_h=6.0))),
        pivots=pivots_block(small=[seen_pivot]),
        derivatives=derivatives("none"),
        traps=(known_trap,),
        divergences=(known_div,),
        # 上一轮：期权块还没有一天前的参考、数据源还正常 —— 两条边沿规则本轮才越线
        options=options([(EXPIRY, 12_000.0, 101_000.0)]),
        health=(health("deribit.rest", True, PREV),),
    )
    now = snapshot(
        NOW,
        price=98_000.0,
        bars=_bars(),
        liq=_liq(),
        range_block=range_block(
            broken(up),
            broken(breakout(-1, brk_ms=T0 - 6 * H, age_h=6.0, failed=True)),
            wave("breakout", direction=1, brk=up),
        ),
        pivots=pivots_block(small=[seen_pivot, pivot("low", 95_200.0, T0 - 12 * H)]),
        derivatives=derivatives("super", 0.171, 3.9),
        traps=(
            trap("long", status="trapped"),
            trap("short", venue="bybit", entry_ms=T0 - 4 * H),
        ),
        divergences=(
            divergence("bearish", second_ms=T0 - 9 * H, verdict="confirmed"),
            divergence("bullish", second_ms=T0 - H),
        ),
        options=options([(EXPIRY, 12_000.0, 101_000.0)]),
        expiry_stats_prev=(expiry_stat(EXPIRY, NOW - 24 * H, 10_000.0, 97_000.0),),
        health=(health("deribit.rest", False, NOW - 8 * MIN),),
    )
    return prev, now
