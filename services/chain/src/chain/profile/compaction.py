"""做市地址较早的成交明细折成按小时的汇总（P6 规格 4.4）：每次清理过期行之后跑一遍。

一次只折一个地址的一天：读与算在写事务之外，写事务只插几百行、删几千行，不长时间占着写锁。
折叠点就是进度：中断、重启、重复执行、与画像增量撞上都不要紧，没折成的下一遍接着折。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Final

from chain.ports import ChainStore
from chain.profile.folding import fold_hours
from common.logging import get_logger
from contract import addr_id

__all__ = ["Folded", "fold_market_makers"]

_log = get_logger(__name__)
_DAY_MS: Final = 86_400_000


@dataclass(frozen=True, slots=True)
class Folded:
    """折掉了多少明细、写下了多少行汇总。"""

    fills_n: int = 0
    hours_n: int = 0

    def __add__(self, other: Folded) -> Folded:
        return Folded(self.fills_n + other.fills_n, self.hours_n + other.hours_n)


def fold_market_makers(
    store: ChainStore, *, window_days: int, detail_days: float, now_ms: int
) -> Folded:
    """把做市地址 `detail_days` 天以前的明细折掉；按 UTC 天对齐，不足一天的留着。

    只看 `window_days` 这个窗口判出来的标签；后来不再是做市的，已经折掉的不还原，也不再接着折。

    Args:
        detail_days: 至少留几天明细，从画像取到的时刻往回数：那之前的明细都已经取全了。

    Raises:
        chain.errors.StorageError: 读写库失败；已经折完的不受影响。
    """
    started_s, total, addresses = time.monotonic(), Folded(), 0
    for profile in store.profiles(window_days):
        if profile.tag != "mm":
            continue
        complete_ms = min(profile.as_of_ms, profile.cursor_ms, now_ms)
        done = _fold_address(store, profile.address, _day(complete_ms - detail_days * _DAY_MS))
        addresses += done.fills_n > 0
        total += done
    _log.info(
        "hl_fills_folded", addresses=addresses, fills=total.fills_n, hours=total.hours_n,
        took_ms=round((time.monotonic() - started_s) * 1000),
    )  # fmt: skip
    return total


def _day(ts_ms: float) -> int:
    return int(ts_ms // _DAY_MS) * _DAY_MS


def _fold_address(store: ChainStore, address: str, cut_ms: int) -> Folded:
    """从最早的一天起逐天折到 `cut_ms`；期间有人写过这段明细就停下，留给下一遍。"""
    total = Folded()
    while True:
        oldest_ms = store.oldest_fill_ms(address)
        if oldest_ms is None or oldest_ms >= cut_ms:
            return total
        to_ms = _day(oldest_ms) + _DAY_MS
        history = store.fill_history(address, 0, to_ms)
        hours, fills_n = fold_hours(history), len(history.fills)
        if not store.fold_fills(
            address, hours, from_ms=history.folded_to_ms, to_ms=to_ms, fills_n=fills_n
        ):
            return total
        total += Folded(fills_n, len(hours))
        _log.debug("hl_fills_day_folded", addr=addr_id(address), to_ms=to_ms, fills=fills_n,
                   hours=len(hours))  # fmt: skip
