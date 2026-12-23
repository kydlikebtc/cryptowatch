"""币安 U 本位统计接口：OI 历史与三种多空统计。

依据官方文档（developers.binance.com，U 本位行情 REST，2026-12-23 核对）与同日实测：

- `GET /futures/data/openInterestHist`、`topLongShortPositionRatio`、`topLongShortAccountRatio`、
  `globalLongShortAccountRatio`：权重 0，每 IP 1000 次 / 5 分钟；`limit` ≤ 500；只保留近 30 天，
  `startTime` 早于 30 天整个请求被拒（HTTP 400，-1130），所以窗口起点先收紧到保留期之内。
- `timestamp` 是**快照时刻**：1h 序列里 T 的值与 5m 序列里 T 的值逐一相等，也与同一时刻的
  实时 OI 接口相符。`startTime` / `endTime` 两端都含，窗口右端因此传 `hi - 1`。
- 点数超过 `limit` 时只返回较新的一端，所以每个窗口恰好不超过一页。
- 「大户」= 保证金余额前 20% 的用户。文档快照把两个 top 接口标成需要 API key，而实测匿名可用：
  收到 401 / 403 时单独记成「口径被拒」，不影响 OI 与全体账户口径。
- `sumOpenInterest` 是否单边文档没写（未核实），由规则文件的 `oi_side_factor` 换算。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Any, Final

from chain.collectors.cex.grid import MINUTE_MS, data_res
from chain.collectors.cex.parsing import as_list, as_mapping, need_int, need_positive, need_share
from chain.collectors.cex.rest_base import CexRestBase, HistoryQuery, RestDeps
from chain.domain import CexVenue, OiPoint, RatioKind, RatioPoint, SourceHealth
from netkit import HttpStatusError, Params

__all__ = ["BINANCE_FAPI_URL", "GROUP_ALL_RATIO", "GROUP_OI", "GROUP_TOP_RATIO", "BinanceRest"]

BINANCE_FAPI_URL: Final = "https://fapi.binance.com"
GROUP_OI: Final = "open_interest"
GROUP_TOP_RATIO: Final = "top_ratio"
GROUP_ALL_RATIO: Final = "all_ratio"

_P_OI: Final = "/futures/data/openInterestHist"
_RATIOS: Final[Mapping[RatioKind, tuple[str, str]]] = MappingProxyType(
    {
        "top_position": ("/futures/data/topLongShortPositionRatio", GROUP_TOP_RATIO),
        "top_account": ("/futures/data/topLongShortAccountRatio", GROUP_TOP_RATIO),
        "all_account": ("/futures/data/globalLongShortAccountRatio", GROUP_ALL_RATIO),
    }
)
_PAGE: Final = 500
_MAX_AGE_MS: Final = 30 * 24 * 60 * MINUTE_MS - 15 * MINUTE_MS
"""保留 30 天，再留 15 分钟余量：排队与重试期间窗口起点会继续变老。"""
_DENIED: Final = frozenset({401, 403})


class BinanceRest(CexRestBase):
    """`OiHistorySource` + `RatioSource`（三种口径）。"""

    venue: CexVenue = "binance"

    def __init__(self, deps: RestDeps) -> None:
        super().__init__(deps)
        self._denied: Mapping[str, int] = MappingProxyType({})

    @property
    def ratio_kinds(self) -> frozenset[str]:
        """三种都有。"""
        return frozenset(_RATIOS)

    def health(self) -> SourceHealth:
        """某个口径被拒（401 / 403）时立即为不可用，不等连续失败达到阈值。"""
        base = super().health()
        if not base.ok or not self._denied:
            return base
        detail = "、".join(f"{group} HTTP {code}" for group, code in sorted(self._denied.items()))
        return replace(base, ok=False, error=f"接口拒绝匿名访问（可能改为需要 API key）: {detail}")

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[OiPoint]:
        """5m 或 1h，保留 30 天；返回单边。"""
        grain = data_res(res)
        query = HistoryQuery("oi", symbol, start_ms, end_ms, grain, _PAGE, _MAX_AGE_MS)

        async def fetch(lo: int, hi: int) -> list[OiPoint]:
            rows = await self._rows(_P_OI, GROUP_OI, symbol, grain, lo, hi)
            return [
                OiPoint(
                    venue=self.venue,
                    symbol=symbol,
                    ts_ms=need_int(row.get("timestamp"), _P_OI),
                    oi_base=need_positive(row.get("sumOpenInterest"), _P_OI) * self._factor,
                    oi_usd=need_positive(row.get("sumOpenInterestValue"), _P_OI) * self._factor,
                    res=grain,
                )
                for row in rows
            ]

        return await self._history(query, fetch)

    async def fetch_ratios(
        self, symbol: str, kind: str, start_ms: int, end_ms: int, period: str
    ) -> list[RatioPoint]:
        """多头占比取接口的 `longAccount`（持仓口径下含义是多头持仓占比）。"""
        typed = self._require_kind(kind, tuple(_RATIOS))
        grain = data_res(period)
        path, group = _RATIOS[typed]
        query = HistoryQuery(f"ratio.{typed}", symbol, start_ms, end_ms, grain, _PAGE, _MAX_AGE_MS)

        async def fetch(lo: int, hi: int) -> list[RatioPoint]:
            rows = await self._rows(path, group, symbol, grain, lo, hi)
            return [
                RatioPoint(
                    venue=self.venue,
                    symbol=symbol,
                    kind=typed,
                    ts_ms=need_int(row.get("timestamp"), path),
                    period=grain,
                    long_share=need_share(row.get("longAccount"), path),
                )
                for row in rows
            ]

        return await self._history(query, fetch)

    # ------------------------------------------------------------ 内部
    async def _rows(
        self, path: str, group: str, symbol: str, period: str, lo: int, hi: int
    ) -> list[Mapping[str, Any]]:
        params: Params = {
            "symbol": self._pair(symbol),
            "period": period,
            "startTime": lo,
            "endTime": hi - 1,
            "limit": _PAGE,
        }
        try:
            body = await self._http.get_json(f"{self._base_url}{path}", params, group=group)
        except HttpStatusError as exc:
            self._note_denied(group, exc)
            raise
        if group in self._denied:
            self._log.info("cex_source_allowed_again", group=group)
            self._denied = MappingProxyType(
                {key: code for key, code in self._denied.items() if key != group}
            )
        return [as_mapping(row, path) for row in as_list(body, path)]

    def _note_denied(self, group: str, exc: HttpStatusError) -> None:
        if exc.status not in _DENIED:
            return
        self._denied = MappingProxyType({**self._denied, group: exc.status})
        self._log.error("cex_source_denied", group=group, path=exc.path, status=exc.status)
