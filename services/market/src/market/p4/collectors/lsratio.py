"""多空比采集：币安大户持仓比与全体账户比、Bybit 账户比，写 `ls.*` 三条序列（多 ÷ 空）。

端点（2026-12-23 对照官方文档并用真实响应核对，全部公开只读）：

| 来源 | 请求 | 口径 |
|---|---|---|
| 币安 | `GET /futures/data/topLongShortPositionRatio`、`/futures/data/globalLongShortAccountRatio` | `symbol, period=5m, limit`；升序；`longShortRatio` 即多 ÷ 空；`timestamp` 是周期末；每 IP 1000 次 / 5 分钟，只留 30 天 |
| Bybit | `GET /v5/market/account-ratio` | `category=linear, symbol, period=5min, limit`；**降序**；多 ÷ 空 = `buyRatio ÷ sellRatio`；文档没说 `timestamp` 是周期起点还是终点，按周期末记 |

**可得时刻取「第一次见到它的时刻」**，不直接取周期末：实测币安大户持仓比的最新点会晚 7 分钟才出现。
按周期末记的话，整点算出来的面板用不到这个点，事后重算却会用到，两次结果就对不上。
每次多取几个点，补上前一两轮失败留下的洞；已有的点原样保留。
"""  # noqa: E501 —— 表格不折行

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from market.collectors.alt.parsing import as_list, as_mapping, check_symbol, positive
from market.collectors.alt.transport import Sleep, build_http
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS
from market.config import Settings
from market.p4.feeds import LsRatioRules
from market.p4.store_metrics import MetricsRepo
from netkit import (
    DEFAULT_GROUP,
    CollectorError,
    ExchangeApiError,
    HttpClient,
    Params,
    ResponseFormatError,
    RetryableResponseError,
    SourceHealth,
    TokenBucket,
)
from quant.series import Point

__all__ = [
    "GLOBAL_ACCT",
    "TOP_POS",
    "BinanceLsRatio",
    "BybitLsRatio",
    "LsRatioDeps",
    "build_lsratio_sources",
    "parse_binance",
    "parse_bybit",
]

_log = get_logger(__name__)

TOP_POS: Final = "ls.top_pos:binance"
GLOBAL_ACCT: Final = "ls.global_acct:binance"
BYBIT_ACCT: Final = "ls.acct:bybit"
_BINANCE_PATHS: Final[Mapping[str, str]] = {
    TOP_POS: "/futures/data/topLongShortPositionRatio",
    GLOBAL_ACCT: "/futures/data/globalLongShortAccountRatio",
}
_BYBIT_PATH: Final = "/v5/market/account-ratio"
_RET_OK: Final = "0"
_OPT: Final = DEFAULT_REST_OPTIONS

type Ratios = tuple[tuple[int, float], ...]
"""（周期末, 多 ÷ 空），按时刻升序、不重复。"""


def _period_ms(value: object, what: str) -> int:
    """时间戳可能是整数，也可能是数字字符串。"""
    number = positive(value)
    if number is None or number != int(number):
        raise ResponseFormatError(f"{what}: timestamp 不是毫秒整数")
    return int(number)


def _ordered(pairs: Iterable[tuple[int, float]]) -> Ratios:
    return tuple(sorted(dict(pairs).items()))


def parse_binance(body: object, what: str) -> Ratios:
    """币安统计接口的响应：数组，逐项取 `timestamp` 与 `longShortRatio`。

    Raises:
        ResponseFormatError: 不是数组，或某一项缺字段 / 不是正数。
    """
    pairs = []
    for item in as_list(body, what):
        row = as_mapping(item, what)
        ratio = positive(row.get("longShortRatio"))
        if ratio is None:
            raise ResponseFormatError(f"{what}: longShortRatio 不是正数")
        pairs.append((_period_ms(row.get("timestamp"), what), ratio))
    return _ordered(pairs)


def parse_bybit(body: object, what: str = _BYBIT_PATH) -> Ratios:
    """Bybit 账户多空比的响应：拆外壳，`buyRatio ÷ sellRatio`。

    Raises:
        ExchangeApiError: `retCode` 不是 0。
        ResponseFormatError: 结构不符，或占比不是正数。
    """
    envelope = as_mapping(body, what)
    code = str(envelope.get("retCode"))
    if code != _RET_OK:
        raise ExchangeApiError(f"{what} 业务错误 {code}: {envelope.get('retMsg', '')}",
                               path=what, code=code)  # fmt: skip
    pairs = []
    for item in as_list(as_mapping(envelope.get("result"), what).get("list"), what):
        row = as_mapping(item, what)
        buy, sell = positive(row.get("buyRatio")), positive(row.get("sellRatio"))
        if buy is None or sell is None:
            raise ResponseFormatError(f"{what}: buyRatio / sellRatio 不是正数")
        pairs.append((_period_ms(row.get("timestamp"), what), buy / sell))
    return _ordered(pairs)


