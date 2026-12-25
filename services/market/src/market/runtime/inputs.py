"""从 `Store` 按约定窗口取数，打包成各计算器的输入（窗口口径见 `market.calc` 的包文档）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, cast

from common.logging import get_logger
from contract import (
    FUNDING_VENUES,
    OI_VENUES,
    SPOT_VENUES,
    FundingVenue,
    OiVenue,
    OptionsBlock,
    SpotVenue,
)
from market.calc.types import (
    BasisInputs,
    FlowInputs,
    FundingInputs,
    MacroInputs,
    MarketInputs,
    OiInputs,
    SpotInputs,
    StructureInputs,
)
from market.domain import (
    OI_VENUE_NAMES,
    BarHtf,
    BookSnap,
    HtfInterval,
    LastPrice,
    PriceSnap,
    SourceHealth,
    Venue,
)
from market.domain_p6 import TakerHour
from market.ports import Store
from market.ports_p6 import TakerHourStore
from market.rules import MarketRules
from market.runtime.barcache import BarCache
from market.runtime.tuning import (
    DAY_MS,
    HOUR_MS,
    HTF_MS,
    MINUTE_MS,
    PRIMARY_VENUE,
    floor_minute,
)

__all__ = ["Reader", "flow_inputs", "structure_start_ms"]

_log = get_logger(__name__)

_BASIS_VENUES: Final[tuple[Venue, ...]] = ("binance", "bybit", "okx")
_OI_DOMAIN_VENUES: Final[dict[str, Venue]] = {
    contract: domain for domain, contract in OI_VENUE_NAMES.items()
}
_FLOW_SPOT_VENUE: Final[SpotVenue] = "binance"
_FLOW_PERP_VENUE: Final[OiVenue] = "binance_usdm"
_H4: Final = 4 * HOUR_MS
_H24: Final = 24 * HOUR_MS
_H25: Final = 25 * HOUR_MS
_H72: Final = 72 * HOUR_MS
_WEEK_DAYS: Final = 7
_EPOCH_WEEKDAY_OFFSET: Final = 3  # 1970-01-01 是周四
_MONTHS: Final = 12
_PRICE_24H_SLACK_MS: Final = 5 * MINUTE_MS


def _months_back(ts_ms: int, months: int) -> int:
    """`ts_ms` 所在月份往前数 `months` 个月的月初（UTC）。"""
    moment = datetime.fromtimestamp(ts_ms / 1000, tz=UTC)
    index = moment.year * _MONTHS + (moment.month - 1) - months
    first = datetime(index // _MONTHS, index % _MONTHS + 1, 1, tzinfo=UTC)
    return int(first.timestamp()) * 1000


def structure_start_ms(now_ms: int, rules: MarketRules) -> int:
    """结构块要读的最早时刻：日 / 周 / 月各自「当前周期起点 − 裸 POC 回看周期数」里最早的。"""
    day = now_ms // DAY_MS
    day_start = (day - rules.vp.day.naked_lookback) * DAY_MS
    monday = day - (day + _EPOCH_WEEKDAY_OFFSET) % _WEEK_DAYS
    week_start = (monday - rules.vp.week.naked_lookback * _WEEK_DAYS) * DAY_MS
    month_start = _months_back(now_ms, rules.vp.month.naked_lookback)
    return min(day_start, week_start, month_start)


def flow_inputs(spot: Sequence[SpotInputs], oi: Sequence[OiInputs]) -> FlowInputs:
    """同窗口净流的输入：直接用本轮已读出的币安现货与 U 本位永续 1m 条，不再读一遍库。"""
    return FlowInputs(
        spot_bars=next((item.bars for item in spot if item.venue == _FLOW_SPOT_VENUE), ()),
        perp_bars=next((item.bars for item in oi if item.venue == _FLOW_PERP_VENUE), ()),
    )


def _contiguous_tail(bars: Sequence[BarHtf], period_ms: int) -> tuple[BarHtf, ...]:
    """末尾连续（相邻两根开盘时刻恰好相差一个周期）的那一段，升序。"""
    start = len(bars) - 1
    while start > 0 and bars[start].open_ms - bars[start - 1].open_ms == period_ms:
        start -= 1
    return tuple(bars[start:])


def _has_price(snap: PriceSnap) -> bool:
    return snap.last_price is not None or snap.mark_price is not None


@dataclass(frozen=True, slots=True)
class Reader:
    """一轮计算的取数器（同步；在计算线程里用）。

    Attributes:
        fresh_ms: 「最新快照」的有效期：超过它的价格快照视为缺失，不拿旧价冒充现价。
        htf_atr_factor: 1h / 4h K 线读取根数 = `atr_period` × 该倍数。
        book_prev_gap_ms: 上一份订单簿与最新一份最多相隔多久，才用于判断挂单墙 stable / new。
        pair_skew_ms: Coinbase 溢价两条腿的快照时刻最多相差多久。
    """

    store: Store
    rules: MarketRules
    symbol: str
    now_ms: int
    fresh_ms: int
    htf_atr_factor: int
    book_prev_gap_ms: int
    pair_skew_ms: int
    bars: BarCache

    @property
    def _end_ms(self) -> int:
        # 交易所时间戳可能比本机时钟略快：右端点放宽一分钟
        return self.now_ms + MINUTE_MS

    def latest_prices(self, venue: Venue) -> PriceSnap | None:
        """该场所有效期内最新的价格快照。"""
        snaps = self.store.price_snaps(
            venue, self.symbol, self.now_ms - self.fresh_ms, self._end_ms
        )
        return snaps[-1] if snaps else None

    def price(self, live: LastPrice | None) -> float | None:
        """现价：实时价流（有效期内）优先，否则用主场所快照的最新价 / 标记价。"""
        if live is not None and self.now_ms - live.ts_ms <= self.fresh_ms:
            return live.price
        snap = self.latest_prices(PRIMARY_VENUE)
        if snap is None:
            return None
        return snap.last_price if snap.last_price is not None else snap.mark_price

    def _price_24h_ago(self) -> float | None:
        start_ms = floor_minute(self.now_ms - _H24)
        bars = self.store.bars_1m(
            PRIMARY_VENUE, "perp", self.symbol, start_ms, start_ms + _PRICE_24H_SLACK_MS
        )
        return bars[0].close if bars else None

    def _spot_pair(self) -> tuple[float | None, float | None]:
        """（币安, Coinbase）现货价。两份快照时刻相差超过 `pair_skew_ms` 时 Coinbase 记为缺失：

        溢价只有万分之几，拿相隔一两分钟的两个价格相减得到的是价格漂移，不是溢价。
        """
        binance, coinbase = self.latest_prices("binance"), self.latest_prices("coinbase")
        ours = None if binance is None else binance.spot_price
        if binance is None or coinbase is None:
            return ours, None
        skew_ms = abs(binance.ts_ms - coinbase.ts_ms)
        if skew_ms > self.pair_skew_ms:
            _log.warning("premium_legs_out_of_sync", skew_ms=skew_ms, max_ms=self.pair_skew_ms)
            return ours, None
        return ours, coinbase.spot_price

    def _htf(self, interval: HtfInterval, limit: int) -> tuple[BarHtf, ...]:
        """主场所永续已收盘的高周期 K 线：必须一直连续到「最新一根已收盘的」，否则为空。

        最新一根的下一根在 `open_ms + 2×周期` 收盘；过了那一刻再加 `fresh_ms` 的宽限还没
        拉到新的一根，说明采集断了——旧 K 线算出的 ATR / MA 不许当作当前值。
        """
        bars = self.store.bars_htf(PRIMARY_VENUE, "perp", self.symbol, interval, limit)
        if not bars:
            return ()
        period_ms = HTF_MS[interval]
        overdue_ms = self.now_ms - (bars[-1].open_ms + 2 * period_ms)
        if overdue_ms > self.fresh_ms:
            _log.warning("htf_bars_stale", interval=interval, latest_open_ms=bars[-1].open_ms,
                         overdue_ms=overdue_ms)  # fmt: skip
            return ()
        tail = _contiguous_tail(bars, period_ms)
        if len(tail) < len(bars):
            _log.warning("htf_bars_gap", interval=interval, usable=len(tail), read=len(bars))
        return tail

    def _books(self, venue: Venue) -> tuple[BookSnap | None, BookSnap | None]:
        """（最新订单簿, 上一轮订单簿）。最新一份超过 `fresh_ms` 即两者都为 None；

        上一份必须与最新一份相邻（相隔不超过 `book_prev_gap_ms`）才算「上一轮」。
        """
        books = self.store.latest_books(venue, "spot", self.symbol, 2)
        if not books:
            return None, None
        age_ms = self.now_ms - books[0].ts_ms
        if age_ms > self.fresh_ms:
            _log.warning("book_stale", venue=venue, age_ms=age_ms, fresh_ms=self.fresh_ms)
            return None, None
        if len(books) < 2 or books[0].ts_ms - books[1].ts_ms > self.book_prev_gap_ms:
            return books[0], None
        return books[0], books[1]

    def market(
        self, price: float | None, options: OptionsBlock | None, health: Sequence[SourceHealth]
    ) -> MarketInputs:
        kpi = self.rules.kpi
        atr_limit = kpi.atr_period * self.htf_atr_factor
        spot_binance, spot_coinbase = self._spot_pair()
        return MarketInputs(
            symbol=self.symbol,
            price=price,
            price_24h_ago=self._price_24h_ago(),
            bars_1h=self._htf("1h", atr_limit),
            bars_4h=self._htf("4h", atr_limit),
            bars_1d=self._htf("1d", kpi.ma_period),
            spot_binance=spot_binance,
            spot_coinbase=spot_coinbase,
            options=options,
            health=tuple(health),
        )

    def funding(self) -> tuple[FundingInputs, ...]:
        tolerance_ms = self.tolerance_ms
        long_start, short_start = (
            self.now_ms - _H24 - tolerance_ms,
            self.now_ms - _H4 - tolerance_ms,
        )
        return tuple(
            FundingInputs(
                venue=cast("FundingVenue", venue),
                funding=self.store.funding_snaps(venue, self.symbol, long_start, self._end_ms),
                oi=self.store.oi_snaps(venue, self.symbol, short_start, self._end_ms),
                prices=self._funding_prices(venue, short_start),
            )
            # 契约里的费率场所名与领域场所名一致
            for venue in cast("tuple[Venue, ...]", FUNDING_VENUES)
        )

    def _funding_prices(self, venue: Venue, start_ms: int) -> tuple[PriceSnap, ...]:
        """近 4 小时的价格快照；4 小时前那一刻没有的，用本所永续 1 分钟条的收盘价补上。

        快照只能现场采，停机期间的补不回来；K 线会回补，所以停过机之后靠它算 4 小时涨跌。
        """
        snaps = self.store.price_snaps(venue, self.symbol, start_ms, self._end_ms)
        until_ms = self.now_ms - _H4 + self.tolerance_ms
        if any(s.ts_ms <= until_ms and _has_price(s) for s in snaps):
            return snaps
        bars = self.store.bars_1m(venue, "perp", self.symbol, start_ms - MINUTE_MS, until_ms)
        closes = tuple(
            PriceSnap(venue, self.symbol, bar.open_ms + MINUTE_MS, last_price=bar.close)
            for bar in bars
        )
        _log.debug("funding_price_from_bars", venue=venue, bars=len(closes), until_ms=until_ms)
        return tuple(sorted((*closes, *snaps), key=lambda snap: snap.ts_ms))

    @property
    def tolerance_ms(self) -> int:
        """取「N 小时前」快照的容差（费率规则里的 `lookback_tolerance_min`，OI 共用）。"""
        return int(self.rules.funding.lookback_tolerance_min * MINUTE_MS)

    def oi(self) -> tuple[OiInputs, ...]:
        start_ms = self.now_ms - _H25
        out: list[OiInputs] = []
        for contract_venue in OI_VENUES:
            domain_venue = _OI_DOMAIN_VENUES.get(contract_venue)
            if domain_venue is None:  # "total" 由计算器合计
                continue
            out.append(
                OiInputs(
                    venue=cast("OiVenue", contract_venue),
                    snaps=self.store.oi_snaps(domain_venue, self.symbol, start_ms, self._end_ms),
                    bars=self.store.bars_1m(
                        domain_venue, "perp", self.symbol, start_ms, self._end_ms
                    ),
                    taker_hours=self._taker_hours(domain_venue, start_ms),
                )
            )
        return tuple(out)

    def _taker_hours(self, venue: Venue, start_ms: int) -> tuple[TakerHour, ...]:
        """交易所公布的小时主动买卖量；没有公布的场所为空。"""
        if not isinstance(self.store, TakerHourStore):
            return ()
        return self.store.taker_hours(venue, "perp", self.symbol, start_ms, self._end_ms)

    def spot(self) -> tuple[SpotInputs, ...]:
        flow_start = self.now_ms - (self.rules.spot.base_long_days + 1) * DAY_MS
        out: list[SpotInputs] = []
        for venue in SPOT_VENUES:
            domain_venue = cast("Venue", venue)
            book, prev_book = self._books(domain_venue)
            out.append(
                SpotInputs(
                    venue=cast("SpotVenue", venue),
                    bars=self.store.bars_1m(
                        domain_venue, "spot", self.symbol, self.now_ms - _H72, self._end_ms
                    ),
                    flow_hours=self.store.flow_hours(
                        domain_venue, "spot", self.symbol, flow_start, self._end_ms
                    ),
                    book=book,
                    prev_book=prev_book,
                )
            )
        return tuple(out)

    def basis(self) -> BasisInputs:
        rules = self.rules.basis
        primary = cast("Venue", rules.primary_venue)
        start_ms = self.now_ms - rules.stats_days * DAY_MS
        step_ms = rules.series_step_min * MINUTE_MS
        prices = {venue: self.latest_prices(venue) for venue in _BASIS_VENUES}
        return BasisInputs(
            prices={venue: snap for venue, snap in prices.items() if snap is not None},
            # 历史基差与当前值同口径：永续一侧用**标记价** K 线的收盘价，不是成交价 K 线
            perp_closes=self.store.closes_sampled(
                primary, "mark", self.symbol, start_ms, self._end_ms, step_ms
            ),
            spot_closes=self.store.closes_sampled(
                primary, "spot", self.symbol, start_ms, self._end_ms, step_ms
            ),
        )

    def structure(self, price: float | None) -> StructureInputs:
        start_ms = structure_start_ms(self.now_ms, self.rules)
        by_venue = {
            venue: self.bars.window(
                cast("Venue", venue), "perp", self.symbol, start_ms, self._end_ms
            )
            for venue in self.rules.vp.venues
        }
        return StructureInputs(
            price=price, bars_by_venue={v: bars for v, bars in by_venue.items() if bars}
        )

    def macro(self, error: str | None) -> MacroInputs:
        """稳定币市值序列；本轮采集失败时不拿库里的旧值冒充，如实给出原因。"""
        if error is not None:
            return MacroInputs(stablecoin_caps=(), stablecoin_error=error)
        caps = self.store.stablecoin_caps(0, self._end_ms)
        return MacroInputs(
            stablecoin_caps=caps, stablecoin_error=None if caps else "尚未取到稳定币市值"
        )
