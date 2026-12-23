"""Hyperliquid 采集器：`POST /info {"type": "metaAndAssetCtxs"}` 一次拿到全市场永续上下文。

官方文档（2026-12 核实）：
- 请求：`POST https://api.hyperliquid.xyz/info`，请求体 `{"type": "metaAndAssetCtxs"}`
  （可选 `dex`，缺省为第一个永续 dex，BTC 在其中）。
- 响应：`[meta, ctxs]`；`meta.universe[i]` 与 `ctxs[i]` 按下标一一对应，
  已下架的标的仍占位并带 `isDelisted: true`。
- `ctxs[i]` 字段都是数字字符串：`funding`（**每小时**费率的小数，文档：8 小时公式算出的费率
  每小时支付八分之一）、`openInterest`（标的币数量，**多空两侧之和**，见下）、`markPx`、`oraclePx`、
  `midPx`（可为 null）、`dayNtlVlm`（近 24h 名义成交额，美元）。
- `openInterest` 的单位与口径官方文档没写。按实时数据判断为双边：有持仓的合约折成最小下单单位后
  全部是偶数，而单边口径的场所约一半是奇数（依据见同目录 README）。`HlAssetCtx.oi_base` 保留原值，
  `HlAssetCtx.to_oi()` 换成通用快照时 ÷ 2 折成单边。
- 限流：每 IP 每分钟 1200 权重，本请求权重 20 → 持续速率上限 1 次 / 秒。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from market.collectors.alt.parsing import (
    PCT,
    as_list,
    as_mapping,
    check_symbol,
    non_negative,
    positive,
    to_float,
)
from market.domain import HlAssetCtx, SourceHealth, Venue
from netkit import ExchangeApiError, HttpClient, ResponseFormatError

__all__ = ["DEFAULT_BASE_URL", "GROUP_INFO", "MAX_RPS", "HyperliquidCollector", "parse_asset_ctx"]

_log = get_logger(__name__).bind(venue="hyperliquid")

DEFAULT_BASE_URL: Final = "https://api.hyperliquid.xyz"
GROUP_INFO: Final = "info"
# 官方限流：1200 权重 / 分钟 ÷ 本请求权重 20 ÷ 60 秒。
MAX_RPS: Final = 1.0
_PATH: Final = "/info"
_REQUEST_TYPE: Final = "metaAndAssetCtxs"
_RESPONSE_PARTS: Final = 2


class HyperliquidCollector:
    """`market.ports.HlCollector` 的实现。"""

    def __init__(self, http: HttpClient, clock: Clock, *, base_url: str = DEFAULT_BASE_URL) -> None:
        self._http = http
        self._clock = clock
        self._url = f"{base_url.rstrip('/')}{_PATH}"

    @property
    def venue(self) -> Venue:
        return "hyperliquid"

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch_asset_ctx(self, symbol: str) -> HlAssetCtx:
        """该标的永续的上下文（OI、每小时费率、标记价 / 预言机价）。

        Raises:
            ValueError: `symbol` 不是合法的 base 币种代号。
            ExchangeApiError: 该标的不在永续列表里（`unknown_symbol`）或已下架（`delisted`）。
            ResponseFormatError: 响应结构与文档不符，或必需的数值缺失 / 非法。
            netkit.CollectorError: 其余网络 / 限流失败。
        """
        sym = check_symbol(symbol)
        body = await self._http.get_json(self._url, {"type": _REQUEST_TYPE}, group=GROUP_INFO)
        ctx = parse_asset_ctx(body, sym, self._clock.now_ms())
        _log.info(
            "asset_ctx_fetched",
            symbol=sym,
            mark_price=ctx.mark_price,
            oracle_price=ctx.oracle_price,
            oi_two_sided_base=ctx.oi_base,
            funding_rate_pct=ctx.funding_rate_pct,
            has_mid=ctx.mid_price is not None,
        )
        return ctx


def parse_asset_ctx(body: object, symbol: str, ts_ms: int) -> HlAssetCtx:
    """从 `[meta, ctxs]` 里取出 `symbol` 的条目。接口不带时间戳，`ts_ms` 用取数时刻。"""
    parts = as_list(body, "metaAndAssetCtxs")
    if len(parts) != _RESPONSE_PARTS:
        raise ResponseFormatError(f"metaAndAssetCtxs: 期望 [meta, ctxs]，实际 {len(parts)} 项")
    universe = as_list(as_mapping(parts[0], "meta").get("universe"), "meta.universe")
    ctxs = as_list(parts[1], "ctxs")
    if len(universe) != len(ctxs):
        raise ResponseFormatError(
            f"metaAndAssetCtxs: universe（{len(universe)}）与 ctxs（{len(ctxs)}）长度不一致"
        )
    index = _find(universe, symbol)
    return _to_ctx(as_mapping(ctxs[index], f"ctxs[{index}]"), symbol, ts_ms)


def _find(universe: list[Any], symbol: str) -> int:
    for index, raw in enumerate(universe):
        entry = as_mapping(raw, f"meta.universe[{index}]")
        if entry.get("name") != symbol:
            continue
        if entry.get("isDelisted") is True:
            raise ExchangeApiError(f"Hyperliquid 永续 {symbol} 已下架", path=_PATH, code="delisted")
        return index
    raise ExchangeApiError(
        f"Hyperliquid 永续列表里没有 {symbol}", path=_PATH, code="unknown_symbol"
    )


def _to_ctx(ctx: Mapping[str, Any], symbol: str, ts_ms: int) -> HlAssetCtx:
    mark = positive(ctx.get("markPx"))
    oracle = positive(ctx.get("oraclePx"))
    oi_base = non_negative(ctx.get("openInterest"))
    funding = to_float(ctx.get("funding"))
    if mark is None or oracle is None or oi_base is None or funding is None:
        missing = [
            name
            for name, value in (
                ("markPx", mark),
                ("oraclePx", oracle),
                ("openInterest", oi_base),
                ("funding", funding),
            )
            if value is None
        ]
        raise ResponseFormatError(f"metaAndAssetCtxs: {symbol} 的 {missing} 缺失或非法")
    return HlAssetCtx(
        symbol=symbol,
        ts_ms=ts_ms,
        mark_price=mark,
        oracle_price=oracle,
        oi_base=oi_base,
        funding_rate_pct=funding * PCT,
        mid_price=positive(ctx.get("midPx")),
        day_volume_usd=non_negative(ctx.get("dayNtlVlm")),
    )
