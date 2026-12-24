"""Bybit V5（线性永续）：OI 历史、全体账户多空比、维持保证金档位。

依据官方文档（bybit-exchange.github.io/docs/v5，2026-12-23 核对）与同日实测：

- `GET /v5/market/open-interest`：`limit` ≤ 200，按时间降序，可回溯到合约上线。`openInterest`
  是多空两侧之和，`singleOpenInterest` 是单边（实测恰为一半）：一律取后者；历史行缺它时用
  `openInterest ÷ 2` 并记日志。接口不给美元值，用同一时刻的标记价折算
  （`GET /v5/market/mark-price-kline`，取该时刻开盘的那根的开盘价）。
- `GET /v5/market/account-ratio`：`limit` ≤ 500；多头占比 = 持多头的账户数 ÷ 持仓账户总数。
  Bybit 没有大户口径，也没有主动买卖量统计接口。
- 两个历史接口的 `timestamp` 都是**快照时刻**（1h 与 5min 序列在同一时刻的值相等），
  `startTime` / `endTime` 两端都含。
- `GET /v5/market/risk-limit`：带 `symbol` 时一次返回全部档位；`riskLimitValue` 是名义额上限，
  以计价币计。
- 每 IP 5 秒 600 次；超限返回 HTTP 403，文档要求停掉全部请求至少 10 分钟，所以收到 403 后
  在冷却期内直接失败、不再出网。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Any, Final

from chain.collectors.cex.grid import MINUTE_MS, STEP_MS, data_res
from chain.collectors.cex.parsing import (
    as_list,
    as_mapping,
    as_row,
    need_int,
    need_positive,
    need_share,
    to_float,
)
from chain.collectors.cex.rest_base import CexRestBase, HistoryQuery, RestDeps
from chain.domain import CexVenue, DataRes, MmrTier, OiPoint, RatioKind, RatioPoint, SourceHealth
from netkit import (
    DEFAULT_GROUP,
    ExchangeApiError,
    HttpRequestError,
    HttpStatusError,
    Params,
    RateLimitedError,
    ResponseFormatError,
    RetryableResponseError,
)

__all__ = ["BYBIT_URL", "BybitRest"]

BYBIT_URL: Final = "https://api.bybit.com"
_CATEGORY: Final = "linear"
_P_OI: Final = "/v5/market/open-interest"
_P_MARK_KLINE: Final = "/v5/market/mark-price-kline"
_P_RATIO: Final = "/v5/market/account-ratio"
_P_RISK: Final = "/v5/market/risk-limit"
_OI_PAGE: Final = 200
_RATIO_PAGE: Final = 500
_PERIOD: Final[Mapping[DataRes, str]] = MappingProxyType({"5m": "5min", "1h": "1h"})
_KLINE_INTERVAL: Final[Mapping[DataRes, str]] = MappingProxyType({"5m": "5", "1h": "60"})
_KINDS: Final[tuple[RatioKind, ...]] = ("all_account",)
_RET_OK: Final = "0"
_RET_RATE_LIMITED: Final = "10006"
_ENDPOINT_FAULTS: Final = frozenset({"10000", "10016"})
"""服务端超时、服务内部错误：只是这一个接口此刻坏了，交易所本身连得上。"""
_RETRYABLE_CODES: Final = _ENDPOINT_FAULTS | {_RET_RATE_LIMITED}
"""HTTP 仍是 200，稍后重试即可的业务码。"""
_HTTP_BANNED: Final = 403
_BAN_MS: Final = 10 * MINUTE_MS
_MS_PER_S: Final = 1000


class BybitRest(CexRestBase):
    """`OiHistorySource` + `RatioSource`（仅全体账户）+ `MmrTierSource`。"""

    venue: CexVenue = "bybit"

    def __init__(self, deps: RestDeps) -> None:
        super().__init__(deps)
        self._banned_until_ms = 0

    @property
    def ratio_kinds(self) -> frozenset[str]:
        """只有 "all_account"。"""
        return frozenset(_KINDS)

    def health(self) -> SourceHealth:
        """403 冷却期内立即为不可用。"""
        base = super().health()
        if self._banned_until_ms <= self._clock.now_ms():
            return base
        return replace(base, ok=False, error="HTTP 403：超过 IP 限流，冷却期内暂停请求")

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[OiPoint]:
        """5m 或 1h；返回单边，美元值按同一时刻的标记价折算。"""
        grain = data_res(res)
        query = HistoryQuery("oi", symbol, start_ms, end_ms, grain, _OI_PAGE)

        async def fetch(lo: int, hi: int) -> list[OiPoint]:
            rows = await self._list(
                _P_OI,
                {
                    "category": _CATEGORY,
                    "symbol": self._pair(symbol),
                    "intervalTime": _PERIOD[grain],
                    "startTime": lo,
                    "endTime": hi - 1,
                    "limit": _OI_PAGE,
                },
            )
            if not rows:
                return []
            prices = await self._mark_prices(symbol, grain, lo, hi)
            return self._oi_points(rows, prices, symbol, grain)

        return await self._history(query, fetch)

    async def fetch_ratios(
        self, symbol: str, kind: str, start_ms: int, end_ms: int, period: str
    ) -> list[RatioPoint]:
        """全体账户多头占比（`buyRatio`）。"""
        typed = self._require_kind(kind, _KINDS)
        grain = data_res(period)
        query = HistoryQuery(f"ratio.{typed}", symbol, start_ms, end_ms, grain, _RATIO_PAGE)

        async def fetch(lo: int, hi: int) -> list[RatioPoint]:
            rows = await self._list(
                _P_RATIO,
                {
                    "category": _CATEGORY,
                    "symbol": self._pair(symbol),
                    "period": _PERIOD[grain],
                    "startTime": lo,
                    "endTime": hi - 1,
                    "limit": _RATIO_PAGE,
                },
            )
            return [
                RatioPoint(
                    venue=self.venue,
                    symbol=symbol,
                    kind=typed,
                    ts_ms=need_int(row.get("timestamp"), _P_RATIO),
                    period=grain,
                    long_share=need_share(row.get("buyRatio"), _P_RATIO),
                )
                for row in (as_mapping(item, _P_RATIO) for item in rows)
            ]

        return await self._history(query, fetch)

    async def fetch_mmr_tiers(self, symbol: str) -> list[MmrTier]:
        """全部档位；档位序号取接口的 `id`（从 1 起）。"""
        pair = self._pair(symbol)
        rows = await self._list(_P_RISK, {"category": _CATEGORY, "symbol": pair})
        items = [as_mapping(row, _P_RISK) for row in rows]
        as_of_ms = self._clock.now_ms()
        tiers = [
            MmrTier(
                venue=self.venue,
                symbol=symbol,
                tier=need_int(item.get("id"), _P_RISK),
                notional_cap_usd=need_positive(item.get("riskLimitValue"), _P_RISK),
                mmr=need_share(item.get("maintenanceMargin"), _P_RISK),
                max_leverage=need_positive(item.get("maxLeverage"), _P_RISK),
                as_of_ms=as_of_ms,
                source="api",
            )
            for item in items
            if item.get("symbol") == pair
        ]
        if not tiers:
            raise ResponseFormatError(f"{_P_RISK}: 没有 {pair} 的档位")
        self._log.info("mmr_tiers_fetched", symbol=symbol, tiers=len(tiers))
        return sorted(tiers, key=lambda tier: tier.tier)

    # ------------------------------------------------------------ 内部
    def _oi_points(
        self, rows: list[Any], prices: Mapping[int, float], symbol: str, res: DataRes
    ) -> list[OiPoint]:
        points: list[OiPoint] = []
        halved = 0
        for item in rows:
            row = as_mapping(item, _P_OI)
            ts_ms = need_int(row.get("timestamp"), _P_OI)
            single = to_float(row.get("singleOpenInterest"))
            if single is None or single <= 0:
                single = need_positive(row.get("openInterest"), _P_OI) / 2
                halved += 1
            oi_base = single * self._factor
            points.append(
                OiPoint(self.venue, symbol, ts_ms, oi_base, oi_base * _price_at(prices, ts_ms), res)
            )
        if halved:
            self._log.warning("bybit_single_oi_missing", symbol=symbol, rows=halved, of=len(rows))
        return points

    async def _mark_prices(self, symbol: str, res: DataRes, lo: int, hi: int) -> dict[int, float]:
        """`[lo - 步长, hi)` 各时刻的标记价：该时刻开盘那根的开盘价，缺则用上一根的收盘价。"""
        step_ms = STEP_MS[res]
        rows = await self._list(
            _P_MARK_KLINE,
            {
                "category": _CATEGORY,
                "symbol": self._pair(symbol),
                "interval": _KLINE_INTERVAL[res],
                "start": lo - step_ms,
                "end": hi - 1,
                "limit": _OI_PAGE + 1,
            },
        )
        bars = [as_row(row, 5, _P_MARK_KLINE) for row in rows]
        opens = {need_int(b[0], _P_MARK_KLINE): need_positive(b[1], _P_MARK_KLINE) for b in bars}
        closes = {
            need_int(b[0], _P_MARK_KLINE) + step_ms: need_positive(b[4], _P_MARK_KLINE)
            for b in bars
        }
        return {**closes, **opens}

    async def _list(self, path: str, params: Params) -> list[Any]:
        """GET 并拆开统一外壳 `{retCode, retMsg, result: {list}}`。

        每次尝试都有应答、最后仍是接口故障码时抛 `ExchangeApiError`；`HttpRequestError` 只留给
        连不上与被限流，上层据此决定要不要放下整所。
        """
        self._raise_if_banned(path)
        check = _RetryCheck()
        try:
            raw = await self._http.get_json(
                f"{self._base_url}{path}", params, group=DEFAULT_GROUP, check=check
            )
        except HttpStatusError as exc:
            self._note_ban(exc)
            raise
        except HttpRequestError as exc:
            if check.fault is None or check.answered < exc.attempts:
                raise
            message = f"{path} 业务错误 {check.fault}：尝试 {exc.attempts} 次仍未恢复"
            raise ExchangeApiError(message, path=path, code=check.fault) from exc
        body = as_mapping(raw, path)
        code = str(body.get("retCode"))
        if code != _RET_OK:
            message = f"{path} 业务错误 {code}: {body.get('retMsg')!s:.120}"
            raise ExchangeApiError(message, path=path, code=code)
        return as_list(as_mapping(body.get("result"), path).get("list"), path)

    def _note_ban(self, exc: HttpStatusError) -> None:
        if exc.status != _HTTP_BANNED:
            return
        self._banned_until_ms = self._clock.now_ms() + _BAN_MS
        self._log.error("bybit_ip_banned", path=exc.path, until_ms=self._banned_until_ms)

    def _raise_if_banned(self, path: str) -> None:
        remaining_ms = self._banned_until_ms - self._clock.now_ms()
        if remaining_ms <= 0:
            return
        raise RateLimitedError(
            f"{path} 仍在 403 冷却期内，未发出请求",
            path=path,
            attempts=0,
            status=_HTTP_BANNED,
            retry_after_s=remaining_ms / _MS_PER_S,
        )


def _price_at(prices: Mapping[int, float], ts_ms: int) -> float:
    """`ts_ms` 时刻的价格；个别 K 线缺失时用最近的一根，一根都没有算响应不完整。"""
    exact = prices.get(ts_ms)
    if exact is not None:
        return exact
    if not prices:
        raise ResponseFormatError(f"{_P_MARK_KLINE}: 没有可用的标记价，无法折算美元")
    return prices[min(prices, key=lambda known: abs(known - ts_ms))]


class _RetryCheck:
    """一次请求的响应检查：遇到可重试的业务码就要求重试。

    `answered` 是有应答的次数（超时、5xx、429 不会走到这里），`fault` 是最近一次应答的接口故障码。
    """

    def __init__(self) -> None:
        self.answered = 0
        self.fault: str | None = None

    def __call__(self, body: Any) -> None:
        self.answered += 1
        code = str(body.get("retCode")) if isinstance(body, dict) else ""
        self.fault = code if code in _ENDPOINT_FAULTS else None
        if code in _RETRYABLE_CODES:
            raise RetryableResponseError(f"可重试的业务错误 {code}")
