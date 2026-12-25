"""OKX V5（USDT 永续）：OI 历史、三种多空比、主动买卖量、强平单、维持保证金档位。

依据官方文档（www.okx.com/docs-v5，2026-12-23 核对）与同日实测：

- `rubik/stat/contracts/open-interest-history`（10 次 / 2 秒）、三个多空比与
  `rubik/stat/taker-volume-contract`（5 次 / 2 秒，均按 IP + 合约）：`limit` ≤ 100，降序；
  `begin` / `end` 都是**开区间**；只能取最近 1,440 条（5m 五天、1H 六十天），更早返回空数组。
  行的时刻语义与换算见 `okx_parse`。
- 「精英」（top trader）= 持仓价值最大的前 5% 用户。
- `public/position-tiers`（10 次 / 2 秒）：全仓与逐仓两张表实测相同，取全仓。
- `public/liquidation-orders`：`after` 为开区间、按 `ts` 降序翻页，约保留 1 天，不是全量。
  **该 REST 接口 2023 年 4 月已从官方文档下架**（更新日志称改用 WS 频道），实测仍可用；限流额度
  查不到，按最保守的公共额度请求。它随时可能停用，失败只影响强平单这一项。
  `bkPx` 现行文档（WS 频道）写作「与系统强平账户成交的价格」，按字段名记为破产价。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from chain.collectors.cex import okx_parse
from chain.collectors.cex.grid import STEP_MS, data_res
from chain.collectors.cex.okx_api import (
    GROUP_PUBLIC,
    GROUP_RUBIK,
    ContractSizes,
    OkxApi,
    swap_id,
)
from chain.collectors.cex.parsing import as_mapping, need_positive
from chain.collectors.cex.rest_base import CexRestBase, HistoryQuery, RestDeps
from chain.domain import (
    CexVenue,
    DataRes,
    LiqOrder,
    MmrTier,
    OiPoint,
    RatioKind,
    RatioPoint,
    TakerPoint,
)
from netkit import CollectorError, ResponseFormatError

__all__ = ["OkxRest"]

_CONTRACTS: Final = "/api/v5/rubik/stat/contracts"
_P_OI: Final = f"{_CONTRACTS}/open-interest-history"
_P_TAKER: Final = "/api/v5/rubik/stat/taker-volume-contract"
_P_LIQ: Final = "/api/v5/public/liquidation-orders"
_P_TIERS: Final = "/api/v5/public/position-tiers"
_P_MARK: Final = "/api/v5/public/mark-price"
_RATIOS: Final[Mapping[RatioKind, str]] = MappingProxyType(
    {
        "top_position": f"{_CONTRACTS}/long-short-position-ratio-contract-top-trader",
        "top_account": f"{_CONTRACTS}/long-short-account-ratio-contract-top-trader",
        "all_account": f"{_CONTRACTS}/long-short-account-ratio-contract",
    }
)
_PERIOD: Final[Mapping[DataRes, str]] = MappingProxyType({"5m": "5m", "1h": "1H"})
_PAGE: Final = 100
_MAX_ROWS: Final = 1_440
_UNIT_BASE: Final = 0
_MAX_LIQ_PAGES: Final = 500
_TAKER_SETTLE_MS: Final = 150_000
"""主动买卖量在周期结束后还会补计：60 秒时最多比定稿少三分之一，多数约 120 秒后稳定；
也有到 18 分钟才补全的，所以用之前还要与 K 线成交量比（`settled_taker`）。"""


class OkxRest(CexRestBase):
    """OKX 的全部能力：`OiHistorySource`、`RatioSource`、`TakerVolumeSource`、
    `LiqOrderSource`、`MmrTierSource`。"""

    venue: CexVenue = "okx"

    def __init__(self, deps: RestDeps) -> None:
        super().__init__(deps)
        self._api = OkxApi(deps.http, deps.base_url)
        self._sizes = ContractSizes(self._api, deps.quote)

    @property
    def ratio_kinds(self) -> frozenset[str]:
        """三种都有。"""
        return frozenset(_RATIOS)

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[OiPoint]:
        """5m 只有约 5 天、1h 约 60 天；返回单边。"""
        grain = data_res(res)
        step_ms = STEP_MS[grain]

        async def fetch(lo: int, hi: int) -> list[OiPoint]:
            rows = await self._stat(_P_OI, symbol, grain, lo - step_ms, hi - step_ms)
            return okx_parse.parse_oi(
                rows,
                symbol,
                grain,
                step_ms=step_ms,
                now_ms=self._clock.now_ms(),
                factor=self._factor,
            )

        return await self._history(self._query("oi", symbol, start_ms, end_ms, grain), fetch)

    async def fetch_ratios(
        self, symbol: str, kind: str, start_ms: int, end_ms: int, period: str
    ) -> list[RatioPoint]:
        """「精英」持仓 / 账户与全体账户；比值已换算成占比。"""
        typed = self._require_kind(kind, tuple(_RATIOS))
        grain = data_res(period)
        step_ms = STEP_MS[grain]

        async def fetch(lo: int, hi: int) -> list[RatioPoint]:
            rows = await self._stat(_RATIOS[typed], symbol, grain, lo - step_ms, hi - step_ms)
            return okx_parse.parse_ratios(
                rows, symbol, typed, grain, step_ms=step_ms, now_ms=self._clock.now_ms()
            )

        query = self._query(f"ratio.{typed}", symbol, start_ms, end_ms, grain)
        return await self._history(query, fetch)

    async def fetch_taker(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[TakerPoint]:
        """币数量口径；进行中的、结束不到 150 秒的周期不返回。
        返回的也可能还没收全，见 `_TAKER_SETTLE_MS`。"""
        grain = data_res(res)
        step_ms = STEP_MS[grain]

        async def fetch(lo: int, hi: int) -> list[TakerPoint]:
            rows = await self._stat(_P_TAKER, symbol, grain, lo, hi, {"unit": _UNIT_BASE})
            settled_ms = self._clock.now_ms() - _TAKER_SETTLE_MS
            return okx_parse.parse_taker(rows, symbol, grain, step_ms=step_ms, now_ms=settled_ms)

        return await self._history(self._query("taker", symbol, start_ms, end_ms, grain), fetch)

    async def fetch_liq_orders(self, symbol: str, since_ms: int) -> list[LiqOrder]:
        """从最新往回翻，直到越过 `since_ms` 或没有更多。"""
        face = await self._sizes.face_base(symbol)
        inst_id = swap_id(symbol, self._quote)
        found: dict[LiqOrder, None] = {}
        after: int | None = None
        pages = 0
        while True:
            pages += 1
            if pages > _MAX_LIQ_PAGES:
                raise CollectorError(f"{_P_LIQ}: 翻了 {_MAX_LIQ_PAGES} 页仍未到头，分页可能失效")
            rows = await self._liq_page(symbol, after)
            orders = okx_parse.parse_liq_orders(rows, symbol, inst_id, face_base=face)
            fresh = [order for order in orders if order not in found]
            found = {**found, **dict.fromkeys(fresh)}
            if not orders:
                break
            oldest = min(order.ts_ms for order in orders)
            if oldest < since_ms:
                break
            # `after` 是开区间：下一页从 oldest + 1 起，免得漏掉恰好同一毫秒、被页边切开的单。
            after = oldest + 1 if fresh else oldest
        result = sorted(
            (order for order in found if order.ts_ms >= since_ms),
            key=lambda o: (o.ts_ms, o.side, o.price, o.size_base),
        )
        self._log.info(
            "liq_orders_fetched",
            symbol=symbol,
            since_ms=since_ms,
            pages=pages,
            orders=len(result),
            first_ms=result[0].ts_ms if result else None,
        )
        return result

    async def fetch_mmr_tiers(self, symbol: str) -> list[MmrTier]:
        """名义额上限按当时标记价折算，会随价格略有变化。"""
        params = {
            "instType": "SWAP",
            "tdMode": "cross",
            "instFamily": f"{symbol}-{self._quote}",
        }
        rows = await self._api.rows(_P_TIERS, params, group=GROUP_PUBLIC)
        tiers = okx_parse.parse_tiers(
            rows,
            symbol,
            face_base=await self._sizes.face_base(symbol),
            mark_price=await self._mark_price(symbol),
            as_of_ms=self._clock.now_ms(),
        )
        self._log.info("mmr_tiers_fetched", symbol=symbol, tiers=len(tiers))
        return tiers

    # ------------------------------------------------------------ 内部
    def _query(
        self, what: str, symbol: str, start_ms: int, end_ms: int, res: DataRes
    ) -> HistoryQuery:
        max_age_ms = _MAX_ROWS * STEP_MS[res]
        return HistoryQuery(what, symbol, start_ms, end_ms, res, _PAGE, max_age_ms)

    async def _stat(
        self,
        path: str,
        symbol: str,
        res: DataRes,
        lo: int,
        hi: int,
        extra: Mapping[str, str | int] = MappingProxyType({}),
    ) -> list[Any]:
        """统计接口一页：周期起点 ∈ `[lo, hi)`（`begin` / `end` 都是开区间）。"""
        params = {
            "instId": swap_id(symbol, self._quote),
            "period": _PERIOD[res],
            "begin": lo - 1,
            "end": hi,
            "limit": _PAGE,
            **extra,
        }
        return await self._api.rows(path, params, group=GROUP_RUBIK)

    async def _liq_page(self, symbol: str, after: int | None) -> list[Any]:
        params: dict[str, str | int] = {
            "instType": "SWAP",
            "instFamily": f"{symbol}-{self._quote}",
            "state": "filled",
            "limit": _PAGE,
        }
        if after is not None:
            params = {**params, "after": after}
        return await self._api.rows(_P_LIQ, params, group=GROUP_PUBLIC)

    async def _mark_price(self, symbol: str) -> float:
        params = {"instType": "SWAP", "instId": swap_id(symbol, self._quote)}
        rows = await self._api.rows(_P_MARK, params, group=GROUP_PUBLIC)
        if len(rows) != 1:
            raise ResponseFormatError(f"{_P_MARK}: 没有返回唯一的标记价")
        return need_positive(as_mapping(rows[0], _P_MARK).get("markPx"), _P_MARK)