def _check_bybit(body: Any) -> None:
    if isinstance(body, dict) and str(body.get("retCode")) in _OPT.bybit_retryable_codes:
        raise RetryableResponseError(f"可重试的业务错误 {body.get('retCode')}")


@dataclass(frozen=True, slots=True)
class LsRatioDeps:
    """两个来源共用的依赖。`sleep` 只在测试里替换。"""

    settings: Settings
    clock: Clock
    points: MetricsRepo
    rules: LsRatioRules
    sleep: Sleep = asyncio.sleep


class _LsRatioSource:
    """公共部分：组装 HTTP、落库、健康、关闭。"""

    name: str
    interval_s: int

    def __init__(self, name: str, deps: LsRatioDeps, symbol: str) -> None:
        settings, rules = deps.settings, deps.rules
        self.name = name
        self.interval_s = settings.lsratio_interval_s
        self._deps = deps
        self._pair = f"{check_symbol(symbol)}{_OPT.linear_quote}"
        bucket = TokenBucket(rules.rps, rules.burst, sleep=deps.sleep)
        self._http: HttpClient = build_http(
            settings, deps.clock, source=name, limiters={DEFAULT_GROUP: bucket},
            max_concurrency=rules.max_concurrency, cycle_s=self.interval_s, sleep=deps.sleep,
        )  # fmt: skip

    def health(self) -> tuple[SourceHealth, ...]:
        return (self._http.health(),)

    async def aclose(self) -> None:
        await self._http.aclose()

    def _store(self, metric: str, ratios: Ratios) -> int:
        """写入还没有的点；可得时刻 = 现在（见模块文档），但不早于周期末。"""
        if not ratios:
            raise ResponseFormatError(f"{metric}: 响应里一个点都没有")
        seen_ms = self._deps.clock.now_ms()
        points = tuple(Point(ts, max(ts, seen_ms), ratio, None) for ts, ratio in ratios)
        written = self._deps.points.insert_points({metric: points})
        latest_ms = points[-1].ts_ms
        _log.info("lsratio_collected", metric=metric, fetched=len(points), written=written,
                  latest_ms=latest_ms, lag_s=(seen_ms - latest_ms) // 1000)  # fmt: skip
        return written


class BinanceLsRatio(_LsRatioSource):
    """币安的两条：大户持仓比、全体账户比。一条失败不影响另一条，两条都失败才算这次失败。"""

    def __init__(self, deps: LsRatioDeps, symbol: str) -> None:
        super().__init__("binance.lsratio", deps, symbol)

    async def _one(self, metric: str, path: str) -> int:
        params: Params = {"symbol": self._pair, "period": "5m", "limit": self._deps.rules.points}
        url = f"{_OPT.binance_fapi_url}{path}"
        body = await self._http.get_json(url, params, group=DEFAULT_GROUP)
        return self._store(metric, parse_binance(body, path))

    async def collect(self, now_ms: int) -> int:
        written, errors = 0, []
        for metric, path in _BINANCE_PATHS.items():
            try:
                written += await self._one(metric, path)
            except CollectorError as exc:
                errors.append(exc)
                _log.warning("lsratio_metric_failed", metric=metric, now_ms=now_ms,
                             error=type(exc).__name__, detail=str(exc))  # fmt: skip
        if len(errors) == len(_BINANCE_PATHS):
            raise errors[0]
        return written


class BybitLsRatio(_LsRatioSource):
    """Bybit 的账户多空比。"""

    def __init__(self, deps: LsRatioDeps, symbol: str) -> None:
        super().__init__("bybit.lsratio", deps, symbol)

    async def collect(self, now_ms: int) -> int:
        params: Params = {
            "category": "linear",
            "symbol": self._pair,
            "period": "5min",
            "limit": self._deps.rules.points,
        }
        url = f"{_OPT.bybit_url}{_BYBIT_PATH}"
        body = await self._http.get_json(url, params, group=DEFAULT_GROUP, check=_check_bybit)
        return self._store(BYBIT_ACCT, parse_bybit(body))


def build_lsratio_sources(deps: LsRatioDeps, symbol: str) -> tuple[BinanceLsRatio, BybitLsRatio]:
    """两个来源各自一个客户端、一项健康。"""
    return BinanceLsRatio(deps, symbol), BybitLsRatio(deps, symbol)
