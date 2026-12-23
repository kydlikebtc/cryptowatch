"""Bitview 公共接口：链上净实现盈亏与币天销毁（CDD）的日度值。

`GET /api/series/bulk?series=…&index=day1&start=<日期>&end=<日期>`（文档 2026-12-23 核对）：
- 免密钥；对方声明不限流，本采集器仍按小时取一次；数据按 CC BY 4.0 授权，须署名；没有可用性承诺。
- `start` 含、`end` 不含，都接受 `YYYY-MM-DD`；返回数组，顺序同请求的序列，每项
  `{version, index, type, start, end, data}`，`start` / `end` 是整数日期索引，`data` 里缺值为 null。
- 日期索引从 2009-01-01 起算：同一索引下的 `date` 序列实测 6556 = 2026-12-14。响应本身不带日期，
  所以每次都拿返回的起点和请求的起点对账，对不上就报错，不把数字安到错的日子上。
- 当天那一格是部分值，只取已经结束、且过了发布延迟的 UTC 日。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from market.collectors.alt.parsing import as_list, as_mapping, to_float
from market.p4.macro.ruleset import OnchainRules
from market.p4.macro.transport import GROUP, MacroHttp, build_macro_http
from netkit import HttpClient, ResponseFormatError, SourceHealth

__all__ = ["DEFAULT_BASE_URL", "BitviewCollector", "OnchainDay", "build_bitview", "parse_bulk"]

_log = get_logger(__name__)

SOURCE: Final = "bitview"
DEFAULT_BASE_URL: Final = "https://bitview.space"
_PATH: Final = "/api/series/bulk"
_INDEX: Final = "day1"
_NET, _PROFIT, _LOSS = "net_realized_pnl", "realized_profit", "realized_loss"
_CDD: Final = "coindays_destroyed"
_USD_TYPE, _CDD_TYPE = "Dollars", "CoinDays"
_SERIES: Final[Mapping[str, str]] = {
    _NET: _USD_TYPE,
    _PROFIT: _USD_TYPE,
    _LOSS: _USD_TYPE,
    _CDD: _CDD_TYPE,
}
"""序列名 → 应有的数值类型；顺序就是请求与响应的顺序。"""

_MS_PER_S: Final = 1000
_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 24 * _HOUR_MS
_EPOCH_MS: Final = int(datetime(2009, 1, 1, tzinfo=UTC).timestamp()) * _MS_PER_S
_MAX_DAYS: Final = 4000
"""一次最多取的天数：4 条序列 × 8 字节，远低于文档写的单响应 320000 字节上限。"""
_NET_TOLERANCE_USD: Final = 1.0
"""净值 = 盈利 − 亏损 的容差；接口给到美分，差出 1 美元就说明序列含义或顺序变了。"""


@dataclass(frozen=True, slots=True)
class OnchainDay:
    """一个 UTC 日的链上合计；接口没给的值为 None。

    Attributes:
        day_ms: 该日 00:00 UTC。
        net_usd: 净实现盈亏（盈利 − 亏损），美元。
        profit_usd / loss_usd: 已实现盈利 / 已实现亏损，美元，都是正数。
        cdd: 币天销毁，币·天。
    """

    day_ms: int
    net_usd: float | None
    profit_usd: float | None
    loss_usd: float | None
    cdd: float | None

    @property
    def end_ms(self) -> int:
        """该日结束时刻（次日 00:00 UTC）。"""
        return self.day_ms + _DAY_MS

    def avail_ms(self, publish_delay_h: int) -> int:
        """可得时刻：日末加发布延迟（`onchain.*` 序列落库时的 `avail_ms`）。"""
        return self.end_ms + publish_delay_h * _HOUR_MS


def _series_values(item: object, name: str, start_ms: int) -> dict[int, float | None]:
    """一条序列 → {日起点毫秒: 值}；索引、类型、条数、起点任一不符都报错。"""
    what = f"bitview {name}"
    series = as_mapping(item, what)
    start, end = series.get("start"), series.get("end")
    data = as_list(series.get("data"), what)
    if series.get("index") != _INDEX or series.get("type") != _SERIES[name]:
        got = f"{series.get('index')!r} / {series.get('type')!r}"
        raise ResponseFormatError(f"{what}: 索引或类型不对: {got}")
    if not isinstance(start, int) or not isinstance(end, int) or end - start != len(data):
        raise ResponseFormatError(f"{what}: 起止 {start!r}–{end!r} 与 {len(data)} 个值对不上")
    first_ms = _EPOCH_MS + start * _DAY_MS
    if first_ms != start_ms:
        raise ResponseFormatError(
            f"{what}: 起点对不上，请求 {_iso(start_ms)}，按索引换算是 {_iso(first_ms)}"
        )
    return {_EPOCH_MS + (start + i) * _DAY_MS: to_float(value) for i, value in enumerate(data)}


def _check_net(day: OnchainDay) -> None:
    if day.net_usd is None or day.profit_usd is None or day.loss_usd is None:
        return
    if abs(day.net_usd - (day.profit_usd - day.loss_usd)) > _NET_TOLERANCE_USD:
        raise ResponseFormatError(f"bitview: {_iso(day.day_ms)} 的净实现盈亏不等于盈利减亏损")


def parse_bulk(body: object, start_ms: int) -> tuple[OnchainDay, ...]:
    """批量响应 → 逐日数据，升序。

    Args:
        body: 响应体；四条序列按 `_SERIES` 的顺序。
        start_ms: 请求的起始日 00:00 UTC，用来核对日期索引。

    Raises:
        ResponseFormatError: 序列条数、类型、索引或起点不对，没有数据，或净值对不上。
    """
    items = as_list(body, "bitview bulk")
    if len(items) != len(_SERIES):
        raise ResponseFormatError(f"bitview bulk: 应有 {len(_SERIES)} 条，实际 {len(items)} 条")
    by_name = {
        name: _series_values(item, name, start_ms)
        for name, item in zip(_SERIES, items, strict=True)
    }
    stamps = sorted(set().union(*by_name.values()))
    if not stamps:
        raise ResponseFormatError("bitview bulk: 这段日期没有数据")
    days = tuple(_to_day(ts, by_name) for ts in stamps)
    for day in days:
        _check_net(day)
    return days


def _to_day(day_ms: int, by_name: Mapping[str, Mapping[int, float | None]]) -> OnchainDay:
    return OnchainDay(
        day_ms=day_ms,
        net_usd=by_name[_NET].get(day_ms),
        profit_usd=by_name[_PROFIT].get(day_ms),
        loss_usd=by_name[_LOSS].get(day_ms),
        cdd=by_name[_CDD].get(day_ms),
    )


def _iso(ts_ms: int) -> str:
    day: date = datetime.fromtimestamp(ts_ms / _MS_PER_S, UTC).date()
    return day.isoformat()


class BitviewCollector:
    """链上日度值采集器。"""

    def __init__(
        self,
        http: HttpClient,
        clock: Clock,
        rules: OnchainRules,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        self._http = http
        self._clock = clock
        self._rules = rules
        self._url = f"{base_url.rstrip('/')}{_PATH}"

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch_daily(self, days: int | None = None) -> tuple[OnchainDay, ...]:
        """最近 `days` 个**已定稿**的 UTC 日，升序；缺省取规则里的例行天数。

        首次启动要算 90 日分位与因子基线时传更大的值补历史（仍是一次请求）。对方数据落后时
        返回的天数会少于 `days`，不补齐也不外推。

        Raises:
            ValueError: `days` 超出 1–4000。
            netkit.CollectorError: 请求失败，或响应结构与核对过的不一致。
        """
        count = self._rules.fetch_days if days is None else days
        if not 1 <= count <= _MAX_DAYS:
            raise ValueError(f"days 必须在 1–{_MAX_DAYS} 之间: {count}")
        now_ms = self._clock.now_ms()
        settled_ms = now_ms - self._rules.publish_delay_h * _HOUR_MS
        end_ms = settled_ms // _DAY_MS * _DAY_MS
        start_ms = end_ms - count * _DAY_MS
        body: Any = await self._http.get_json(
            self._url,
            {
                "series": ",".join(_SERIES),
                "index": _INDEX,
                "start": _iso(start_ms),
                "end": _iso(end_ms),
            },
            group=GROUP,
        )
        fetched = tuple(day for day in parse_bulk(body, start_ms) if day.day_ms < end_ms)
        self._report(fetched, end_ms, now_ms)
        return fetched

    def _report(self, days: Sequence[OnchainDay], end_ms: int, now_ms: int) -> None:
        last_end = days[-1].end_ms
        _log.info("onchain_fetched", source=SOURCE, points=len(days),
                  last_day=_iso(days[-1].day_ms),
                  age_h=round((now_ms - last_end) / _HOUR_MS, 1))  # fmt: skip
        if last_end < end_ms:
            _log.warning("onchain_lagging", last_day=_iso(days[-1].day_ms),
                         expected=_iso(end_ms - _DAY_MS))  # fmt: skip


def build_bitview(
    deps: MacroHttp, rules: OnchainRules, *, cycle_s: int, base_url: str = DEFAULT_BASE_URL
) -> BitviewCollector:
    """按配置组装（健康源名 `bitview.rest`）。"""
    http = build_macro_http(deps, SOURCE, source="bitview.rest", cycle_s=cycle_s)
    return BitviewCollector(http, deps.clock, rules, base_url)
