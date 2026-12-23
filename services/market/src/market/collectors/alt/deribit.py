"""Deribit 采集器：期权链快照与 DVOL 指数（公开只读，HTTP GET 形式的 JSON-RPC）。

官方文档（docs.deribit.com，2026-12 核实）：
- `public/get_book_summary_by_currency?currency=BTC&kind=option`：一次返回该币种全部期权的
  汇总行。`open_interest` 单位是**标的币数量**（期权与正向合约为 base currency；且按文档
  有 8 小时延迟）；`mark_iv` 是年化**百分数**；`underlying_price` 是该交割日用于算 IV 的
  期货 / 合成远期价；`estimated_delivery_price` 即指数价。
- `public/get_instruments?currency=BTC&kind=option&expired=false`：合约静态信息
  （`expiration_timestamp`、`strike`、`option_type`、`contract_size`）。该方法限流更严
  （持续 1 次 / 秒），文档明确不建议定时轮询 → 这里缓存，只在汇总里出现缓存没有的合约时重拉。
- `public/get_volatility_index_data?currency=BTC&start_timestamp&end_timestamp&resolution=60`：
  DVOL K 线 `[ts_ms, open, high, low, close]`，值是年化百分数。
- 同一接口 `resolution=1D` 给出 DVOL **日线历史**（文档列出的取值：1、60、3600、43200、1D；
  2026-12-23 实测）：K 线开盘时刻对齐 UTC 00:00、按时间升序，最后一根是当天还没收盘的；
  单次最多返回 1000 根（取最靠后的），更早的要用响应里的 `continuation` 作为下一次请求的
  `end_timestamp` 往回翻，没有更多时为 null。一年日线一次请求就能取全。
- 合约名 `BTC-DMMMYY-STRIKE-C|P`；`currency=BTC` 下全是币本位（reversed）期权：
  权利金以 BTC 计价并以 BTC 结算，合约乘数 1 BTC，交割在交割日 08:00 UTC。
  USDC 本位的正向期权（`BTC_USDC-…`）挂在 `currency=USDC` 下，P1 不采。
- 限流：未鉴权的公开请求按 IP 限流，文档没有给出具体数值；超限返回 10028 `too_many_requests`。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final, TypeGuard

from common.clock import Clock
from common.logging import get_logger
from market.collectors.alt import deribit_parse as dp
from market.collectors.alt.parsing import as_list, as_mapping, check_symbol, positive
from market.domain import DvolPoint, OptionChain, SourceHealth, Venue
from netkit import HttpClient, Params, ResponseFormatError

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_DVOL_LOOKBACK_MS",
    "GROUP_INSTRUMENTS",
    "GROUP_PUBLIC",
    "INSTRUMENTS_MAX_RPS",
    "DeribitCollector",
]

_log = get_logger(__name__).bind(venue="deribit")

DEFAULT_BASE_URL: Final = "https://www.deribit.com"
GROUP_PUBLIC: Final = "public"
GROUP_INSTRUMENTS: Final = "instruments"
# 官方文档：public/get_instruments 的持续速率上限是 1 次 / 秒。
INSTRUMENTS_MAX_RPS: Final = 1.0
# DVOL 取最近这段时间内的 1 分钟 K 线，用最新一根的收盘值。
DEFAULT_DVOL_LOOKBACK_MS: Final = 600_000
_API: Final = "/api/v2/public"
_P_SUMMARY: Final = f"{_API}/get_book_summary_by_currency"
_P_INSTRUMENTS: Final = f"{_API}/get_instruments"
_P_DVOL: Final = f"{_API}/get_volatility_index_data"
_KIND_OPTION: Final = "option"
_DVOL_RESOLUTION_S: Final = "60"
_DVOL_RESOLUTION_DAILY: Final = "1D"
_DAY_MS: Final = 86_400_000
# 单页最多 1000 根（实测）；8 页约 21 年的日线，远超需要，只为防止服务端反复给出翻页游标。
_DVOL_HISTORY_MAX_PAGES: Final = 8
_CANDLE_FIELDS: Final = 5
_CANDLE_CLOSE: Final = 4

_Specs = Mapping[str, dp.InstrumentSpec]


class DeribitCollector:
    """`market.ports.OptionsCollector` 的实现。"""

    def __init__(
        self,
        http: HttpClient,
        clock: Clock,
        *,
        base_url: str = DEFAULT_BASE_URL,
        dvol_lookback_ms: int = DEFAULT_DVOL_LOOKBACK_MS,
    ) -> None:
        if dvol_lookback_ms <= 0:
            raise ValueError(f"dvol_lookback_ms 必须为正: {dvol_lookback_ms}")
        self._http = http
        self._clock = clock
        self._base = base_url.rstrip("/")
        self._dvol_lookback_ms = dvol_lookback_ms
        self._specs: Mapping[str, _Specs] = MappingProxyType({})

    @property
    def venue(self) -> Venue:
        return "deribit"

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch_chain(self, symbol: str) -> OptionChain:
        """全部未到期期权的一次快照（一次汇总请求；合约信息走缓存）。

        Raises:
            ValueError: `symbol` 不是合法的 base 币种代号。
            HttpStatusError: 币种不存在等 4xx（Deribit 对参数错误返回 400）。
            ExchangeApiError: HTTP 成功但 JSON-RPC 返回错误。
            ResponseFormatError: 结构与文档不符、没有指数价，或没有任何合约能配上合约信息。
            netkit.CollectorError: 其余网络 / 限流失败。
        """
        sym = check_symbol(symbol)
        cached = self._specs.get(sym)
        if cached is None:
            rows, specs = await asyncio.gather(self._summary(sym), self._instruments(sym))
        else:
            rows, specs = await self._summary(sym), cached
            if _has_unknown(rows, specs):
                specs = await self._instruments(sym)
        now_ms = self._clock.now_ms()
        index_price = dp.parse_index_price(rows)
        built = dp.build_quotes(rows, specs, now_ms)
        self._log_chain(sym, len(rows), built, index_price)
        if not built.quotes:
            raise ResponseFormatError(
                f"{_P_SUMMARY}: {len(rows)} 行里没有任何未到期合约能配上合约信息"
                f"（合约信息 {len(specs)} 条，未知 {len(built.unknown)}，已到期 {built.expired}）"
            )
        return OptionChain(
            venue="deribit", symbol=sym, ts_ms=now_ms, index_price=index_price, quotes=built.quotes
        )

    async def fetch_dvol(self, symbol: str) -> DvolPoint:
        """最新的 DVOL 指数值（最近一根 1 分钟 K 线的收盘值，年化百分数）。

        Raises:
            ValueError: `symbol` 不是合法的 base 币种代号。
            ResponseFormatError: 窗口内没有有效的 K 线。
            netkit.CollectorError: 其余失败，同 `fetch_chain`。
        """
        sym = check_symbol(symbol)
        now_ms = self._clock.now_ms()
        params: Params = {
            "currency": sym,
            "start_timestamp": now_ms - self._dvol_lookback_ms,
            "end_timestamp": now_ms,
            "resolution": _DVOL_RESOLUTION_S,
        }
        point = dp.parse_dvol(await self._get(_P_DVOL, params, GROUP_PUBLIC), sym)
        _log.info(
            "dvol_fetched",
            symbol=sym,
            value=point.value,
            ts_ms=point.ts_ms,
            age_ms=now_ms - point.ts_ms,
        )
        return point

    async def fetch_dvol_history(self, symbol: str, start_ms: int, end_ms: int) -> list[DvolPoint]:
        """DVOL 日线收盘值的历史序列（`market.ports.DvolHistorySource`），升序、无重复。

        每个点的 `ts_ms` 是那根日线的**收盘时刻**（次日 00:00 UTC），返回收盘时刻落在
        `[start_ms, end_ms)` 且不晚于当前时刻的点——还在走的当天那根不返回。这样任何时刻
        用到的点都不含它之后才知道的值（开盘时刻打点会提前一整天看到当日收盘）。

        Raises:
            ValueError: `symbol` 不是合法的 base 币种代号。
            ResponseFormatError: 响应结构与文档不符。
            netkit.CollectorError: 其余失败，同 `fetch_chain`。
        """
        sym = check_symbol(symbol)
        now_ms = self._clock.now_ms()
        first_ms, last_ms = start_ms - _DAY_MS, min(end_ms, now_ms)
        if start_ms >= end_ms or first_ms >= last_ms:
            return []
        closes, pages = await self._dvol_daily(sym, first_ms, last_ms)
        points = [
            DvolPoint(symbol=sym, ts_ms=open_ms + _DAY_MS, value=close)
            for open_ms, close in sorted(closes.items())
            if start_ms <= open_ms + _DAY_MS < end_ms and open_ms + _DAY_MS <= now_ms
        ]
        _log.info(
            "dvol_history_fetched",
            symbol=sym,
            start_ms=start_ms,
            end_ms=end_ms,
            pages=pages,
            candles=len(closes),
            points=len(points),
            first_ts_ms=points[0].ts_ms if points else None,
            last_ts_ms=points[-1].ts_ms if points else None,
        )
        return points

    # ------------------------------------------------------------ 内部
    async def _dvol_daily(
        self, symbol: str, first_ms: int, last_ms: int
    ) -> tuple[Mapping[int, float], int]:
        """沿 `continuation` 往回翻页，取 `[first_ms, last_ms]` 的日线：开盘时刻 → 收盘值。"""
        closes: Mapping[int, float] = MappingProxyType({})
        cursor = last_ms
        for page in range(1, _DVOL_HISTORY_MAX_PAGES + 1):
            params: Params = {
                "currency": symbol,
                "start_timestamp": first_ms,
                "end_timestamp": cursor,
                "resolution": _DVOL_RESOLUTION_DAILY,
            }
            result = as_mapping(await self._get(_P_DVOL, params, GROUP_PUBLIC), _P_DVOL)
            closes = MappingProxyType({**closes, **_daily_closes(result.get("data"))})
            older = result.get("continuation")
            if not _is_ms(older) or not first_ms < older < cursor:
                return closes, page
            cursor = older
        _log.warning(
            "dvol_history_truncated", symbol=symbol, pages=_DVOL_HISTORY_MAX_PAGES, cursor=cursor
        )
        return closes, _DVOL_HISTORY_MAX_PAGES

    async def _summary(self, symbol: str) -> list[Any]:
        params: Params = {"currency": symbol, "kind": _KIND_OPTION}
        return as_list(await self._get(_P_SUMMARY, params, GROUP_PUBLIC), _P_SUMMARY)

    async def _instruments(self, symbol: str) -> _Specs:
        """拉取合约信息并整体替换该标的的缓存。"""
        params: Params = {"currency": symbol, "kind": _KIND_OPTION, "expired": "false"}
        result = await self._get(_P_INSTRUMENTS, params, GROUP_INSTRUMENTS)
        specs = MappingProxyType(dict(dp.parse_instruments(result, symbol)))
        self._specs = MappingProxyType({**self._specs, symbol: specs})
        _log.info("instruments_refreshed", symbol=symbol, instruments=len(specs))
        return specs

    async def _get(self, path: str, params: Params, group: str) -> Any:
        body = await self._http.get_json(
            f"{self._base}{path}", params, group=group, check=dp.check_throttle
        )
        return dp.unwrap_result(body, path)

    def _log_chain(self, symbol: str, rows: int, built: dp.ChainRows, index_price: float) -> None:
        emit = _log.warning if built.unknown or built.skipped else _log.info
        emit(
            "option_chain_fetched",
            symbol=symbol,
            rows=rows,
            quotes=len(built.quotes),
            expiries=len({quote.expiry_ms for quote in built.quotes}),
            oi_base=round(sum(quote.oi_base for quote in built.quotes), 1),
            index_price=index_price,
            unknown=len(built.unknown),
            skipped=built.skipped,
            expired=built.expired,
        )


def _has_unknown(rows: list[Any], specs: _Specs) -> bool:
    """汇总里是否有缓存不认识的合约（新挂牌）→ 需要重拉合约信息。"""
    return any(
        isinstance(row, dict)
        and isinstance(row.get("instrument_name"), str)
        and row["instrument_name"] not in specs
        for row in rows
    )


def _is_ms(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _daily_closes(data: object) -> Mapping[int, float]:
    """`[ts_ms, open, high, low, close]` 数组 → 开盘时刻到收盘值；结构不对的 K 线跳过。"""
    closes: dict[int, float] = {}
    for candle in as_list(data, f"{_P_DVOL}.data"):
        if not isinstance(candle, list) or len(candle) < _CANDLE_FIELDS:
            continue
        open_ms, close = candle[0], positive(candle[_CANDLE_CLOSE])
        if _is_ms(open_ms) and close is not None:
            closes[open_ms] = close
    return closes
