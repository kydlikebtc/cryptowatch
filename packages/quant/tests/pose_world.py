"""P / O / S / E 四族因子测试共用的合成行情：全部由解析式生成，处处确定，不含随机数。

`build_world` 给出截至 `END` 的全部输入序列；测试再按需截断、投毒、抽掉某一条序列。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from functools import cache

from quant.asof import AsOf
from quant.factors.params import Params, ParamValue
from quant.factors.registry import lookup
from quant.factors.spec import FactorSpec, RawResult, load_factor_set_version
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS, TF_MS, Bar, Point, Tf, bucket_open

from .fakes import BarKey, FakeReader

MONDAY = 1_798_416_000_000
"""2026-12-28 00:00 UTC，周一。"""
OFFICIAL = MONDAY + 2 * DAY_MS + 12 * HOUR_MS
PREVIEW = OFFICIAL + HOUR_MS
GRID = (MONDAY, OFFICIAL, PREVIEW)
"""三个有代表性的格：周界（也是日界）、普通正式格、小时预览。"""
END = OFFICIAL + DAY_MS
_START = MONDAY - 13 * 7 * DAY_MS
_M15 = TF_MS["15m"]
FACTORS_V2 = load_factor_set_version("factors-v2")


def spec_of(factor_id: str) -> FactorSpec:
    """规则文件里的因子规格；取第 2 版，它包含第 1 版的全部因子且定义相同。"""
    return FACTORS_V2.by_id()[factor_id]


def params_of(factor_id: str, **changes: ParamValue) -> Params:
    """规则文件里的参数，可替换个别键。"""
    return Params({**spec_of(factor_id).params.root, **changes})


def run(
    factor_id: str, reader: FakeReader, t_ms: int, asof_ms: int | None = None, /,
    **changes: ParamValue,
) -> RawResult:  # fmt: skip
    """用规则文件的参数算一个因子；读取器一律 `strict=True` 钳在 `asof_ms`（缺省 t）。"""
    fn = lookup(spec_of(factor_id).fn)
    assert fn is not None, f"{factor_id} 还没实现"
    view = AsOf(reader, t_ms if asof_ms is None else asof_ms, strict=True)
    return fn(view, t_ms, params_of(factor_id, **changes))


def snap(ts_ms: int, value: float) -> Point:
    """快照类点：可得时刻就是快照时刻。"""
    return Point(ts_ms, ts_ms, value, None)


def label(ts_ms: int, text: str) -> Point:
    """类别点。"""
    return Point(ts_ms, ts_ms, None, text)


def daily(day_ms: int, value: float, lag_h: int = 3) -> Point:
    """日度点：`ts_ms` 是那一天的起点，日末再过 `lag_h` 小时才可得。"""
    return Point(day_ms, day_ms + DAY_MS + lag_h * HOUR_MS, value, None)


def price(ts_ms: int) -> float:
    """合成价格，美元。"""
    h = (ts_ms - _START) / HOUR_MS
    return 60_000 + 4_000 * math.sin(h / 190) + 700 * math.sin(h / 13) + 90 * math.sin(h / 1.7)


def _bar15(open_ms: int, scale: float) -> Bar:
    prices = [price(open_ms + k * 5 * MINUTE_MS) * scale for k in range(4)]
    hour = open_ms // _M15
    vol = 120.0 + 40 * math.sin(hour / 7)
    buy = vol * (0.5 + 0.08 * math.sin(hour / 11))
    return Bar(open_ms, open_ms + _M15, prices[0], max(prices) + 25, min(prices) - 25, prices[-1],
               vol, buy, vol - buy, 1.0)  # fmt: skip


def aggregate(bars: tuple[Bar, ...], tf: Tf) -> tuple[Bar, ...]:
    """按 UTC 对齐把 15m 条聚合成更高周期（只要完整的）。"""
    groups: dict[int, list[Bar]] = {}
    for bar in bars:
        groups.setdefault(bucket_open(bar.open_ms, tf), []).append(bar)
    want = TF_MS[tf] // _M15
    return tuple(
        Bar(
            open_ms, open_ms + TF_MS[tf], group[0].open, max(b.high for b in group),
            min(b.low for b in group), group[-1].close, math.fsum(b.vol_base for b in group),
            math.fsum(b.buy_base or 0.0 for b in group),
            math.fsum(b.sell_base or 0.0 for b in group), 1.0,
        )
        for open_ms, group in sorted(groups.items()) if len(group) == want
    )  # fmt: skip


def _bars() -> dict[BarKey, tuple[Bar, ...]]:
    opens = range(_START, END, _M15)
    perp = tuple(_bar15(o, 1.0) for o in opens)
    out: dict[BarKey, tuple[Bar, ...]] = {("binance", "perp", "15m"): perp}
    for tf in ("1h", "4h", "1d"):
        key: Tf = "1h" if tf == "1h" else "4h" if tf == "4h" else "1d"
        out[("binance", "perp", key)] = aggregate(perp, key)
    out[("binance", "mark", "15m")] = tuple(_bar15(o, _mark_ratio(o)) for o in opens)
    out[("binance", "spot", "15m")] = tuple(_bar15(o, 0.9996) for o in opens)
    return out


def _mark_ratio(open_ms: int) -> float:
    return 1 + 0.0003 * math.sin((open_ms - _START) / HOUR_MS / 29)


def _every(
    step_ms: int, days: int, value: Callable[[float], float], *, offset_ms: int = 0
) -> tuple[Point, ...]:
    """每 `step_ms` 一个快照点，覆盖 `END` 之前 `days` 天；`value` 的自变量是小时数。"""
    grid = range(END - days * DAY_MS + offset_ms, END + 1, step_ms)
    return tuple(snap(ts, value((ts - _START) / HOUR_MS)) for ts in grid)


def _days(value: Callable[[float], float], days: int, lag_h: int) -> tuple[Point, ...]:
    last = END // DAY_MS * DAY_MS - DAY_MS
    grid = (last - k * DAY_MS for k in range(days, -1, -1))
    return tuple(daily(ts, value(ts / DAY_MS), lag_h) for ts in grid)


def _liquidations(phase: float) -> tuple[Point, ...]:
    minutes = range(MONDAY - 3 * HOUR_MS, END, MINUTE_MS)
    return tuple(
        Point(ts, ts + MINUTE_MS, max(0.0, 5e4 * math.sin(ts / MINUTE_MS / 9 + phase)), None)
        for ts in minutes
    )


def _points() -> dict[str, tuple[Point, ...]]:
    m5, h1 = 5 * MINUTE_MS, HOUR_MS
    out = {
        "basis_pct:binance": _every(15 * MINUTE_MS, 40, lambda h: 0.03 * math.sin(h / 29) + 0.04),
        "dvol": _every(h1, 40, lambda h: 45 + 6 * math.sin(h / 60)),
        "stable_cap_usd": _days(lambda d: 2.9e11 + 1e9 * math.sin(d / 9), 40, 6),
        "onchain.nrpl_usd": _days(lambda d: 4e8 * math.sin(d / 5), 100, 3),
        "onchain.cdd": _days(lambda d: 9e6 + 4e6 * math.sin(d / 7), 100, 3),
        "ls.top_pos:binance": _every(m5, 6, lambda h: 1.4 + 0.2 * math.sin(h / 15)),
        "ls.global_acct:binance": _every(m5, 6, lambda h: 1.9 + 0.3 * math.sin(h / 21)),
        "ls.acct:bybit": _every(m5, 6, lambda h: 1.2 + 0.2 * math.sin(h / 17)),
        "hl.magnet_bias": _every(h1, 6, lambda h: 0.6 * math.sin(h / 25)),
        "hl.underwater_long_usd": _every(h1, 6, lambda h: 3e8 + 1e8 * math.sin(h / 19)),
        "hl.underwater_short_usd": _every(h1, 6, lambda h: 2e8 + 1e8 * math.sin(h / 23)),
        "hl.smart_net_btc": _every(h1, 6, lambda h: 900 * math.sin(h / 31)),
        "hl.whale_net_btc": _every(h1, 6, lambda h: 4e3 * math.sin(h / 37)),
        "hl.coverage_pct": _every(h1, 6, lambda h: 55 + 5 * math.sin(h / 41)),
        "qqq_px:binance": _every(h1, 12, lambda h: 600 + 9 * math.sin(h / 40)),
        "qqq_px:bybit": _every(h1, 12, lambda h: 601 + 9 * math.sin(h / 40)),
        "opt.gex_usd": _every(m5, 35, lambda h: 3e7 * math.sin(h / 33) + 5e6),
        "opt.gamma_flip": _every(m5, 6, lambda h: 60_500 + 400 * math.sin(h / 50)),
        "opt.skew_25d_7d": _every(m5, 6, lambda h: 2 * math.sin(h / 30)),
        "opt.pc_ratio_oi": _every(m5, 6, lambda h: 0.6 + 0.05 * math.sin(h / 44)),
        "opt.maxpain_pull": _every(m5, 6, lambda h: 0.3 * math.sin(h / 20)),
        "p2.booster.O_dvol_pct": _every(h1, 6, lambda h: 50 + 40 * math.sin(h / 60)),
        "p2.trap.net_share": _every(h1, 6, lambda h: 0.01 * math.sin(h / 60)),
        "p2.range4h.pos_pct": _every(h1, 6, lambda h: 50 + 60 * math.sin(h / 9)),
        "p2.range4h.age_rel": _every(h1, 6, lambda h: 1 + 0.5 * math.sin(h / 70)),
        "p2.pivot.mid.leg": _every(h1, 6, lambda h: math.sin(h / 12)),
        "p2.div.active_dir": _every(h1, 6, lambda h: float(round(math.sin(h / 12)))),
        "p2.breakout4h.state": tuple(
            label(ts, "up.hot.golden.active" if ts < OFFICIAL else "none")
            for ts in range(END - 6 * DAY_MS, END + 1, h1)
        ),
        "p2.wave.phase": tuple(
            label(ts, "expansion" if ts < OFFICIAL else "target")
            for ts in range(END - 6 * DAY_MS, END + 1, h1)
        ),
        "cal.next_high_ms": _every(h1, 6, lambda h: float(OFFICIAL + 20 * h1)),
        "liq_long_usd:binance": _liquidations(0.0),
        "liq_short_usd:binance": _liquidations(1.0),
        "liq_long_usd:bybit": _liquidations(2.0),
        "liq_short_usd:bybit": _liquidations(0.5),
    }
    for i, venue in enumerate(("binance", "bybit", "okx", "hyperliquid")):
        out[f"funding_8h_pct:{venue}"] = _funding(i)
        out[f"oi_base:{venue}"] = _oi(i)
    for i, venue in enumerate(("binance", "bybit", "okx")):
        out[f"cex.lots_long_btc:{venue}"] = _lots(i)
        out[f"cex.lots_short_btc:{venue}"] = _lots(i + 3)
    return out


def _funding(i: int) -> tuple[Point, ...]:
    return _every(5 * MINUTE_MS, 6, lambda h: 0.01 + 0.004 * math.sin(h / 18 + i))


def _lots(i: int) -> tuple[Point, ...]:
    return _every(HOUR_MS, 6, lambda h: 2e4 * (i + 1) + 5e3 * math.sin(h / 16 + i))


def _oi(i: int) -> tuple[Point, ...]:
    return _every(5 * MINUTE_MS, 6, lambda h: 1e5 * (i + 1) + 3e3 * math.sin(h / 14 + i))


@cache
def build_world() -> FakeReader:
    """截至 `END` 的完整合成行情。"""
    return FakeReader(bar_series=_bars(), point_series=_points())


def truncated(reader: FakeReader, cut_ms: int) -> FakeReader:
    """只留下 `cut_ms` 及以前可得的数据。"""
    return FakeReader(
        bar_series={k: tuple(b for b in v if b.close_ms <= cut_ms)
                    for k, v in reader.bar_series.items()},
        point_series={k: tuple(p for p in v if p.avail_ms <= cut_ms)
                      for k, v in reader.point_series.items()},
    )  # fmt: skip


def without(reader: FakeReader, *names: str | BarKey) -> FakeReader:
    """整条抽掉若干序列。"""

    def keep[K, V](series: Mapping[K, V]) -> dict[K, V]:
        return {k: v for k, v in series.items() if k not in names}

    return FakeReader(bar_series=keep(reader.bar_series), point_series=keep(reader.point_series))


def poisoned(reader: FakeReader, cut_ms: int) -> FakeReader:
    """`cut_ms` 之后的每一条数据都换成离谱的值。"""

    def bad_bar(bar: Bar) -> Bar:
        return Bar(bar.open_ms, bar.close_ms, 1.0, 9e9, 1e-6, 9e9, 1e12, 1e12, 0.0, 1.0)

    def bad_point(point: Point) -> Point:
        if point.text is not None:
            return Point(point.ts_ms, point.avail_ms, None, "POISON")
        return Point(point.ts_ms, point.avail_ms, -1e15, None)

    return FakeReader(
        bar_series={k: tuple(b if b.close_ms <= cut_ms else bad_bar(b) for b in v)
                    for k, v in reader.bar_series.items()},
        point_series={k: tuple(p if p.avail_ms <= cut_ms else bad_point(p) for p in v)
                      for k, v in reader.point_series.items()},
    )  # fmt: skip
