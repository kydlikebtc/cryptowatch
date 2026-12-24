"""OKX 采集器：V5 公开只读行情（public / market / rubik）。端点依据见 README.md。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from squeeze.collectors import okx_parse as op
from squeeze.collectors.config import CollectorSettings
from squeeze.collectors.deep import ErrorLog, collect_parts, describe, guarded, scan_symbols
from squeeze.collectors.errors import CollectorError, ExchangeApiError, RetryableResponseError
from squeeze.collectors.http import HttpClient, Params
from squeeze.collectors.parsing import as_list, as_mapping, sorted_klines
from squeeze.domain import DeepRow, Kline, MarketRow, OiPoint, ScanLoad, SourceHealth

__all__ = ["GROUP_PUBLIC", "GROUP_RUBIK", "OkxCollector"]

_log = get_logger(__name__).bind(exchange="okx")

GROUP_PUBLIC: Final = "public"
GROUP_RUBIK: Final = "rubik"

_CODE_OK: Final = "0"
_INST_SWAP: Final = "SWAP"
_INST_SPOT: Final = "SPOT"
_FUNDING_ALL: Final = "ANY"
_BAR_1D_UTC: Final = "1Dutc"
_BAR_4H: Final = "4H"
_BAR_15M: Final = "15m"
_M15_MS: Final = 900_000
_TAKER_UNIT_USD: Final = "2"
# 主动买卖量多取几行：最新一行是进行中的周期，要往回找已走完的。
_TAKER_ROWS: Final = 3
_RATIO_ROWS: Final = 1
_PAGE_SLACK: Final = 2
# 每轮的固定请求：全市场 5 个、现货清单 1 个、深扫共用 2 个；每个合约：K 线 2 个、rubik 统计 4 个。
_SHARED_REQUESTS: Final = 8
_PUBLIC_PARTS: Final = 2
_RUBIK_PARTS: Final = 4
_RUBIK = "/api/v5/rubik/stat"
_P_OI_HIST: Final = f"{_RUBIK}/contracts/open-interest-history"
_P_TOP_POS: Final = f"{_RUBIK}/contracts/long-short-position-ratio-contract-top-trader"
_P_GLB_ACCT: Final = f"{_RUBIK}/contracts/long-short-account-ratio-contract"
_P_TAKER: Final = f"{_RUBIK}/taker-volume-contract"


@dataclass(frozen=True, slots=True)
class _Shared:
    """一批深扫共用、只拉一次的数据；拉取失败为 None。"""

    oi_usd: Mapping[str, float] | None
    funding: Mapping[str, op.FundingMeta] | None


class OkxCollector:
    """`ExchangeCollector` 的 OKX 实现。"""

    name: str = "okx"

    def __init__(self, http: HttpClient, settings: CollectorSettings, clock: Clock) -> None:
        self._http = http
        self._settings = settings
        self._clock = clock
        self._errors = ErrorLog(limit=settings.error_log_limit)

    # ------------------------------------------------------------ 协议方法
    async def fetch_universe(self) -> list[MarketRow]:
        s = self._settings
        instruments, tickers = await asyncio.gather(
            self._get("/api/v5/public/instruments", {"instType": _INST_SWAP}),
            self._get("/api/v5/market/tickers", {"instType": _INST_SWAP}),
        )
        funding, marks, indexes = await asyncio.gather(
            self._optional("universe", "/api/v5/public/funding-rate", {"instId": _FUNDING_ALL}),
            self._optional("universe", "/api/v5/public/mark-price", {"instType": _INST_SWAP}),
            self._optional("universe", "/api/v5/market/index-tickers", {"quoteCcy": s.quote_ccy}),
        )
        swaps = op.parse_swaps(
            instruments,
            op.SwapFilter(s.quote_ccy, s.okx_inst_categories, s.sym_multiplier_prefixes),
        )
        rows = op.build_market_rows(
            swaps,
            tickers,
            op.parse_funding(funding or []),
            op.parse_mark_prices(marks or []),
            op.parse_index_prices(indexes or []),
        )
        _log.info(
            "universe_fetched",
            listed=len(swaps),
            rows=len(rows),
            skipped=len(swaps) - len(rows),
            has_funding=funding is not None,
            has_mark=marks is not None,
            has_index=indexes is not None,
        )
        return rows

    async def fetch_spot_bases(self) -> frozenset[str]:
        s = self._settings
        rows = await self._get("/api/v5/public/instruments", {"instType": _INST_SPOT})
        bases = op.parse_spot_bases(rows, s.quote_ccy, s.sym_multiplier_prefixes)
        _log.info("spot_bases_fetched", count=len(bases))
        return bases

    async def fetch_deep(self, inst_ids: Sequence[str]) -> list[DeepRow]:
        if not inst_ids:
            return []
        shared = await self._fetch_shared()

        async def scan_one(inst_id: str) -> tuple[DeepRow | None, Mapping[str, CollectorError]]:
            return await self._deep_one(inst_id, shared)

        return await scan_symbols(
            inst_ids,
            scan_one,
            exchange=self.name,
            concurrency=self._settings.deep_concurrency,
            errors=self._errors,
            log=_log,
        )

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        if start_ms >= end_ms:
            return []
        page = self._settings.okx_candles_page
        max_pages = -(-(end_ms - start_ms) // (_M15_MS * page)) + _PAGE_SLACK
        collected: list[Kline] = []
        cursor, pages = end_ms, 0
        while pages < max_pages:
            # history-candles 的 after：返回开盘时刻早于它的记录，按时间降序。
            params: Params = {"instId": inst_id, "bar": _BAR_15M, "after": cursor, "limit": page}
            rows = await self._get("/api/v5/market/history-candles", params)
            pages += 1
            collected.extend(op.parse_candles(rows))
            oldest = op.oldest_ts(rows)
            if oldest is None or oldest <= start_ms or len(rows) < page:
                break
            cursor = oldest
        klines = [k for k in sorted_klines(collected) if start_ms <= k.open_ms < end_ms]
        _log.debug("klines_15m_fetched", inst_id=inst_id, pages=pages, bars=len(klines))
        return klines

    def health(self) -> SourceHealth:
        return self._http.health()

    # ------------------------------------------------------------ 协议之外
    def pop_errors(self) -> tuple[str, ...]:
        """取走并清空自上次调用以来的错误摘要（供引擎写进 `run.errors`）。"""
        return self._errors.pop()

    def scan_loads(self, symbols: int) -> tuple[ScanLoad, ...]:
        """深扫 `symbols` 个合约的一轮在各限流分组上的开销；这里每个请求都算 1。"""
        s = self._settings
        public = _SHARED_REQUESTS + symbols * _PUBLIC_PARTS
        return (
            ScanLoad(GROUP_PUBLIC, public, s.okx_public_rps, s.okx_public_burst),
            ScanLoad(GROUP_RUBIK, symbols * _RUBIK_PARTS, s.okx_rubik_rps, s.okx_rubik_burst),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------ 内部
    async def _get(self, path: str, params: Params, *, group: str = GROUP_PUBLIC) -> list[Any]:
        """GET 并拆开 OKX 的统一外壳 `{code, msg, data}`，返回 `data` 数组。"""
        url = f"{self._settings.okx_url}{path}"
        body = as_mapping(
            await self._http.get_json(url, params, group=group, check=self._check_retryable), path
        )
        code = str(body.get("code"))
        if code != _CODE_OK:
            message = f"{path} 业务错误 {code}: {body.get('msg', '')}"
            raise ExchangeApiError(message, path=path, code=code)
        return as_list(body.get("data"), f"{path} data")

    def _check_retryable(self, body: Any) -> None:
        if isinstance(body, dict) and str(body.get("code")) in self._settings.okx_retryable_codes:
            raise RetryableResponseError(f"业务限流 {body.get('code')}")

    async def _optional(self, scope: str, path: str, params: Params) -> list[Any] | None:
        part = path.rsplit("/", 1)[-1]
        return await guarded(
            self._get(path, params), default=None, on_error=self._note(scope, part)
        )

    def _note(self, scope: str, part: str) -> Callable[[CollectorError], None]:
        def on_error(exc: CollectorError) -> None:
            _log.warning("optional_fetch_failed", scope=scope, part=part, reason=describe(exc))
            self._errors.add(f"{self.name}:{scope}:{part}:{describe(exc)}")

        return on_error

    async def _fetch_shared(self) -> _Shared:
        oi, funding = await asyncio.gather(
            self._optional("deep", "/api/v5/public/open-interest", {"instType": _INST_SWAP}),
            self._optional("deep", "/api/v5/public/funding-rate", {"instId": _FUNDING_ALL}),
        )
        return _Shared(
            oi_usd=None if oi is None else op.parse_open_interest(oi),
            funding=None if funding is None else op.parse_funding(funding),
        )

    async def _deep_one(
        self, inst_id: str, shared: _Shared
    ) -> tuple[DeepRow | None, Mapping[str, CollectorError]]:
        s = self._settings
        values, failures = await collect_parts(
            {
                "oi_hist": self._oi_hist(inst_id),
                "top_ls": self._ratio(_P_TOP_POS, inst_id),
                "glb_ls": self._ratio(_P_GLB_ACCT, inst_id),
                "taker_bs": self._taker(inst_id),
                "klines_1d": self._candles(inst_id, _BAR_1D_UTC, s.klines_1d_bars),
                "klines_4h": self._candles(inst_id, _BAR_4H, s.klines_4h_bars),
            }
        )
        if not values:
            return None, failures
        fund = None if shared.funding is None else shared.funding.get(inst_id)
        row = DeepRow(
            exchange="okx",
            inst_id=inst_id,
            oi_usd=None if shared.oi_usd is None else shared.oi_usd.get(inst_id),
            oi_hist=values.get("oi_hist", ()),
            fr_int_h=None if fund is None else fund.interval_h,
            top_ls=values.get("top_ls"),
            glb_ls=values.get("glb_ls"),
            taker_bs=values.get("taker_bs"),
            klines_1d=values.get("klines_1d", ()),
            klines_4h=values.get("klines_4h", ()),
        )
        return row, failures

    def _stat_params(self, inst_id: str, limit: int) -> dict[str, str | int]:
        # OKX 的周期写法是大写小时（1H / 2H / 4H），分钟级与币安一致。
        period = self._settings.stat_period.replace("h", "H")
        return {"instId": inst_id, "period": period, "limit": limit}

    async def _oi_hist(self, inst_id: str) -> tuple[OiPoint, ...]:
        params = self._stat_params(inst_id, self._settings.oi_hist_points)
        return op.parse_oi_hist(await self._get(_P_OI_HIST, params, group=GROUP_RUBIK))

    async def _ratio(self, path: str, inst_id: str) -> float | None:
        params = self._stat_params(inst_id, _RATIO_ROWS)
        return op.latest_ratio(await self._get(path, params, group=GROUP_RUBIK))

    async def _taker(self, inst_id: str) -> float | None:
        params = {**self._stat_params(inst_id, _TAKER_ROWS), "unit": _TAKER_UNIT_USD}
        rows = await self._get(_P_TAKER, params, group=GROUP_RUBIK)
        return op.latest_taker_ratio(
            rows, now_ms=self._clock.now_ms(), period_ms=self._settings.stat_period_ms
        )

    async def _candles(self, inst_id: str, bar: str, bars: int) -> tuple[Kline, ...]:
        # 多取一根：最新一根通常未收盘（confirm=0），会被剔除。
        params: Params = {"instId": inst_id, "bar": bar, "limit": bars + 1}
        return op.parse_candles(await self._get("/api/v5/market/candles", params))
