"""历史回放三类输入（基差、强平、期权痛点）测试用的一段行情。

结构部分只有两天多的 1m 条；基差的 30 日统计另铺一个月的 5 分钟标记价与现货点。三件事各发生一次：
`BASIS_AT` 起基差冲高一小时，`PAIN_AT` 起一个交割日的痛点上移，`LIQ_AT` 之前五分钟强平放量。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from market.domain import Bar1m, PriceSnap
from market.domain_p2 import ExpiryStat, LiqBucket
from market.rules import MarketRules
from market.runtime.p2.calcs import Calcs
from market.runtime.p2.history_extras import ExtrasParams
from market.sentinel.registry import Registry, default_registry
from market.storage.repo import MarketRepo

from .p2_fakes import DAY, HOUR, MIN, T0, FakeCalcs, price_at, seed_bars

END = T0 + 2 * DAY + 9 * HOUR
BASIS_AT = T0 + DAY
PAIN_AT = T0 + DAY + 6 * HOUR
LIQ_AT = T0 + 2 * DAY + 6 * HOUR
PRICE_GAP = (T0 + DAY + 12 * HOUR, T0 + DAY + 18 * HOUR)
"""这六小时没有价格快照：基差那条规则在这一段求不了值。"""
EXPIRIES = ("2026-12-25", "2027-01-29")
NEW_RULES = ("basis_extreme", "liq_burst", "maxpain_shift")


def params(rules: MarketRules) -> ExtrasParams:
    return ExtrasParams(rules, price_fresh_ms=3 * MIN, options_fresh_ms=15 * MIN)


def calcs(fake: FakeCalcs) -> Calcs:
    """假的结构计算器，配真实的规则表：只看新接上的三类输入时，用不着真的结构引擎。"""
    wanted = {*NEW_RULES, "data_health"}
    specs = tuple(spec for spec in default_registry().specs if spec.rule_id in wanted)
    return replace(fake.calcs(), registry=Registry(specs))


def _spot(ts_ms: int) -> float:
    return price_at((ts_ms - T0) // MIN)


def _basis(ts_ms: int) -> float:
    """基差（小数）：平时在万分之一上下来回，`BASIS_AT` 起一小时冲到千分之五。"""
    if BASIS_AT <= ts_ms < BASIS_AT + HOUR:
        return 0.005
    return 0.0001 + 0.00005 * ((ts_ms // (5 * MIN)) % 3 - 1)


def _close(market: str, open_ms: int) -> Bar1m:
    price = _spot(open_ms) * (1 + _basis(open_ms) if market == "mark" else 1)
    return Bar1m(
        "binance", market, "BTC", open_ms, price, price, price, price, 1.0, None, None,  # type: ignore[arg-type]
    )  # fmt: skip


def price_snap(ts_ms: int) -> PriceSnap:
    spot = _spot(ts_ms)
    perp = spot * (1 + _basis(ts_ms))
    return PriceSnap("binance", "BTC", ts_ms, perp, spot, perp, spot)


def liq_bucket(open_ms: int) -> LiqBucket:
    big = LIQ_AT - 5 * MIN <= open_ms < LIQ_AT
    usd = 900_000.0 if big else 2_000.0
    return LiqBucket("binance", "BTC", open_ms, usd, usd / 4, 3, True, True)


def expiry_stats(ts_ms: int) -> list[ExpiryStat]:
    near = 95_000.0 if ts_ms < PAIN_AT else 99_000.0
    return [
        ExpiryStat("BTC", ts_ms, EXPIRIES[0], near, 1_000.0),
        ExpiryStat("BTC", ts_ms, EXPIRIES[1], 96_000.0, 3_000.0),
    ]


@dataclass(frozen=True)
class Parts:
    """这份库里有哪几类输入。"""

    basis: bool = True
    liq: bool = True
    options: bool = True
    basis_days: int = 31


def seed(repo: MarketRepo, until_ms: int = END, parts: Parts | None = None) -> MarketRepo:
    """把 `until_ms` 之前已收盘 / 已采到的数据写进库里。"""
    parts = parts or Parts()
    seed_bars(repo, (until_ms - T0) // MIN)
    if parts.basis:
        first = T0 - parts.basis_days * DAY
        marks = range(first, until_ms - MIN + 1, 5 * MIN)
        repo.upsert_bars_1m([_close("mark", ts) for ts in marks])
        repo.upsert_bars_1m([_close("spot", ts) for ts in marks if ts < T0])
        repo.insert_prices(
            [
                price_snap(ts)
                for ts in range(T0, until_ms + 1, MIN)
                if not PRICE_GAP[0] <= ts < PRICE_GAP[1]
            ]
        )
    if parts.liq:
        repo.upsert_liq_buckets([liq_bucket(ts) for ts in range(T0, until_ms - MIN + 1, MIN)])
    if parts.options:
        stamps = range(T0, until_ms + 1, 5 * MIN)
        repo.insert_expiry_stats([stat for ts in stamps for stat in expiry_stats(ts)])
    return repo
