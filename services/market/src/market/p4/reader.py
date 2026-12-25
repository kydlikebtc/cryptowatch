"""`MarketReader`：行情库上的 `quant.series.SeriesReader`（规格 2.2）。

**每轮新建一个**：同一轮里各任务看到同一份快照，读过的 K 线在它的生命周期内只读一次库；
下一轮换新的，补到的数据自然可见。只在计算线程里用，不加锁。

- 协议的窗口按可得时刻左开右闭 `(start_ms, end_ms]`，仓储按开盘 / 点时刻左闭右开，换算都在这里。
- `now_ms` 之后才收盘的条、才可得的点一律不返回，哪怕窗口伸到了未来。
- 只管「库里有什么」，不管「当时能不能知道」：因子一律在外面套 `AsOf(strict=True)` 再读。
- 分钟级的未平仓量与强平按 UTC 日分块缓存：补算历史时一轮要看几十个相邻的时刻，每个都回看一个月，
  逐个整窗读库会把主循环占住一分钟以上。

**K 线来源**：由 1m 条聚合，桶里缺分钟照常输出，`coverage` 记实有分钟占比，用不用由因子的门槛定。
1h 及以上的桶自有覆盖不足 `own_min_coverage` 时，改用场所的高周期 K 线（`bars_htf`，量价完整、
没有买卖量，`coverage=1`）；两样都没有才输出残缺的自有条。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import groupby
from typing import Final, cast, get_args

from market.calc._bars import aggregate_bars
from market.domain import ClosePoint, HtfInterval, MarketKind, Venue
from market.domain_p2 import BarAgg
from market.p4.chain_points import CHAIN_SERIES, ChainPoints
from market.p4.store_metrics import MetricsRepo
from market.ports import Store
from quant.factors.metrics import metric_spec
from quant.series import DAY_MS, MINUTE_MS, TF_MS, Bar, Point, Tf, bucket_open

__all__ = ["QQQ_SYMBOL", "MarketReader", "ReaderParams"]

QQQ_SYMBOL: Final = "QQQ"
"""纳指代理在 `bars_htf` 里的标的代号（规格 8.1）。"""
_BASE: Final[Tf] = "15m"
_PERP: Final[MarketKind] = "perp"
_VENUES: Final = frozenset(get_args(Venue))
_MARKETS: Final = frozenset(get_args(MarketKind))
_BASE_MINUTES: Final = TF_MS[_BASE] // MINUTE_MS
_ANY_COVERAGE: Final = 1 / _BASE_MINUTES
"""1m → 15m 时的覆盖门槛：桶里有一根就输出，残缺程度由 `coverage` 说明。"""
_HTF_MAX_ROWS: Final = 100_000
"""`Store.bars_htf` 只有「最近 N 根」一种读法：给一个覆盖全部保留期的上限，再按窗口过滤。"""
_PCT: Final = 100.0
_CACHED_DAYS: Final = 100
"""窗口跨的天数不超过它才按日分块；更长的整窗读一次，免得没有数据的年头也一天天去问库。"""

type _SeriesKey = tuple[Venue, MarketKind]


@dataclass(frozen=True, slots=True)
class ReaderParams:
    """读取器的参数。

    Attributes:
        own_min_coverage: 自有 1m 聚合条的覆盖门槛（结构规则 `bars.min_coverage`，与 P2 同一个）。
        basis_step_ms: 基差序列的抽样步长（`MarketRules.basis.series_step_min`，与 P1 同一套抽样）。
        stable_delay_ms: 稳定币市值在 UTC 日结束后多久才算可得。
    """

    own_min_coverage: float
    basis_step_ms: int
    stable_delay_ms: int

    def __post_init__(self) -> None:
        if not 0 < self.own_min_coverage <= 1:
            raise ValueError(f"own_min_coverage 必须在 (0, 1]: {self.own_min_coverage}")
        if self.basis_step_ms <= 0 or self.basis_step_ms % MINUTE_MS:
            raise ValueError(f"basis_step_ms 必须是整分钟: {self.basis_step_ms}")
        if self.stable_delay_ms < 0:
            raise ValueError(f"stable_delay_ms 不能为负: {self.stable_delay_ms}")


def _from_agg(bar: BarAgg) -> Bar:
    return Bar(
        open_ms=bar.open_ms, close_ms=bar.close_ms, open=bar.open, high=bar.high, low=bar.low,
        close=bar.close, vol_base=bar.vol_base, buy_base=bar.buy_base, sell_base=bar.sell_base,
        coverage=bar.minutes * MINUTE_MS / (bar.close_ms - bar.open_ms),
    )  # fmt: skip


def _total(values: Sequence[float | None]) -> float | None:
    """合计；缺一项就整体为 None，不拿部分之和冒充。"""
    present = [value for value in values if value is not None]
    return sum(present) if len(present) == len(values) else None


def _fold(open_ms: int, tf: Tf, bars: Sequence[Bar]) -> Bar:
    length = TF_MS[tf]
    return Bar(
        open_ms=open_ms, close_ms=open_ms + length, open=bars[0].open,
        high=max(b.high for b in bars), low=min(b.low for b in bars), close=bars[-1].close,
        vol_base=sum(b.vol_base for b in bars),
        buy_base=_total([b.buy_base for b in bars]), sell_base=_total([b.sell_base for b in bars]),
        coverage=min(1.0, sum(b.coverage for b in bars) * TF_MS[_BASE] / length),
    )  # fmt: skip


def _in_window(bars: Sequence[Bar], start_ms: int, end_ms: int) -> tuple[Bar, ...]:
    return tuple(bar for bar in bars if start_ms < bar.close_ms <= end_ms)


class MarketReader:
    """行情库上的序列读取器，绑定一个标的与一个「现在」。"""

    def __init__(
        self, store: Store, points: MetricsRepo, symbol: str, now_ms: int, params: ReaderParams,
        chain: ChainPoints | None = None,
    ) -> None:  # fmt: skip
        """
        Args:
            chain: 链上库的小时读数；None 表示没有接入，那几条序列恒为空。
        """
        self._store = store
        self._points = points
        self._symbol = symbol
        self._now_ms = now_ms
        self._params = params
        self._days: dict[tuple[_SeriesKey, int], tuple[Bar, ...]] = {}
        self._bounds: dict[_SeriesKey, tuple[int, int] | None] = {}
        self._htf: dict[tuple[_SeriesKey, str, Tf], tuple[Bar, ...]] = {}
        self._minutes: dict[tuple[str, int], tuple[Point, ...]] = {}
        self._chain = chain
        self._chain_series: Mapping[str, tuple[Point, ...]] | None = None

    @property
    def symbol(self) -> str:
        """标的 base 币种代号。"""
        return self._symbol

    # ------------------------------------------------------------ K 线
    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        """`close_ms ∈ (start_ms, end_ms]` 的已收盘条，按 `open_ms` 升序；没有为空。

        Raises:
            ValueError: 场所或市场不在行情库的名单里（调用方写错了名字，不是缺数据）。
        """
        if venue not in _VENUES or market not in _MARKETS:
            raise ValueError(f"未知的序列: {venue}/{market}")
        key = (cast(Venue, venue), cast(MarketKind, market))
        end = min(end_ms, self._now_ms)
        if start_ms >= end:
            return ()
        # 首桶的收盘在 start_ms 之后，但可能在它之前就开盘：从桶的开头读起才完整
        base = self._base_bars(key, bucket_open(start_ms, tf), end)
        if tf == _BASE:
            return _in_window(base, start_ms, end)
        own = tuple(
            _fold(open_ms, tf, tuple(chunk))
            for open_ms, chunk in groupby(base, key=lambda bar: bucket_open(bar.open_ms, tf))
            if open_ms + TF_MS[tf] <= end
        )
        venue_bars = _in_window(self._htf_bars(key, self._symbol, tf), start_ms, end)
        return self._prefer(_in_window(own, start_ms, end), venue_bars)

    def _prefer(self, own: tuple[Bar, ...], htf: tuple[Bar, ...]) -> tuple[Bar, ...]:
        """逐桶选：自有条够完整就用（带买卖量），否则用场所的高周期 K 线，最后才用残缺的自有条。"""
        if not htf:
            return own
        merged = {bar.open_ms: bar for bar in htf}
        need = self._params.own_min_coverage
        merged.update({b.open_ms: b for b in own if b.coverage >= need or b.open_ms not in merged})
        return tuple(merged[open_ms] for open_ms in sorted(merged))

    def _base_bars(self, key: _SeriesKey, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        """`open_ms ≥ start_ms`、收盘不晚于 `end_ms` 的 15m 条；按 UTC 日分块读库并缓存。"""
        if key not in self._bounds:
            self._bounds[key] = self._store.bar_1m_bounds(key[0], key[1], self._symbol)
        bounds = self._bounds[key]
        if bounds is None:
            return ()
        first_day = max(start_ms, bounds[0]) // DAY_MS
        last_day = min(end_ms, bounds[1]) // DAY_MS
        out: list[Bar] = []
        for day in range(first_day, last_day + 1):
            out.extend(b for b in self._day(key, day) if start_ms <= b.open_ms)
        return tuple(bar for bar in out if bar.close_ms <= end_ms)

    def _day(self, key: _SeriesKey, day: int) -> tuple[Bar, ...]:
        slot = (key, day)
        if slot not in self._days:
            start_ms = day * DAY_MS
            raw = self._store.bars_1m(key[0], key[1], self._symbol, start_ms, start_ms + DAY_MS)
            agg = aggregate_bars(raw, _BASE, until_ms=self._now_ms, min_coverage=_ANY_COVERAGE)
            self._days[slot] = tuple(_from_agg(bar) for bar in agg)
        return self._days[slot]

    def _htf_bars(self, key: _SeriesKey, symbol: str, tf: Tf) -> tuple[Bar, ...]:
        """场所的高周期 K 线（全部保留期），只含已收盘的。"""
        if tf == _BASE:
            return ()
        slot = (key, symbol, tf)
        if slot not in self._htf:
            interval = cast(HtfInterval, tf)
            rows = self._store.bars_htf(key[0], key[1], symbol, interval, _HTF_MAX_ROWS)
            length = TF_MS[tf]
            self._htf[slot] = tuple(
                Bar(r.open_ms, r.open_ms + length, r.open, r.high, r.low, r.close, r.vol_base,
                    None, None, 1.0)
                for r in rows if r.open_ms + length <= self._now_ms
            )  # fmt: skip
        return self._htf[slot]

    # ------------------------------------------------------------ 点序列
    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        """`avail_ms ∈ (start_ms, end_ms]` 的点，按 `(avail_ms, ts_ms)` 升序；没有为空。

        Raises:
            KeyError: 序列没有登记在 `quant.factors.metrics`。
        """
        name = metric_spec(metric).name
        venue = cast(Venue, metric.partition(":")[2])
        end = min(end_ms, self._now_ms)
        if start_ms >= end:
            return ()
        match name:
            case "oi_base":
                return self._by_day(metric, start_ms, end, partial(self._oi, venue))
            case "funding_8h_pct":
                rates = self._store.funding_snaps(venue, self._symbol, start_ms + 1, end + 1)
                return tuple(Point(s.ts_ms, s.ts_ms, s.rate_8h_pct, None) for s in rates)
            case "dvol":
                dvol = self._store.dvol_points(self._symbol, start_ms + 1, end + 1)
                return tuple(Point(p.ts_ms, p.ts_ms, p.value, None) for p in dvol)
            case "basis_pct":
                return self._basis(venue, start_ms, end)
            case "stable_cap_usd":
                return self._stable_caps(start_ms, end)
            case "liq_long_usd" | "liq_short_usd":
                return self._by_day(metric, start_ms, end, self._liquidations)
            case "qqq_px":
                bars = _in_window(self._htf_bars((venue, _PERP), QQQ_SYMBOL, "1h"), start_ms, end)
                return tuple(Point(b.open_ms, b.close_ms, b.close, None) for b in bars)
            case _ if metric in CHAIN_SERIES:
                return self._chain_points(metric, start_ms, end)
            case _:
                return self._points.points(metric, start_ms, end)

    def _chain_points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        """链上序列；第一次用到时整批读一次，同一轮里不再碰那份库。"""
        if self._chain is None:
            return ()
        if self._chain_series is None:
            self._chain_series = self._chain.load(self._symbol, self._now_ms)
        found = self._chain_series.get(metric, ())
        return tuple(point for point in found if start_ms < point.avail_ms <= end_ms)

    def _basis(self, venue: Venue, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        """标记价 ÷ 本所现货 − 1，%：两条 1m 收盘价按同一个抽样网格取点、按时刻对齐。"""
        lo, hi = start_ms - MINUTE_MS + 1, end_ms - MINUTE_MS + 1

        def closes(market: MarketKind) -> tuple[ClosePoint, ...]:
            step_ms = self._params.basis_step_ms
            return self._store.closes_sampled(venue, market, self._symbol, lo, hi, step_ms)

        spot = {point.ts_ms: point.price for point in closes("spot") if point.price > 0}
        return tuple(
            Point(p.ts_ms, p.ts_ms + MINUTE_MS, (p.price / spot[p.ts_ms] - 1) * _PCT, None)
            for p in closes("mark") if p.ts_ms in spot
        )  # fmt: skip

    def _stable_caps(self, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        lag_ms = DAY_MS + self._params.stable_delay_ms
        caps = self._store.stablecoin_caps(start_ms - lag_ms + 1, end_ms - lag_ms + 1)
        return tuple(Point(c.ts_ms, c.ts_ms + lag_ms, c.total_usd, None) for c in caps)

    # ------------------------------------------------------------ 分钟级的点，按日缓存
    def _by_day(
        self, metric: str, start_ms: int, end_ms: int,
        load: Callable[[int, int], Mapping[str, tuple[Point, ...]]],
    ) -> tuple[Point, ...]:  # fmt: skip
        """`avail_ms ∈ (start_ms, end_ms]` 的点，由各 UTC 日的块拼成；中间的整日不用逐点比。

        Args:
            load: 读一段，左开右闭同上，返回「序列名 → 点」；一次能带出几条序列的，一并存下。
        """
        first, last = start_ms // DAY_MS, (end_ms - 1) // DAY_MS
        if last - first > _CACHED_DAYS:
            return load(start_ms, end_ms).get(metric, ())
        out: list[Point] = []
        for day in range(first, last + 1):
            if (metric, day) not in self._minutes:
                for name, found in load(day * DAY_MS, (day + 1) * DAY_MS).items():
                    self._minutes.setdefault((name, day), found)
                self._minutes.setdefault((metric, day), ())
            points = self._minutes[(metric, day)]
            if first < day < last:
                out.extend(points)
            else:
                out.extend(p for p in points if start_ms < p.avail_ms <= end_ms)
        return tuple(out)

    def _oi(self, venue: Venue, start_ms: int, end_ms: int) -> Mapping[str, tuple[Point, ...]]:
        """一所的未平仓量。"""
        snaps = self._store.oi_snaps(venue, self._symbol, start_ms + 1, end_ms + 1)
        points = tuple(Point(s.ts_ms, s.ts_ms, s.oi_base, None) for s in snaps)
        return {f"oi_base:{venue}": points}

    def _liquidations(self, start_ms: int, end_ms: int) -> Mapping[str, tuple[Point, ...]]:
        """各所多空两侧，一次读齐。只含 `complete` 的分钟桶；真实的 0 照常给出（没有强平 ≠
        没有数据）。"""
        found: dict[str, list[Point]] = {}
        lo, hi = start_ms - MINUTE_MS + 1, end_ms - MINUTE_MS + 1
        for b in self._store.liq_buckets(self._symbol, lo, hi):
            if not b.complete:
                continue
            for side, value in (("long", b.long_usd), ("short", b.short_usd)):
                point = Point(b.open_ms, b.open_ms + MINUTE_MS, value, None)
                found.setdefault(f"liq_{side}_usd:{b.venue}", []).append(point)
        return {name: tuple(points) for name, points in found.items()}
