"""多空比采集：币安大户持仓比与全体账户比、Bybit 账户比，写 `ls.*` 三条序列（多 ÷ 空）。

端点（2026-12-23 对照官方文档并用真实响应核对，12-25 又核对了 `limit` 的上限，全部公开只读）：

| 来源 | 请求 | 口径 |
|---|---|---|
| 币安 | `GET /futures/data/topLongShortPositionRatio`、`/futures/data/globalLongShortAccountRatio` | `symbol, period=5m, limit`（缺省 30，上限 500）；升序；`longShortRatio` 即多 ÷ 空；`timestamp` 是周期末；每 IP 1000 次 / 5 分钟，只留 30 天 |
| Bybit | `GET /v5/market/account-ratio` | `category=linear, symbol, period=5min, limit`（缺省 50，每页上限 500）；**降序**；多 ÷ 空 = `buyRatio ÷ sellRatio`；文档没说 `timestamp` 是周期起点还是终点，按周期末记 |

**可得时刻取「第一次见到它的时刻」**，不直接取周期末：实测币安大户持仓比的最新点会晚 7 分钟才出现。
按周期末记的话，整点算出来的面板用不到这个点，事后重算却会用到，两次结果就对不上。
每次多取几个点，补上前一两轮失败留下的洞；已有的点原样保留。停机、休眠久了，几个点不够：从库里最早
那个该有却没有的点取起，两家都是一次最多 500 个（41.6 小时），不翻页，更早的就空着。

**旧点必须与一个更新的点同批写入**：因子取「最后看到的点」（按可得时刻、再按周期末排），单独补进一批
旧点，它们就成了最后看到的，整点的面板会把几小时前的比值当成现在的。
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
from quant.series import MINUTE_MS, Point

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
_STEP_MS: Final = 5 * MINUTE_MS
"""统计周期，三条序列都是 5 分钟。"""
_MAX_POINTS: Final = 500
"""一次请求最多取几个，两家的上限相同（币安 `limit` max 500；Bybit 每页 1–500）。"""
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
        self._absent: dict[str, frozenset[int]] = {}
        bucket = TokenBucket(rules.rps, rules.burst, sleep=deps.sleep)
        self._http: HttpClient = build_http(
            settings, deps.clock, source=name, limiters={DEFAULT_GROUP: bucket},
            max_concurrency=rules.max_concurrency, cycle_s=self.interval_s, sleep=deps.sleep,
        )  # fmt: skip

    def health(self) -> tuple[SourceHealth, ...]:
        return (self._http.health(),)

    async def aclose(self) -> None:
        await self._http.aclose()

    def _limit(self, metric: str) -> int:
        """这次取几个点：一直取到最早那个该有却没有的，不少于 `rules.points`，不超过接口上限。"""
        usual, now_ms = self._deps.rules.points, self._deps.clock.now_ms()
        missing = self._first_missing(metric, now_ms)
        if missing is None:
            return usual
        newest = now_ms // _STEP_MS
        limit = max(usual, newest - missing + 1)
        if limit > usual:
            _log.info("lsratio_reaching_back", metric=metric, limit=limit, usual=usual,
                      missing_since_ms=missing * _STEP_MS, now_ms=now_ms,
                      reason="库里缺着更早的点，多半是停机或休眠")  # fmt: skip
        return limit

    def _first_missing(self, metric: str, now_ms: int) -> int | None:
        """一次请求够得着的范围里，最早一个该有却没有的点是第几个 5 分钟；一个都不缺为 None。

        不能只看最后一个点到现在隔了多久：请求在睡前发出、醒来重试成功时只取回最近几个，最后一个点
        是新的，前面却空着一段。序列自己开始之前的不算缺；空库因此没有缺的，照旧取缺省那几个。
        从哪开始要问整条序列，不能看够得着的这一段：停得比它还久时，段里只剩醒来取回的那几个。
        """
        first_ms = self._deps.points.first_ts(metric)
        if first_ms is None:
            return None
        newest = now_ms // _STEP_MS
        oldest = newest - _MAX_POINTS + 1
        # 可得时刻不早于周期末，所以按可得时刻从 oldest 读起，不会漏掉周期末在它之后的点
        recent = self._deps.points.points(metric, oldest * _STEP_MS - 1, now_ms)
        known = {point.ts_ms // _STEP_MS for point in recent}
        known |= self._absent.get(metric, frozenset())
        slots = range(max(oldest, first_ms // _STEP_MS), newest + 1)
        return next((slot for slot in slots if slot not in known), None)

    def _note_absent(self, metric: str, ratios: Ratios) -> None:
        """记下响应覆盖到的这一段里交易所自己就没有的点：问过一次就够了，不必每轮都为它多取。"""
        got = {ts // _STEP_MS for ts, _ in ratios}
        lost = (set(range(min(got), max(got))) - got) | self._absent.get(metric, frozenset())
        kept = frozenset(slot for slot in lost if slot > max(got) - _MAX_POINTS)
        self._absent = {**self._absent, metric: kept}

    def _store(self, metric: str, ratios: Ratios) -> int:
        """写入还没有的点；可得时刻 = 现在，但不早于周期末。没有新点就整批不写（见模块文档）。"""
        if not ratios:
            raise ResponseFormatError(f"{metric}: 响应里一个点都没有")
        self._note_absent(metric, ratios)
        seen_ms, latest_ms = self._deps.clock.now_ms(), ratios[-1][0]
        stored_ms = self._deps.points.latest_ts(metric)
        points = tuple(Point(ts, max(ts, seen_ms), ratio, None) for ts, ratio in ratios)
        has_new = stored_ms is None or latest_ms > stored_ms
        written = self._deps.points.insert_points({metric: points}) if has_new else 0
        _log.info("lsratio_collected", metric=metric, fetched=len(points), written=written,
                  has_new=has_new, latest_ms=latest_ms,
                  lag_s=(seen_ms - latest_ms) // 1000)  # fmt: skip
        return written


class BinanceLsRatio(_LsRatioSource):
    """币安的两条：大户持仓比、全体账户比。一条失败不影响另一条，两条都失败才算这次失败。"""

    def __init__(self, deps: LsRatioDeps, symbol: str) -> None:
        super().__init__("binance.lsratio", deps, symbol)

    async def _one(self, metric: str, path: str) -> int:
        params: Params = {"symbol": self._pair, "period": "5m", "limit": self._limit(metric)}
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
            "limit": self._limit(BYBIT_ACCT),
        }
        url = f"{_OPT.bybit_url}{_BYBIT_PATH}"
        body = await self._http.get_json(url, params, group=DEFAULT_GROUP, check=_check_bybit)
        return self._store(BYBIT_ACCT, parse_bybit(body))


def build_lsratio_sources(deps: LsRatioDeps, symbol: str) -> tuple[BinanceLsRatio, BybitLsRatio]:
    """两个来源各自一个客户端、一项健康。"""
    return BinanceLsRatio(deps, symbol), BybitLsRatio(deps, symbol)
