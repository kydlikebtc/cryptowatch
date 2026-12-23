"""DefiLlama 采集器：稳定币总市值日度序列。

官方文档（api-docs.defillama.com，2026-12 核实）：
- 免费接口 `GET https://stablecoins.llama.fi/stablecoincharts/all`，不需要密钥，
  返回自 2017 年起的全部日度点（约 1.4 MB），没有按时间裁剪的参数。
- 每个点：`date`（UTC 00:00 的 Unix **秒**，字符串）、`totalCirculatingUSD`
  （按锚定币种分列的流通市值，已折成美元：peggedUSD、peggedEUR…）。
  稳定币总市值 = `totalCirculatingUSD` 各项之和。最后一个点是当天（数据仍在更新）。
- 限流：文档只写免费接口有限流（429 表示超限），没有给出具体数值；
  响应带 `cache-control: max-age=300`，本采集器按小时拉一次。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, cast

from common.clock import Clock
from common.logging import get_logger
from market.collectors.alt.parsing import as_list, to_float
from market.domain import SourceHealth, StablecoinCap, Venue
from netkit import HttpClient, ResponseFormatError

__all__ = ["DEFAULT_BASE_URL", "GROUP_PUBLIC", "DefiLlamaCollector", "parse_stablecoin_caps"]

_log = get_logger(__name__).bind(venue="defillama")

DEFAULT_BASE_URL: Final = "https://stablecoins.llama.fi"
GROUP_PUBLIC: Final = "public"
_PATH: Final = "/stablecoincharts/all"
_MS_PER_S: Final = 1000
# `market.domain.Venue` 没有收录 defillama（它不是交易场所）；协议要求返回 Venue，这里如实给出名字。
_VENUE: Final = cast("Venue", "defillama")


class DefiLlamaCollector:
    """`market.ports.MacroCollector` 的实现。"""

    def __init__(self, http: HttpClient, clock: Clock, *, base_url: str = DEFAULT_BASE_URL) -> None:
        self._http = http
        self._clock = clock
        self._url = f"{base_url.rstrip('/')}{_PATH}"

    @property
    def venue(self) -> Venue:
        return _VENUE

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch_stablecoin_caps(self, days: int) -> list[StablecoinCap]:
        """最近 `days` 个日度点，升序，最后一点是最新值（历史不足时有多少给多少）。

        算 7 日变化需要相隔 7 天的两个点，即 `days` 至少为 8。

        Raises:
            ValueError: `days` 不是正数。
            ResponseFormatError: 响应不是数组，或没有任何可用的点。
            netkit.CollectorError: 其余网络 / 限流失败。
        """
        if days <= 0:
            raise ValueError(f"days 必须为正数: {days}")
        body = await self._http.get_json(self._url, group=GROUP_PUBLIC)
        caps = parse_stablecoin_caps(body)
        recent = caps[-days:]
        _log.info(
            "stablecoin_caps_fetched",
            points=len(caps),
            returned=len(recent),
            last_ts_ms=recent[-1].ts_ms,
            last_total_usd=round(recent[-1].total_usd),
            age_ms=self._clock.now_ms() - recent[-1].ts_ms,
        )
        return recent


def parse_stablecoin_caps(body: object) -> list[StablecoinCap]:
    """解析全部日度点：按日期升序、同一天取后出现的；解析不了的点跳过并记日志。"""
    rows = as_list(body, "stablecoincharts")
    by_day: dict[int, StablecoinCap] = {}
    skipped = 0
    for row in rows:
        cap = _to_cap(row)
        if cap is None:
            skipped += 1
            continue
        by_day[cap.ts_ms] = cap
    if skipped:
        _log.warning("stablecoin_rows_skipped", skipped=skipped, total=len(rows))
    if not by_day:
        raise ResponseFormatError(f"stablecoincharts: {len(rows)} 行里没有可用的市值点")
    return [by_day[ts_ms] for ts_ms in sorted(by_day)]


def _to_cap(row: object) -> StablecoinCap | None:
    if not isinstance(row, dict):
        return None
    date_s = _to_seconds(row.get("date"))
    total = _total_usd(row.get("totalCirculatingUSD"))
    if date_s is None or total is None:
        return None
    return StablecoinCap(ts_ms=date_s * _MS_PER_S, total_usd=total)


def _to_seconds(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.isdigit():
        return int(value) or None
    return None


def _total_usd(value: object) -> float | None:
    """各锚定币种的美元市值之和；不是对象、没有任何有效数值或合计不为正时为 None。"""
    if not isinstance(value, dict):
        return None
    parts: Mapping[str, Any] = value
    amounts = [amount for amount in map(to_float, parts.values()) if amount is not None]
    total = sum(amounts)
    return total if amounts and total > 0 else None
