"""资金流 / 量能因子测试共用的造数与取值工具。"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterable, Mapping, Sequence

from quant.asof import AsOf
from quant.factors.registry import lookup
from quant.factors.spec import Params, RawResult, load_factor_set
from quant.series import HOUR_MS, MINUTE_MS, TF_MS, Bar, Point, SeriesReader, Tf

from .fakes import BarKey, FakeReader

T = 5_000 * 4 * HOUR_MS
"""测试用的正式格时刻 t。"""
SPOT: BarKey = ("binance", "spot", "1h")
PERP: BarKey = ("binance", "perp", "1h")
FACTORS = load_factor_set().by_id()
FLOW_IDS = tuple(i for i, s in FACTORS.items() if s.family == "F")
VOL_IDS = tuple(i for i, s in FACTORS.items() if s.family == "V")
LIQ_METRICS = tuple(
    f"liq_{side}_usd:{venue}" for venue in ("binance", "bybit") for side in ("long", "short")
)
BOOSTER_METRICS = tuple(
    f"p2.booster.{name}" for name in ("F_zperp_24h", "F_zperp_7d", "F_spot_perp24", "V_mkt24h")
)

Hourly = Callable[[int], float]
"""`k → 值`；k 是「距 t 第几根」，1 为最近（收盘恰在 t）。"""


def bar(
    k: int,
    *,
    net: float | None = 0.0,
    vol: float = 10.0,
    close: float = 100.0,
    open_: float | None = None,
    high: float | None = None,
    low: float | None = None,
    coverage: float = 1.0,
    tf: Tf = "1h",
    end_ms: int = T,
) -> Bar:
    """距 `end_ms` 第 k 根的条；`net=None` 表示来源不给买卖量。"""
    start = close if open_ is None else open_
    open_ms = end_ms - k * TF_MS[tf]
    return Bar(
        open_ms=open_ms,
        close_ms=open_ms + TF_MS[tf],
        open=start,
        high=max(start, close) if high is None else high,
        low=min(start, close) if low is None else low,
        close=close,
        vol_base=vol,
        buy_base=None if net is None else (vol + net) / 2,
        sell_base=None if net is None else (vol - net) / 2,
        coverage=coverage,
    )


def hours(count: int, *, net: Hourly | None = None, vol: Hourly | None = None) -> tuple[Bar, ...]:
    """t 之前 `count` 根连续的 1h 条，升序。"""
    return tuple(
        bar(k, net=net(k) if net else 0.0, vol=vol(k) if vol else 10.0) for k in range(count, 0, -1)
    )


def without(bars: Iterable[Bar], *missing: int) -> tuple[Bar, ...]:
    """去掉距 t 第 `missing` 根的条。"""
    gone = {T - k * HOUR_MS for k in missing}
    return tuple(b for b in bars if b.open_ms not in gone)


def noise(seed: int, count: int = 2_000, scale: float = 4.0) -> Hourly:
    """可复现的随机逐小时取值。"""
    rng = random.Random(seed)  # noqa: S311 - 只为造数
    values = [rng.gauss(0.0, scale) for _ in range(count + 1)]
    return lambda k: values[k]


def reader_of(
    bars: Mapping[BarKey, Sequence[Bar]] | None = None,
    points: Mapping[str, Sequence[Point]] | None = None,
) -> FakeReader:
    return FakeReader(bar_series=bars or {}, point_series=points or {})


def run(factor_id: str, reader: SeriesReader, t_ms: int = T, **overrides: object) -> RawResult:
    """按规则文件的参数算一个因子（`overrides` 覆盖个别参数），读取经过 `AsOf(strict=True)`。"""
    spec = FACTORS[factor_id]
    fn = lookup(spec.fn)
    assert fn is not None, f"{spec.fn} 还没实现"
    params = Params.model_validate({**spec.params.root, **overrides})
    return fn(AsOf(reader, t_ms, strict=True), t_ms, params)


def assert_missing(result: RawResult, reason: str) -> None:
    """取不到值：raw / cat 都是 None 且原因相符——绝不出现 0。"""
    assert (result.raw, result.cat, result.reason) == (None, None, reason)


def value(result: RawResult) -> float:
    """取到的数值；没取到直接失败并带上原因。"""
    assert result.raw is not None, result.reason
    return result.raw


def _random_bars(tf: Tf, days: int, seed: int, end_ms: int) -> tuple[Bar, ...]:
    rng = random.Random(seed)  # noqa: S311 - 只为造数
    price, out = 100_000.0, []
    for k in range(days * 24 * HOUR_MS // TF_MS[tf], 0, -1):
        close = price * math.exp(rng.gauss(0.0, 0.004))
        high, low = max(price, close) * 1.002, min(price, close) * 0.998
        vol = rng.uniform(200.0, 900.0)
        out.append(bar(k, net=rng.gauss(0.0, 80.0), vol=vol, open_=price, close=close, high=high,
                       low=low, tf=tf, end_ms=end_ms))  # fmt: skip
        price = close
    return tuple(out)


def _minutes(days: int, seed: int, end_ms: int) -> tuple[Point, ...]:
    rng = random.Random(seed)  # noqa: S311 - 只为造数
    count = days * 24 * 60
    return tuple(
        Point(end_ms - k * MINUTE_MS, end_ms - (k - 1) * MINUTE_MS, rng.expovariate(1e-4), None)
        for k in range(count, 0, -1)
    )


def full_market(end_ms: int, *, days: int = 34) -> FakeReader:
    """F / V 两族全部因子都取得到值的一套随机行情，数据一直到 `end_ms`。"""
    keys: tuple[BarKey, ...] = (
        SPOT, PERP, ("binance", "perp", "4h"), ("binance", "perp", "15m"),
        ("binance", "spot", "15m"), ("coinbase", "spot", "15m"),
    )  # fmt: skip
    bars = {key: _random_bars(key[2], days, i, end_ms) for i, key in enumerate(keys)}
    points = {name: _minutes(9, 100 + i, end_ms) for i, name in enumerate(LIQ_METRICS)}
    for i, name in enumerate(BOOSTER_METRICS):
        level = noise(200 + i, days * 24, 1.0)
        points[name] = tuple(
            Point(end_ms - k * HOUR_MS, end_ms - k * HOUR_MS, abs(level(k)) + 0.1, None)
            for k in range(days * 24, -1, -1)
        )
    return reader_of(bars, points)
