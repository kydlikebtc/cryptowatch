"""欠着的正式格：已经轮到、面板还没算的 4 小时格。存在 `p4_kv`，重启不丢。

面板严格按整点取数，K 线与结构因子晚几轮算与准点算逐值相同。所以输入没到齐时把这一格记在账上就行，
不必赶在它过去之前凑合着算。持仓量例外：回补拖过几轮还没跑完时，补算不会一直等它（见 `p2.ledger`）。

等多久按「跑过几轮」数，不按墙上时间：醒着时一轮一分钟，两种数法一样；合着盖子的夜里一轮可能隔
一个多小时，按墙上时间算的话，补算还没走到就放弃了。另有一条只作兜底的上限 `MAX_OWED_MS`。

系统的钟往前跳过一轮，会记下一个还没到的格。它留在账上、不算在等，也不挡别的格，到了那时再按平常
的办；不当场划掉，是因为钟也可能是被往回拨了，那时「还没到」的恰恰是真欠着的。
"""

from __future__ import annotations

import json
from typing import Final

from market.p4.storage import P4Store
from quant.series import DAY_MS

__all__ = ["MAX_OWED_MS", "OWED_KEY", "OwedSlots", "is_stale", "owed_slots"]

OWED_KEY: Final = "panel.owed_slots"
MAX_OWED_MS: Final = 7 * DAY_MS
"""最多欠多久。1m 条能回补几十天，断网几天也补得齐，所以放得很宽；真正管用的是等满几轮。"""


def is_stale(slot_ms: int, now_ms: int) -> bool:
    """欠得太久，不再等了。"""
    return now_ms - slot_ms >= MAX_OWED_MS


def owed_slots(store: P4Store) -> tuple[int, ...]:
    """库里记着的欠账，升序。别的任务用它判断某一格的面板还会不会来。"""
    raw = store.kv_get(OWED_KEY)
    return () if raw is None else tuple(int(slot_ms) for slot_ms in json.loads(raw))


class OwedSlots:
    """只在计算线程里用。欠哪几格在库里，各等了几轮只在内存里：重启后重新数。"""

    def __init__(self, patience: int) -> None:
        """
        Args:
            patience: 一格最多等几轮。
        """
        self._patience = patience
        self._rounds: dict[int, int] = {}

    def slots(self, until_ms: int) -> tuple[int, ...]:
        """欠着的、不晚于 `until_ms` 的格，升序。"""
        return tuple(sorted(slot_ms for slot_ms in self._rounds if slot_ms <= until_ms))

    def load(self, store: P4Store) -> None:
        """接上重启之前的欠账。"""
        self._rounds = dict.fromkeys(owed_slots(store), 0)

    def add(self, store: P4Store, slot_ms: int, now_ms: int) -> None:
        """记上一格；已经记着的不动。"""
        if slot_ms not in self._rounds:
            self._save(store, {**self._rounds, slot_ms: 0}, now_ms)

    def pay(self, store: P4Store, slot_ms: int, now_ms: int) -> None:
        """这一格算完了。"""
        self._save(store, {k: n for k, n in self._rounds.items() if k != slot_ms}, now_ms)

    def tick(self, until_ms: int) -> None:
        """不晚于 `until_ms` 的格又等了一轮。"""
        self._rounds = {
            slot_ms: n + 1 if slot_ms <= until_ms else n for slot_ms, n in self._rounds.items()
        }

    def rounds(self, slot_ms: int) -> int:
        """这一格等了几轮，含本轮。"""
        return self._rounds[slot_ms]

    def overdue(self, slot_ms: int, now_ms: int) -> bool:
        """不再等了：有什么算什么。"""
        return self._rounds[slot_ms] >= self._patience or is_stale(slot_ms, now_ms)

    def _save(self, store: P4Store, rounds: dict[int, int], now_ms: int) -> None:
        store.kv_set(OWED_KEY, json.dumps(sorted(rounds)), now_ms)
        self._rounds = rounds
