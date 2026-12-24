"""OKX REST 采集器（V5，USDT 本位永续）。端点依据见 README_rest.md。

能力：永续 1m K 线（不含主动买卖量）、OI（张数按面值折成币数量，含历史）、小时主动买卖量、资金费率、
标记价 / 指数价 / 最新价 / 现货价。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from common.clock import Clock
from market.collectors.cex import okx_parse_rest as op
from market.collectors.cex.common_rest import (
    RestBase,
    as_list,
    as_mapping,
    first_item,
    to_float,
    to_int,
)
from market.collectors.cex.oi_history_rest import OiQuery
from market.collectors.cex.options_rest import CexRestOptions
from market.domain import Bar1m, FundingSnap, MarketKind, OiSnap, PriceSnap, Venue
from market.domain_p6 import TakerHour
from market.ports_p5 import OI_PERIOD_MS, OiPeriod
from netkit import (
    DEFAULT_GROUP,
    ExchangeApiError,
    HttpClient,
    Params,
    ResponseFormatError,
    RetryableResponseError,
)

__all__ = ["OkxRestCollector"]

_CODE_OK: Final = "0"
_INST_SWAP: Final = "SWAP"
_BAR_1M: Final = "1m"
_P_CANDLES: Final = "/api/v5/market/history-candles"
_P_OI: Final = "/api/v5/public/open-interest"
_P_OI_HISTORY: Final = "/api/v5/rubik/stat/contracts/open-interest-history"
_OI_PERIOD: Final[Mapping[OiPeriod, str]] = MappingProxyType({"5m": "5m", "1h": "1H"})
_P_TAKER: Final = "/api/v5/rubik/stat/taker-volume-contract"
_UNIT_BASE: Final = "0"
"""主动买卖量的单位：0 = 币，1 = 张，2 = 美元。"""
_HOUR_MS: Final = 3_600_000
_P_FUNDING: Final = "/api/v5/public/funding-rate"
_P_MARK: Final = "/api/v5/public/mark-price"
_P_INDEX: Final = "/api/v5/market/index-tickers"
_P_TICKER: Final = "/api/v5/market/ticker"
_P_INSTRUMENTS: Final = "/api/v5/public/instruments"


class OkxRestCollector(RestBase):
    """1m K 线（perp）、OI 及其历史、小时主动买卖量、资金费率、价格六种能力协议。"""

    venue: Venue = "okx"
    kline_markets: frozenset[MarketKind] = frozenset({"perp"})

    def __init__(self, http: HttpClient, clock: Clock, options: CexRestOptions) -> None:
        super().__init__(http, clock, options)
        # 合约面值是合约规格：只在 OI 响应缺 `oiCcy` 时才查，查到后缓存。
        self._face_base: dict[str, float] = {}

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        self._require_market(market, self.kline_markets)
        page = self._opt.okx_candle_page

        async def fetch_window(lower: int, upper: int) -> list[Bar1m]:
            # after / before 都是开区间：返回 before < 开盘时刻 < after 的条，按时间降序。
            params: Params = {
                "instId": self._swap(symbol),
                "bar": _BAR_1M,
                "after": upper,
                "before": lower - 1,
                "limit": page,
            }
            return op.parse_candles_1m(await self._get(_P_CANDLES, params), symbol)

        return await self._paged_klines(market, symbol, (start_ms, end_ms), page, fetch_window)

    async def fetch_oi(self, symbol: str) -> OiSnap:
        inst_id = self._swap(symbol)
        item = first_item(
            await self._get(_P_OI, {"instType": _INST_SWAP, "instId": inst_id}), _P_OI
        )
        oi_base = op.parse_oi_base(item, None)
        if oi_base is None:
            oi_base = op.parse_oi_base(item, await self._face(inst_id))
        if oi_base is None:
            raise ResponseFormatError(f"{_P_OI}: {inst_id} 既没有 oiCcy 也没有 oi")
        oi_usd = to_float(item.get("oiUsd"))
        if oi_usd is None or oi_usd < 0:
            mark, _ = await self._price(
                _P_MARK, {"instType": _INST_SWAP, "instId": inst_id}, "markPx"
            )
            oi_usd = oi_base * mark
        ts_ms = to_int(item.get("ts"))
        snap = OiSnap(
            venue=self.venue,
            symbol=symbol,
            ts_ms=ts_ms if ts_ms is not None else self._clock.now_ms(),
            oi_base=oi_base,
            oi_usd=oi_usd,
        )
        self._log.debug("oi_fetched", symbol=symbol, oi_base=snap.oi_base, oi_usd=snap.oi_usd)
        return snap

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, period: OiPeriod
    ) -> list[OiSnap]:
        page, step_ms = self._opt.okx_oi_page, OI_PERIOD_MS[period]
        final_before_ms = self._clock.now_ms() - self._opt.okx_oi_settle_ms

        async def fetch_window(lower: int, upper: int) -> list[OiSnap]:
            # 行的 ts 是周期起点、值是周期末；begin / end 按周期起点、都是开区间。
            params: Params = {
                "instId": self._swap(symbol),
                "period": _OI_PERIOD[period],
                "begin": lower - step_ms - 1,
                "end": upper - step_ms,
                "limit": page,
            }
            rows = await self._get(_P_OI_HISTORY, params, cost=self._opt.okx_oi_cost)
            return op.parse_oi_history(rows, symbol, step_ms, final_before_ms)

        query = OiQuery(start_ms, end_ms, period, page)
        return await self._oi_history(symbol, query, fetch_window)

    async def fetch_taker_hours(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[TakerHour, ...]:
        """见 `market.ports_p6.TakerHourSource`。交易所的 1 小时档只留最近 1,440 条（60 天）。"""
        final_before_ms = self._clock.now_ms() - self._opt.okx_taker_settle_ms
        first_ms = -(-start_ms // _HOUR_MS) * _HOUR_MS
        span_ms = self._opt.okx_taker_page * _HOUR_MS
        found: dict[int, TakerHour] = {}
        for lower in range(first_ms, end_ms, span_ms):
            upper = min(lower + span_ms, end_ms)
            # begin / end 按周期起点、都是开区间
            params: Params = {
                "instId": self._swap(symbol),
                "period": _OI_PERIOD["1h"],
                "unit": _UNIT_BASE,
                "begin": lower - 1,
                "end": upper,
                "limit": self._opt.okx_taker_page,
            }
            rows = await self._get(_P_TAKER, params, cost=self._opt.okx_taker_cost)
            hours = op.parse_taker_hours(rows, symbol, final_before_ms)
            found.update({h.open_ms: h for h in hours if lower <= h.open_ms < upper})
        self._log.info(
            "taker_hours_fetched", symbol=symbol, start_ms=start_ms, end_ms=end_ms, hours=len(found)
        )
        return tuple(found[open_ms] for open_ms in sorted(found))

    async def fetch_funding(self, symbol: str) -> FundingSnap:
        rows = await self._get(_P_FUNDING, {"instId": self._swap(symbol)})
        return op.parse_funding(first_item(rows, _P_FUNDING), symbol)

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        swap, spot = self._swap(symbol), self._spot(symbol)
        mark, index, last, spot_last = await asyncio.gather(
            self._optional(
                "mark", self._price(_P_MARK, {"instType": _INST_SWAP, "instId": swap}, "markPx")
            ),
            self._optional("index", self._price(_P_INDEX, {"instId": spot}, "idxPx")),
            self._optional("perp_last", self._price(_P_TICKER, {"instId": swap}, "last")),
            self._optional("spot_last", self._price(_P_TICKER, {"instId": spot}, "last")),
        )
        self._require_any("价格", mark, index, last, spot_last)
        stamps = [part[1] for part in (mark, index, last, spot_last) if part is not None]
        return PriceSnap(
            venue=self.venue,
            symbol=symbol,
            ts_ms=max(stamps),
            mark_price=None if mark is None else mark[0],
            index_price=None if index is None else index[0],
            last_price=None if last is None else last[0],
            spot_price=None if spot_last is None else spot_last[0],
        )

    # ------------------------------------------------------------ 内部
    def _spot(self, symbol: str) -> str:
        return f"{symbol}-{self._opt.linear_quote}"

    def _swap(self, symbol: str) -> str:
        return f"{self._spot(symbol)}-SWAP"

    async def _price(self, path: str, params: Params, field: str) -> tuple[float, int]:
        return op.item_price(first_item(await self._get(path, params), path), field, path)

    async def _face(self, inst_id: str) -> float:
        cached = self._face_base.get(inst_id)
        if cached is not None:
            return cached
        rows = await self._get(_P_INSTRUMENTS, {"instType": _INST_SWAP, "instId": inst_id})
        face = op.contract_face_base(first_item(rows, _P_INSTRUMENTS))
        self._face_base = {**self._face_base, inst_id: face}
        self._log.info("contract_face_loaded", inst_id=inst_id, face_base=face)
        return face

    async def _get(self, path: str, params: Params, *, cost: float = 1.0) -> list[Any]:
        """GET 并拆开统一外壳 `{code, msg, data}`，返回 `data` 数组。"""
        body = as_mapping(
            await self._http.get_json(
                f"{self._opt.okx_url}{path}",
                params,
                group=DEFAULT_GROUP,
                cost=cost,
                check=self._check_retryable,
            ),
            path,
        )
        code = str(body.get("code"))
        if code != _CODE_OK:
            message = f"{path} 业务错误 {code}: {body.get('msg', '')}"
            raise ExchangeApiError(message, path=path, code=code)
        return as_list(body.get("data"), f"{path} data")

    def _check_retryable(self, body: Any) -> None:
        if isinstance(body, dict) and str(body.get("code")) in self._opt.okx_retryable_codes:
            raise RetryableResponseError(f"业务限流 {body.get('code')}")
