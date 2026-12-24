"""把一段时间里的公开成交逐页取回来，累加成逐分钟的主动买卖量。

接口只能按成交编号往回翻，没有按时刻查询：先用已知的「编号 ↔ 时刻」插值，单笔单笔地试，找到紧挨着
窗口末尾之后的那一笔，再从它往回翻到窗口开头之前。编号逐一 +1，所以每一页都要正好接上：
「这几分钟一笔不少」靠的就是它，而不是翻了多少页。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from common.logging import get_logger
from market.domain_p6 import TradePrint
from market.ports_p6 import TradeHistorySource
from market.runtime.trade_fill_plan import MinuteFlow
from market.runtime.tuning import floor_minute

__all__ = ["Tape", "TapeError", "TapeReader"]

_log = get_logger(__name__)
_FIRST_ID: Final = 1
_BISECT_EVERY: Final = 3


class TapeError(Exception):
    """这一段的成交拿不全：编号断开、窗口之后还没有成交、超过页数上限。重试前先放一放。"""


@dataclass(frozen=True, slots=True)
class _Anchor:
    """已知的一笔：编号与时刻。"""

    trade_id: int
    ts_ms: int


@dataclass(frozen=True, slots=True)
class Tape:
    """取回的一段。

    Attributes:
        first_id / last_id: 窗口内的成交编号范围；一笔都没有时为夹着窗口的那两笔。
        flows: 逐分钟的量；没有成交的分钟不在里面。
        requests: 用了多少次请求（含定位）。
    """

    first_id: int
    last_id: int
    trades: int
    flows: Mapping[int, MinuteFlow]
    requests: int


def _add(flows: dict[int, MinuteFlow], prints: Iterable[TradePrint]) -> None:
    for item in prints:
        open_ms = floor_minute(item.ts_ms)
        flow = flows.get(open_ms, MinuteFlow())
        buy, sell = (item.base, 0.0) if item.taker_buy else (0.0, item.base)
        flows[open_ms] = MinuteFlow(flow.buy_base + buy, flow.sell_base + sell, flow.trades + 1)


def _check_page(page: Sequence[TradePrint], before_id: int, limit: int) -> None:
    """一页必须正好是 `before_id` 之前的连续 `limit` 笔（到历史第一笔为止）。"""
    first = max(before_id - limit, _FIRST_ID)
    if [item.trade_id for item in page] != list(range(first, before_id)):
        got = f"{page[0].trade_id}–{page[-1].trade_id} 共 {len(page)} 笔" if page else "空页"
        raise TapeError(f"成交编号不连续：应为 {first}–{before_id - 1}，实际 {got}")


class TapeReader:
    """按时间窗口取成交。记得见过的「编号 ↔ 时刻」，相邻窗口不用重新找起点。"""

    def __init__(
        self,
        source: TradeHistorySource,
        symbol: str,
        *,
        page: int,
        parallel: int,
        slack_ms: int = 60_000,
        edge_ms: int = 5_000,
        probe_rate_per_s: float = 15.0,
        max_probes: int = 40,
        max_pages: int = 2_000,
        max_anchors: int = 64,
    ) -> None:
        """
        Args:
            slack_ms: 起始那一笔比窗口末尾最多晚多少，再近就不值得多试一次了。
            edge_ms: 两端各多翻一点：成交时刻随编号递增，但相邻几笔可能差几毫秒颠倒。
            probe_rate_per_s: 手上只有一个已知点时，先按每秒这么多笔估。
            max_pages: 一个窗口最多翻多少页，防止定位出错时无止境地翻下去。
        """
        self._source = source
        self._symbol = symbol
        self._page = page
        self._parallel = parallel
        self._slack_ms = slack_ms
        self._edge_ms = edge_ms
        self._probe_rate_per_ms = probe_rate_per_s / 1000
        self._max_probes = max_probes
        self._max_pages = max_pages
        self._max_anchors = max_anchors
        self._anchors: tuple[_Anchor, ...] = ()
        self._requests = 0

    async def read(self, start_ms: int, end_ms: int) -> Tape:
        """取回 `[start_ms, end_ms)` 的全部成交。

        Raises:
            TapeError: 拿不全。
            netkit.CollectorError: 请求失败。
        """
        self._requests = 0
        top = await self._locate(end_ms + self._edge_ms)
        flows: dict[int, MinuteFlow] = {}
        first_id, last_id = await self._collect(top, start_ms, end_ms, flows)
        trades = sum(flow.trades for flow in flows.values())
        return Tape(first_id, last_id, trades, MappingProxyType(flows), self._requests)

    async def _fetch(self, before_id: int | None, limit: int) -> tuple[TradePrint, ...]:
        self._requests += 1
        return await self._source.fetch_trades_before(self._symbol, before_id, limit)

    def _remember(self, *anchors: _Anchor) -> None:
        fresh = tuple(anchor for anchor in anchors if anchor not in self._anchors)
        self._anchors = (*self._anchors, *fresh)[-self._max_anchors :]

    async def _latest(self, target_ms: int) -> _Anchor:
        page = await self._fetch(None, 1)
        if not page or page[-1].ts_ms < target_ms:
            raise TapeError("窗口之后还没有更晚的成交，证明不了已经给全")
        latest = _Anchor(page[-1].trade_id, page[-1].ts_ms)
        self._remember(latest)
        return latest

    async def _locate(self, target_ms: int) -> _Anchor:
        """找一笔不早于 `target_ms`、且尽量靠近它的成交。"""
        later = [anchor for anchor in self._anchors if anchor.ts_ms >= target_ms]
        earlier = [anchor for anchor in self._anchors if anchor.ts_ms < target_ms]
        hi = min(later, key=lambda a: a.trade_id) if later else await self._latest(target_ms)
        lo = max(earlier, key=lambda a: a.trade_id) if earlier else None
        for step in range(self._max_probes):
            if hi.ts_ms - target_ms <= self._slack_ms:
                return hi
            if lo is not None and hi.trade_id - lo.trade_id <= 1:
                return hi  # 两笔之间没有别的成交：那段时间没人成交
            guess = self._guess(lo, hi, target_ms, step)
            page = await self._fetch(guess + 1, 1)
            if not page or page[-1].trade_id != guess:
                raise TapeError(f"成交编号不连续：取不到第 {guess} 笔")
            found = _Anchor(guess, page[-1].ts_ms)
            self._remember(found)
            hi, lo = (found, lo) if found.ts_ms >= target_ms else (hi, found)
        raise TapeError(f"试了 {self._max_probes} 次仍没找到窗口末尾")

    def _guess(self, lo: _Anchor | None, hi: _Anchor, target_ms: int, step: int) -> int:
        """下一次试哪个编号。两头都有就插值，隔几次折半一次，免得成交疏密不匀时原地打转。"""
        aim_ms = target_ms + self._slack_ms // 2
        if lo is None:
            if hi.trade_id <= _FIRST_ID:
                raise TapeError("窗口早于历史上的第一笔成交")
            span = max(1, round((hi.ts_ms - aim_ms) * self._probe_rate_per_ms)) * 2**step
            return max(_FIRST_ID, hi.trade_id - span)
        gap = hi.trade_id - lo.trade_id
        if step % _BISECT_EVERY == _BISECT_EVERY - 1:
            guess = lo.trade_id + gap // 2
        else:
            guess = lo.trade_id + round(gap * (aim_ms - lo.ts_ms) / (hi.ts_ms - lo.ts_ms))
        return min(max(guess, lo.trade_id + 1), hi.trade_id - 1)

    async def _pages(self, before_id: int) -> tuple[tuple[int, tuple[TradePrint, ...]], ...]:
        """并着取 `before_id` 之前的几页，新的在前。"""
        tops = [
            top
            for top in (before_id - i * self._page for i in range(self._parallel))
            if top > _FIRST_ID
        ]
        results = await asyncio.gather(
            *(self._fetch(top, self._page) for top in tops), return_exceptions=True
        )
        pages: list[tuple[int, tuple[TradePrint, ...]]] = []
        for top, result in zip(tops, results, strict=True):
            if isinstance(result, BaseException):
                raise result
            pages.append((top, result))
        return tuple(pages)

    async def _collect(
        self, top: _Anchor, start_ms: int, end_ms: int, flows: dict[int, MinuteFlow]
    ) -> tuple[int, int]:
        """从 `top` 往回翻到窗口开头之前，累加进 `flows`，返回窗口内的编号范围。"""
        before_id, first_id, last_id = top.trade_id, top.trade_id, _FIRST_ID
        for _ in range(0, self._max_pages, self._parallel):
            for expected, page in await self._pages(before_id):
                _check_page(page, expected, self._page)
                inside = [item for item in page if start_ms <= item.ts_ms < end_ms]
                _add(flows, inside)
                if inside:
                    first_id = min(first_id, inside[0].trade_id)
                    last_id = max(last_id, inside[-1].trade_id)
                oldest = page[0]
                before_id = oldest.trade_id
                if oldest.ts_ms < start_ms - self._edge_ms or before_id <= _FIRST_ID:
                    self._remember(_Anchor(oldest.trade_id, oldest.ts_ms))
                    return (first_id, last_id) if flows else (before_id, top.trade_id)
        raise TapeError(f"翻了 {self._max_pages} 页还没到窗口开头")
