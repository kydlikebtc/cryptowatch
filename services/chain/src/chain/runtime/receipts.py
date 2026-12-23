"""输入回执：状态机走过的每一段当时少了哪些输入，好在后来补上时从零重建（规格 6.2 / 7.2）。

批次状态机与清算估算模型的游标只往前走，而它们的输入会**晚到**：行情服务停机后的回补、OI 历史的
补齐、OKX 的 1 小时主动买卖量。只看「最新一条到没到」就推进，缺的那段会永远留在结果里。所以：

- 推进时逐段清点条数，没给齐的记成 `Shortfall`，随状态一起落库；
- 每轮先核对这些欠账，任何一段后来多出了数据，就丢掉状态、从历史重建；
- 新出现的行情缺口先等一会儿（`GapGate`）：正在回补的话几分钟就齐了，不必先算错再重算。

只记没给齐的段，给齐的不会再变，所以平时核对几乎不花钱。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final, Literal

from chain.domain import CexVenue
from chain.runtime.tuning import DAY_MS, floor_to
from common.logging import get_logger

__all__ = ["GapGate", "InputKind", "Loader", "Receipt", "Shortfall", "count_spans", "find_filled"]

_log = get_logger(__name__)
_MERGE_MS: Final = DAY_MS

InputKind = Literal["bars", "mark", "oi", "taker"]
Loader = Callable[[CexVenue, int, int], Sequence[int]]
"""某所在 `[start_ms, end_ms)` 里有哪些时刻的数据（升序、不重复）。"""


@dataclass(frozen=True, slots=True)
class Shortfall:
    """已经走过的一段里，某种输入当时只有 `got` 条，少于应有的条数。"""

    kind: InputKind
    venue: CexVenue
    start_ms: int
    end_ms: int
    got: int


@dataclass(frozen=True, slots=True)
class Receipt:
    """一份状态的输入回执；`cursor_ms` 必须与状态的游标一致，否则两者不是同一次保存的。"""

    cursor_ms: int = 0
    short: tuple[Shortfall, ...] = ()

    def extended(self, found: Sequence[Shortfall], *, cursor_ms: int, since_ms: int) -> Receipt:
        """并入新一段的欠账；`since_ms` 之前的已经滑出窗口，不再核对。"""
        kept = [item for item in self.short if item.end_ms > since_ms]
        return Receipt(cursor_ms, tuple(_merged([*kept, *found])))


def _merged(items: Sequence[Shortfall]) -> list[Shortfall]:
    """同一种输入首尾相接的段合成一条（不跨 UTC 日），否则长期缺的输入会越攒越多。"""
    out: list[Shortfall] = []
    last: dict[tuple[InputKind, CexVenue], int] = {}
    for item in items:
        at = last.get((item.kind, item.venue))
        if at is not None and _joins(out[at], item):
            out[at] = replace(out[at], end_ms=item.end_ms, got=out[at].got + item.got)
            continue
        last[item.kind, item.venue] = len(out)
        out.append(item)
    return out


def _joins(left: Shortfall, right: Shortfall) -> bool:
    return left.end_ms == right.start_ms and floor_to(left.start_ms, _MERGE_MS) == floor_to(
        right.end_ms - 1, _MERGE_MS
    )


def count_spans(
    kind: InputKind,
    venue: CexVenue,
    moments: Sequence[int],
    *,
    start_ms: int,
    end_ms: int,
    step_ms: int,
    expected: int,
) -> list[Shortfall]:
    """把 `[start_ms, end_ms)` 按 `step_ms` 切段清点，返回不足 `expected` 条的段。"""
    found: list[Shortfall] = []
    lo = bisect_left(moments, start_ms)
    for open_ms in range(start_ms, end_ms, step_ms):
        hi = bisect_left(moments, open_ms + step_ms, lo)
        if hi - lo < expected:
            found.append(Shortfall(kind, venue, open_ms, open_ms + step_ms, hi - lo))
        lo = hi
    return found


def find_filled(receipt: Receipt, loaders: Mapping[InputKind, Loader]) -> Shortfall | None:
    """第一条后来多出了数据的欠账；没有为 None。

    Raises:
        chain.errors.MarketDbError, chain.errors.StorageError: 读库失败（本轮先不核对）。
    """
    for item in receipt.short:
        load = loaders.get(item.kind)
        if load is not None and len(load(item.venue, item.start_ms, item.end_ms)) > item.got:
            return item
    return None


@dataclass(slots=True)
class GapGate:
    """新缺口的等待：第一次看见后等 `hold_ms`，等不到就放行（之后补上了自会重建）。"""

    hold_ms: int
    _seen: dict[CexVenue, tuple[int, int]] = field(default_factory=dict)

    def limit(self, venue: CexVenue, gap_ms: int | None, end_ms: int, now_ms: int) -> int:
        """这次最多推进到哪。

        Args:
            gap_ms: 待推进区间里第一个缺口的起点；没有缺口为 None。
        """
        if gap_ms is None:
            self._seen.pop(venue, None)
            return end_ms
        known = self._seen.get(venue)
        if known is None or known[0] != gap_ms:
            known = (gap_ms, now_ms)
            self._seen[venue] = known
            _log.warning("market_gap_awaited", venue=venue, gap_ms=gap_ms, end_ms=end_ms,
                         hold_ms=self.hold_ms)  # fmt: skip
        if now_ms - known[1] < self.hold_ms:
            return min(gap_ms, end_ms)
        _log.warning("market_gap_skipped", venue=venue, gap_ms=gap_ms, end_ms=end_ms,
                     waited_ms=now_ms - known[1])  # fmt: skip
        return end_ms
