"""`HlInfoSource` 的实现：`POST /info` 的三个只读查询（规格 2.1、4.2）。

官方文档（2026-12-23 核对）：
- 地址 `https://api.hyperliquid.xyz/info`；每 IP 每分钟 1200 权重：`clearinghouseState` 2，
  其余 20；成交明细另按每返回 20 条加一次附加权重。响应头里没有余量，只能自己记账。
- `userFillsByTime`：起止时刻**都含端点**；一次最多 2000 条、只保留最近 10,000 条；翻页用最后一条的
  时刻作下一页的起点。通用说明里「时间范围查询只返回 500 个元素或区块」对它不适用
  （实测 759 条、684 个不同时刻一次返回完整）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any, Final

from chain.collectors.hl.parse_info import parse_account, parse_fills, parse_meta_ctx
from chain.collectors.hl.transport import InfoHealth
from chain.collectors.hl.values import check_address, check_symbol
from chain.domain import HlAccountState, HlCtx, HlFill, SourceHealth
from chain.ports import HlBudget
from chain.rules.hl_universe import WeightRules
from common.clock import Clock
from common.logging import get_logger
from contract import addr_id
from netkit import HttpClient, HttpStatusError, ResponseFormatError

__all__ = ["DEFAULT_BASE_URL", "FILLS_PAGE_MAX", "HlInfoClient"]

_log = get_logger(__name__)

DEFAULT_BASE_URL: Final = "https://api.hyperliquid.xyz"
FILLS_PAGE_MAX: Final = 2000
"""`userFillsByTime` 单次最多返回的条数；返回数小于它就说明这个时间窗已经取完。"""
_MAX_PAGES: Final = 50
"""翻页的保险丝：接口最多保留 10,000 条，正常不超过 6 页。"""
_ACCOUNT: Final = "clearinghouseState"
_FILLS: Final = "userFillsByTime"
_CTX: Final = "metaAndAssetCtxs"
_CTX_CATEGORY: Final = "cold"

FillKey = tuple[int, int, int]


class HlInfoClient:
    """info 客户端；每次出网先过 `HlBudget`，收到 429 立刻通知预算全体退避。"""

    def __init__(
        self,
        http: HttpClient,
        budget: HlBudget,
        weights: WeightRules,
        clock: Clock,
        health: InfoHealth,
        *,
        symbol: str,
        max_in_flight: int,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        """
        Args:
            http: 见 `transport.build_info_http`；它的并发上限不得小于 `max_in_flight`，
                否则拿到额度的请求会在里面排队，暂停期间才发出去。
            symbol: `fetch_account` 只保留这个标的的仓位。
            max_in_flight: 同时处理的请求数（含排队等额度的）。
        """
        self._http = http
        self._budget = budget
        self._weights = weights
        self._clock = clock
        self._health = health
        self._symbol = check_symbol(symbol)
        self._url = f"{base_url.rstrip('/')}/info"
        self._slots = asyncio.Semaphore(max_in_flight)

    def health(self) -> SourceHealth:
        """见 `HlInfoSource.health`。"""
        return self._health.snapshot(now_ms=self._clock.now_ms())

    async def aclose(self) -> None:
        """关闭连接池；可重复调用。"""
        await self._http.aclose()

    async def fetch_account(self, address: str, *, category: str) -> HlAccountState:
        """见 `HlInfoSource.fetch_account`。"""
        payload = {"type": _ACCOUNT, "user": check_address(address)}
        body = await self._post(payload, self._weights.account, category)
        state = self._parsed(_ACCOUNT, lambda: parse_account(body, address, self._symbol))
        _log.debug(
            "hl_account_fetched",
            addr=addr_id(address),
            category=category,
            positions=state.n_positions,
            size_base=state.positions[0].size_base if state.positions else 0.0,
        )
        return state

    async def fetch_fills(
        self, address: str, start_ms: int, end_ms: int, *, category: str
    ) -> list[HlFill]:
        """见 `HlInfoSource.fetch_fills`。同一毫秒的成交可能跨页，所以相邻两页重叠一毫秒再去重。"""
        check_address(address)
        found: dict[FillKey, HlFill] = {}
        cursor, pages = start_ms, 0
        while cursor < end_ms:
            if pages >= _MAX_PAGES:
                raise ResponseFormatError(f"{_FILLS}: 翻了 {pages} 页仍未取完")
            page = await self._fills_page(address, cursor, end_ms, category)
            pages += 1
            found = {**found, **{(f.ts_ms, f.tid, f.oid): f for f in page}}
            if len(page) < FILLS_PAGE_MAX:
                break
            cursor = _next_cursor(page, cursor)
        rows = [fill for fill in found.values() if start_ms <= fill.ts_ms < end_ms]
        _log.info(
            "hl_fills_fetched",
            addr=addr_id(address),
            category=category,
            start_ms=start_ms,
            end_ms=end_ms,
            pages=pages,
            rows=len(rows),
        )
        return sorted(rows, key=lambda fill: (fill.ts_ms, fill.tid))

    async def _fills_page(
        self, address: str, start_ms: int, end_ms: int, category: str
    ) -> list[HlFill]:
        payload: dict[str, str | int] = {
            "type": _FILLS,
            "user": address,
            "startTime": start_ms,
            "endTime": end_ms - 1,  # 接口的 endTime 含端点，端口约定右开
            "aggregateByTime": True,
        }
        body = await self._post(payload, self._weights.fills_page, category)
        await self._pay_extra(len(body) if isinstance(body, list) else 0, category)
        return self._parsed(_FILLS, lambda: parse_fills(body, address))

    async def _pay_extra(self, rows: int, category: str) -> None:
        """补记附加权重。满页要 100，桶容量调得比它小时分几次取：一次取超过容量会被预算拒绝。"""
        left = self._extra_weight(rows)
        capacity = max(1, int(self._budget.usage().capacity))
        while left > 0:
            part = min(left, capacity)
            await self._budget.acquire(part, category)
            left -= part

    def _extra_weight(self, rows: int) -> int:
        """附加权重：不足一档按一档算，宁可多记。"""
        per = self._weights.fills_extra_per_rows
        return (rows + per - 1) // per * self._weights.fills_extra

    async def fetch_ctx(self, symbol: str) -> HlCtx:
        """见 `HlInfoSource.fetch_ctx`。"""
        check_symbol(symbol)
        body = await self._post({"type": _CTX}, self._weights.ctx, _CTX_CATEGORY)
        now_ms = self._clock.now_ms()
        ctx = self._parsed(_CTX, lambda: parse_meta_ctx(body, symbol, now_ms))
        _log.info("hl_ctx_fetched", symbol=symbol, mark_price=ctx.mark_price, oi_base=ctx.oi_base)
        return ctx

    async def _post(self, payload: Mapping[str, str | int], cost: int, category: str) -> Any:
        """并发名额在排队等额度**之前**拿：拿到额度的请求随即出网，不会攒到暂停期里才发。"""
        async with self._slots:
            try:
                return await self._http.get_json(self._url, payload, group=category, cost=cost)
            except HttpStatusError as exc:
                self._health.endpoint_broken(str(payload["type"]), f"HTTP {exc.status}: 请求被拒绝")
                raise

    def _parsed[T](self, endpoint: str, parse: Callable[[], T]) -> T:
        try:
            result = parse()
        except ResponseFormatError as exc:
            self._health.endpoint_broken(endpoint, str(exc))
            _log.error("hl_response_invalid", endpoint=endpoint, error=str(exc))
            raise
        self._health.endpoint_ok(endpoint)
        return result


def _next_cursor(page: list[HlFill], cursor: int) -> int:
    """下一页的起点：最后一条的时刻；整页都在同一毫秒时强行前进一毫秒，免得原地打转。"""
    last_ms = max(fill.ts_ms for fill in page)
    if last_ms > cursor:
        return last_ms
    _log.warning("hl_fills_page_stuck", ts_ms=cursor, rows=len(page))
    return cursor + 1
