"""纳指代理：QQQUSDT 永续的 1h / 1d K 线，币安优先，币安不可用时退到 Bybit。

这是跟踪 QQQ 的衍生品价格，不是官方行情，口径小字由规则文件携带。币安一路复用现有采集器的
`fetch_klines_htf("perp", "QQQ", …)`；现有端口没有 Bybit 的高周期实现，最小只读客户端写在这里：

- `GET /v5/market/kline?category=linear&symbol=QQQUSDT&interval=60|D&limit=…`（limit ≤ 1000）；
  返回按开盘时刻降序，列为开盘时刻、开、高、低、收、成交量（线性合约为 base 币）、成交额。

合约停更或下架时接口仍可能照常返回旧 K 线，所以「可用」按最近一根 1h 条的收盘时刻判断。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from market.collectors.cex.bybit_parse_rest import result_of
from market.collectors.cex.common_rest import (
    as_list,
    as_mapping,
    need_float,
    need_int,
    need_positive,
)
from market.domain import BarHtf, HtfInterval, MarketKind, Venue
from market.p4.macro.reasons import public_reason
from market.p4.macro.ruleset import QqqRules
from market.p4.macro.transport import GROUP, MacroHttp, build_macro_http
from market.ports import KlinesHtfSource
from netkit import (
    CollectorError,
    ExchangeApiError,
    HealthTracker,
    HttpClient,
    ResponseFormatError,
    RetryableResponseError,
    SourceHealth,
)

__all__ = [
    "BYBIT_BASE_URL",
    "QQQ",
    "BybitQqqClient",
    "QqqCollector",
    "QqqFeed",
    "build_bybit_qqq",
    "build_qqq",
    "close_ms",
]

_log = get_logger(__name__)

QQQ: Final = "QQQ"
BYBIT_BASE_URL: Final = "https://api.bybit.com"
_KLINE_PATH: Final = "/v5/market/kline"
_RET_OK = "0"
_RETRYABLE_CODES = frozenset({"10000", "10006", "10016"})  # 服务端超时、限流、服务内部错误
_BYBIT_MAX_LIMIT: Final = 1000
_CLOSE_GRACE_MS: Final = 3_000
"""收盘后再等多久才认它已收盘：只能靠本机时钟判断，与现有交易所采集器的余量相同。"""
_HOUR_MS: Final = 3_600_000
_INTERVALS: Final[Mapping[HtfInterval, tuple[str, int]]] = {
    "1h": ("60", _HOUR_MS),
    "4h": ("240", 4 * _HOUR_MS),
    "1d": ("D", 24 * _HOUR_MS),
    "1w": ("W", 7 * 24 * _HOUR_MS),
}
_MIN_COLUMNS: Final = 6
_OHLC: Final = slice(1, 5)


def close_ms(bar: BarHtf) -> int:
    """K 线的收盘时刻。"""
    return bar.open_ms + _INTERVALS[bar.interval][1]


def _parse_bar(row: object, interval: HtfInterval) -> BarHtf:
    what = "bybit QQQ kline"
    columns = as_list(row, what)
    if len(columns) < _MIN_COLUMNS:
        raise ResponseFormatError(f"{what}: 每行至少 {_MIN_COLUMNS} 列，实际 {len(columns)} 列")
    open_, high, low, close = (need_positive(value, what) for value in columns[_OHLC])
    return BarHtf(
        venue="bybit",
        market="perp",
        symbol=QQQ,
        interval=interval,
        open_ms=need_int(columns[0], what),
        open=open_,
        high=high,
        low=low,
        close=close,
        vol_base=need_float(columns[5], what),
    )


class BybitQqqClient:
    """Bybit 线性永续 QQQUSDT 的高周期 K 线；满足 `market.ports.KlinesHtfSource`。"""

    def __init__(self, http: HttpClient, clock: Clock, base_url: str = BYBIT_BASE_URL) -> None:
        self._http = http
        self._clock = clock
        self._url = f"{base_url.rstrip('/')}{_KLINE_PATH}"

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        """最近 `limit` 根已收盘的 K 线，升序；只支持永续的 QQQ。"""
        if market != "perp" or symbol != QQQ:
            raise ValueError(f"只支持 perp 的 {QQQ}: {market!r} {symbol!r}")
        if not 1 <= limit < _BYBIT_MAX_LIMIT:
            raise ValueError(f"limit 必须在 1–{_BYBIT_MAX_LIMIT - 1} 之间: {limit}")
        code, step_ms = _INTERVALS[interval]
        # 多取一根：最新一根通常未收盘，会被剔除。
        params: dict[str, str | int] = {
            "category": "linear", "symbol": f"{QQQ}USDT", "interval": code, "limit": limit + 1,
        }  # fmt: skip
        body = await self._http.get_json(self._url, params, group=GROUP, check=_check_retryable)
        rows = as_list(_unwrap(body).get("list"), "bybit QQQ kline")
        deadline = self._clock.now_ms() - _CLOSE_GRACE_MS - step_ms
        bars = (_parse_bar(row, interval) for row in rows)
        closed = sorted((b for b in bars if b.open_ms <= deadline), key=lambda b: b.open_ms)
        return closed[-limit:]


def _check_retryable(body: Any) -> None:
    if isinstance(body, dict) and str(body.get("retCode")) in _RETRYABLE_CODES:
        raise RetryableResponseError(f"可重试的业务错误 {body.get('retCode')}")


def _unwrap(body: object) -> Mapping[str, Any]:
    envelope = as_mapping(body, _KLINE_PATH)
    code = str(envelope.get("retCode"))
    if code != _RET_OK:
        message = f"{_KLINE_PATH} 业务错误 {code}: {envelope.get('retMsg', '')}"
        raise ExchangeApiError(message, path=_KLINE_PATH, code=code)
    return result_of(envelope, _KLINE_PATH)[0]


@dataclass(frozen=True, slots=True)
class QqqFeed:
    """一次成功的拉取；两种周期出自同一个场所，都升序。

    Attributes:
        bars_1h: 至少一根，且最近一根够新。
        bars_1d: 日线没取到时为空（不影响小时线）。
        switched_because: 用了备用场所时，首选场所不可用的原因；用的是首选为 None。
    """

    venue: Venue
    bars_1h: tuple[BarHtf, ...]
    bars_1d: tuple[BarHtf, ...]
    fetched_ms: int
    switched_because: str | None = None


class QqqCollector:
    """币安优先、Bybit 备用的 QQQ 永续 K 线；自己的健康项 `qqq.rest`（任一路成功即可用）。"""

    def __init__(
        self,
        primary: KlinesHtfSource,
        fallback: KlinesHtfSource,
        clock: Clock,
        rules: QqqRules,
        health: HealthTracker,
    ) -> None:
        self._sources: tuple[tuple[Venue, KlinesHtfSource], ...] = (
            ("binance", primary), ("bybit", fallback),
        )  # fmt: skip
        self._fallback = fallback
        self._clock = clock
        self._rules = rules
        self._health = health

    def health(self) -> SourceHealth:
        return self._health.snapshot(now_ms=self._clock.now_ms())

    async def aclose(self) -> None:
        """只关自己的备用客户端；币安采集器是和运行时共用的，由运行时关。"""
        if isinstance(self._fallback, BybitQqqClient):
            await self._fallback.aclose()

    async def fetch(self) -> QqqFeed:
        """取小时线与日线；首选场所失败、为空或停更就换备用。

        Raises:
            netkit.CollectorError: 两路都不可用（消息里分别写明原始报错）。健康项会下发到页面，
                只记公开说法。
        """
        reasons: list[str] = []
        shown: list[str] = []
        started = self._clock.now_ms()
        for venue, source in self._sources:
            try:
                bars_1h = await self._hourly(source)
            except CollectorError as exc:
                reasons.append(f"{venue}: {exc}")
                shown.append(f"{venue}: {public_reason(exc)}")
                _log.warning("qqq_source_unusable", venue=venue, reason=str(exc))
                continue
            return await self._feed(source, bars_1h, started, reasons)
        self._health.record_failure("; ".join(shown))
        raise CollectorError(f"QQQ 永续两路都不可用: {'; '.join(reasons)}")

    async def _hourly(self, source: KlinesHtfSource) -> tuple[BarHtf, ...]:
        bars = tuple(await source.fetch_klines_htf("perp", QQQ, "1h", self._rules.bars_1h))
        if not bars:
            raise CollectorError("没有已收盘的 1h K 线")
        age_h = (self._clock.now_ms() - close_ms(bars[-1])) / _HOUR_MS
        if age_h > self._rules.max_age_h:
            raise CollectorError(f"最近一根 1h K 线停更 {age_h:.1f} 小时")
        return bars

    async def _daily(self, source: KlinesHtfSource, venue: Venue) -> tuple[BarHtf, ...]:
        try:
            return tuple(await source.fetch_klines_htf("perp", QQQ, "1d", self._rules.bars_1d))
        except CollectorError as exc:
            _log.warning("qqq_daily_unavailable", venue=venue, reason=str(exc))
            return ()

    async def _feed(
        self,
        source: KlinesHtfSource,
        bars_1h: Sequence[BarHtf],
        started_ms: int,
        reasons: Sequence[str],
    ) -> QqqFeed:
        venue = bars_1h[-1].venue  # 以数据自己标的场所为准，不按它排在第几路推断
        bars_1d = await self._daily(source, venue)
        now_ms = self._clock.now_ms()
        self._health.record_ok(now_ms=now_ms, latency_ms=max(0, now_ms - started_ms))
        _log.info("qqq_fetched", venue=venue, bars_1h=len(bars_1h), bars_1d=len(bars_1d),
                  last_close_ms=close_ms(bars_1h[-1]), age_ms=now_ms - close_ms(bars_1h[-1]),
                  switched=bool(reasons))  # fmt: skip
        return QqqFeed(
            venue=venue,
            bars_1h=tuple(bars_1h),
            bars_1d=bars_1d,
            fetched_ms=now_ms,
            switched_because="; ".join(reasons) or None,
        )


def build_bybit_qqq(
    deps: MacroHttp, *, cycle_s: int, base_url: str = BYBIT_BASE_URL
) -> BybitQqqClient:
    """备用客户端：限流沿用 `bybit` 的配置，令牌桶独立（一小时最多几次请求）。"""
    http = build_macro_http(deps, "bybit", source="bybit_qqq.rest", cycle_s=cycle_s)
    return BybitQqqClient(http, deps.clock, base_url)


def build_qqq(
    deps: MacroHttp,
    rules: QqqRules,
    primary: KlinesHtfSource,
    *,
    cycle_s: int,
    fallback: KlinesHtfSource | None = None,
) -> QqqCollector:
    """按配置组装；`primary` 传运行时现有的币安采集器，`fallback` 缺省新建 Bybit 客户端。"""
    s = deps.settings
    return QqqCollector(
        primary,
        fallback if fallback is not None else build_bybit_qqq(deps, cycle_s=cycle_s),
        deps.clock,
        rules,
        HealthTracker(
            "qqq.rest",
            fail_threshold=s.http_health_fail_threshold,
            stale_after_ms=s.health_stale_ms(cycle_s),
        ),
    )
