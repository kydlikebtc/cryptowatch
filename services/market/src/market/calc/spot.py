"""现货主动净买卖计算器（规格 3.2）：24h 净量、基线、速率、集中区、挂单墙。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, cast

from common.logging import get_logger
from contract import SPOT_VENUES, SpotRow, SpotVenue, Wall, WallSide, Zone
from market.calc._lookup import HOUR_MS, MINUTE_MS, PCT
from market.calc.types import SpotInputs
from market.domain import Bar1m, BookSnap, FlowHour
from market.rules.model import SpotRules

__all__ = ["spot_rows"]

_log = get_logger(__name__)

_VENUES: Final = cast("tuple[SpotVenue, ...]", SPOT_VENUES)
_DAY_H: Final = 24
_ZONE_LONG_H: Final = 72
_RATE_HOURS: Final = (1, 4, _DAY_H)
_USD_PER_M: Final = 1_000_000.0
_COVERED_DIGITS: Final = 2


@dataclass(frozen=True, slots=True)
class _Window:
    """一个时间窗口内有买卖量的 1m 条的汇总。

    Attributes:
        hours: 窗口长度，小时。
        buy / sell: 有买卖量的分钟的主动买入 / 卖出量之和（没有买卖量的分钟不计入）。
        covered: 有买卖量的分钟占窗口应有分钟数的比例达到门槛为 True。
        flows: 窗口内每根有买卖量的条的 (收盘价, 净量)，集中区用。
    """

    hours: int
    buy: float
    sell: float
    covered: bool
    flows: tuple[tuple[float, float], ...]

    @property
    def net(self) -> float:
        return self.buy - self.sell


def _window(bars: Sequence[Bar1m], now_ms: int, hours: int, rules: SpotRules) -> _Window:
    """汇总 `[now_ms − hours, now_ms)` 内的条；同一分钟重复的条只算第一根。"""
    start_ms = now_ms - hours * HOUR_MS
    buy = sell = 0.0
    flows: list[tuple[float, float]] = []
    seen: set[int] = set()
    for bar in bars:
        if not start_ms <= bar.open_ms < now_ms or bar.open_ms in seen:
            continue
        if bar.buy_base is None or bar.sell_base is None:
            continue
        seen.add(bar.open_ms)
        buy += bar.buy_base
        sell += bar.sell_base
        flows.append((bar.close, bar.buy_base - bar.sell_base))
    expected = hours * HOUR_MS // MINUTE_MS
    covered = len(flows) / expected >= rules.min_window_coverage
    return _Window(hours, buy, sell, covered, tuple(flows))


def _rate(window: _Window) -> float | None:
    return window.net / window.hours if window.covered else None


def _baseline(hours: Sequence[FlowHour], now_ms: int, days: int, rules: SpotRules) -> float | None:
    """近 `days` 个 24h 窗口的日均主动净量 = 完整小时的平均每小时净量 × 24。

    只采用完整小时（`minutes ≥ min_hour_minutes`）；完整小时占应有小时数的比例不到
    `min_window_coverage` 时为 None——缺的小时既不按 0 计，也不拿残缺窗口冒充。
    """
    expected = days * _DAY_H
    start_ms = now_ms - expected * HOUR_MS
    nets = {
        hour.open_ms: hour.buy_base - hour.sell_base
        for hour in hours
        if start_ms <= hour.open_ms < now_ms and hour.minutes >= rules.min_hour_minutes
    }
    if len(nets) / expected < rules.min_window_coverage:
        return None
    return sum(nets.values()) / len(nets) * _DAY_H


def _zones(window: _Window, rules: SpotRules) -> tuple[Zone, ...]:
    """净量按收盘价所在的价格桶累加，取 |净量| 最大的 `zone_top_n` 个（并列时价低者在前）。"""
    if not window.covered:
        return ()
    bucket = rules.zone_bucket_usd
    nets: dict[float, float] = {}
    for close, net in window.flows:
        lo = math.floor(close / bucket) * bucket
        if lo > 0:
            nets[lo] = nets.get(lo, 0.0) + net
    ranked = sorted(nets.items(), key=lambda item: (-abs(item[1]), item[0]))
    return tuple(
        Zone(lo=lo, hi=lo + bucket, net_btc=net, side="buy" if net >= 0 else "sell")
        for lo, net in ranked[: rules.zone_top_n]
    )


@dataclass(frozen=True, slots=True)
class _WallBucket:
    price: float
    qty: float
    usd: float


def _bucket_key(price: float, side: WallSide, bucket: float) -> float:
    """档位所属价格桶的标价：买墙取桶下沿 `[key, key + bucket)`，卖墙取桶上沿
    `(key − bucket, key]`。

    这样买墙不高于、卖墙不低于它包含的任何一笔挂单——含现价的那个桶里的卖单不会被标到现价下方。
    """
    steps = price / bucket
    return (math.ceil(steps) if side == "ask" else math.floor(steps)) * bucket


def _side_buckets(
    book: BookSnap, side: WallSide, price: float, rules: SpotRules
) -> dict[float, _WallBucket]:
    """该侧 `price × (1 ± wall_depth_pct%)` 内的全部档位按 `wall_bucket_usd` 聚合：标价 → 桶。"""
    depth = rules.wall_depth_pct / PCT
    lo, hi = price * (1 - depth), price * (1 + depth)
    bucket = rules.wall_bucket_usd
    sums: dict[float, tuple[float, float]] = {}
    for level in book.asks if side == "ask" else book.bids:
        if not lo <= level.price <= hi:
            continue
        key = _bucket_key(level.price, side, bucket)
        # 桶下沿 ≤ 0：桶宽相对价格太大（标的价格低于桶宽），不是有意义的价位
        if (key - bucket if side == "ask" else key) <= 0:
            continue
        qty, usd = sums.get(key, (0.0, 0.0))
        sums[key] = (qty + level.qty_base, usd + level.qty_base * level.price)
    return {key: _WallBucket(key, qty, usd) for key, (qty, usd) in sums.items()}


def _top_buckets(buckets: dict[float, _WallBucket], rules: SpotRules) -> list[_WallBucket]:
    """量最大的 `wall_top_n` 档（并列时价低者在前）。"""
    ranked = sorted(buckets.values(), key=lambda b: (-b.qty, b.price))
    return ranked[: rules.wall_top_n]


def _is_stable(wall: _WallBucket, previous: dict[float, _WallBucket], rules: SpotRules) -> bool:
    """上一轮同侧同价位「存在」：那一档当时的量不少于本轮的 `wall_stable_min_ratio`。"""
    before = previous.get(wall.price)
    return before is not None and before.qty >= wall.qty * rules.wall_stable_min_ratio


def _walls(
    book: BookSnap | None, prev_book: BookSnap | None, price: float | None, rules: SpotRules
) -> tuple[Wall, ...]:
    """先 ask 后 bid、每侧按量降序；上一轮同侧同价位存在为 stable，否则 new。"""
    if book is None or price is None or price <= 0:
        return ()
    if book.covered_pct < rules.wall_depth_pct:
        _log.debug("spot_book_narrower_than_wall_depth", venue=book.venue,
                   covered_pct=book.covered_pct, wall_depth_pct=rules.wall_depth_pct)  # fmt: skip
    walls: list[Wall] = []
    sides: tuple[WallSide, ...] = ("ask", "bid")
    for side in sides:
        previous = {} if prev_book is None else _side_buckets(prev_book, side, price, rules)
        walls.extend(
            Wall(
                side=side,
                price=b.price,
                btc=b.qty,
                usd_m=b.usd / _USD_PER_M,
                persistence="stable" if _is_stable(b, previous, rules) else "new",
            )
            for b in _top_buckets(_side_buckets(book, side, price, rules), rules)
        )
    return tuple(walls)


def _covered_pct(book: BookSnap | None, price: float | None, rules: SpotRules) -> float | None:
    """挂单墙实际看到的范围：现价上下各百分之几，两侧取小，不超过要看的深度。

    交易所一次只给有限的档数，挂单密的时候只够看到现价附近，更远处有没有墙并不知道。没有订单簿、
    没有现价（墙也就没算）为 None；窄到舍入后是 0 同样为 None——契约要求大于 0。
    """
    if book is None or price is None or price <= 0:
        return None
    covered = round(min(book.covered_pct, rules.wall_depth_pct), _COVERED_DIGITS)
    return covered if covered > 0 else None


def _row(
    venue: SpotVenue, inputs: SpotInputs | None, now_ms: int, price: float | None, rules: SpotRules
) -> SpotRow:
    bars = inputs.bars if inputs is not None else ()
    flow_hours = inputs.flow_hours if inputs is not None else ()
    hour_1, hour_4, day = (_window(bars, now_ms, hours, rules) for hours in _RATE_HOURS)
    long_window = _window(bars, now_ms, _ZONE_LONG_H, rules)
    if bars and not day.covered:
        _log.debug("spot_flow_accumulating", venue=venue, minutes_with_flow=len(day.flows))
    return SpotRow(
        venue=venue,
        net_24h_btc=day.net if day.covered else None,
        buy_24h_btc=day.buy if day.covered else None,
        sell_24h_btc=day.sell if day.covered else None,
        base_7d_btc=_baseline(flow_hours, now_ms, rules.base_short_days, rules),
        base_30d_btc=_baseline(flow_hours, now_ms, rules.base_long_days, rules),
        rate_1h=_rate(hour_1),
        rate_4h=_rate(hour_4),
        rate_24h=_rate(day),
        zones_24h=_zones(day, rules),
        zones_72h=_zones(long_window, rules),
        walls=_walls(
            inputs.book if inputs else None, inputs.prev_book if inputs else None, price, rules
        ),
        wall_covered_pct=_covered_pct(inputs.book if inputs else None, price, rules),
    )


def spot_rows(
    inputs: Sequence[SpotInputs], now_ms: int, price: float | None, rules: SpotRules
) -> tuple[SpotRow, ...]:
    """每个场所一行，顺序固定为 `contract.SPOT_VENUES`（缺输入的场所补全 null 行、空列表）。

    - `buy_24h_btc` / `sell_24h_btc` / `net_24h_btc`：近 24h 有买卖量的 1m 条之和；有买卖量的
      分钟占比不到 `min_window_coverage` 时三项为 null（积累中）。
    - `rate_1h` / `rate_4h` / `rate_24h`：对应窗口的净量 ÷ 小时数；覆盖不足为 null。
    - `base_7d_btc` / `base_30d_btc`：由 `flow_hours` 取最近 `base_short_days` /
      `base_long_days` 个完整 24h 窗口（以 now 为右端点向前切）的日均净量；完整小时
      （`minutes ≥ min_hour_minutes`）占比不到 `min_window_coverage` 为 null。
    - `zones_24h` / `zones_72h`：每根 1m 条的净量记入其收盘价所在的 `zone_bucket_usd` 桶，
      取 |净量| 最大的 `zone_top_n` 个，按 |net_btc| 降序；窗口覆盖不足时为空。
    - `walls`：订单簿在 `price × (1 ± wall_depth_pct%)` 内按 `wall_bucket_usd` 聚合（买墙标在
      桶下沿、卖墙标在桶上沿），每侧取量最大的 `wall_top_n` 档，先 ask 后 bid、每侧按 btc
      降序；上一轮订单簿同侧同价位存在（量不少于本轮的 `wall_stable_min_ratio`，不要求也在
      Top N 里）为 stable，否则 new。`price` 或 `book` 缺失时为空。
    - `wall_covered_pct`：这一份订单簿实际看到现价上下各百分之几（两侧取小，最多
      `wall_depth_pct`）；没有订单簿、没有现价、或舍入后是 0 时为 null。

    Raises:
        ValueError: 同一场所给了两份输入。
    """
    by_venue: dict[str, SpotInputs] = {}
    for item in inputs:
        if item.venue in by_venue:
            raise ValueError(f"现货输入里场所重复: {item.venue}")
        by_venue[item.venue] = item
    return tuple(_row(venue, by_venue.get(venue), now_ms, price, rules) for venue in _VENUES)
