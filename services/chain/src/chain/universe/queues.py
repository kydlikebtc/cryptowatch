"""等待执行的地址队列（规格 5.1）：去重、先进先出，连同正在执行的地址一起管理。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import islice
from typing import Final

from chain.universe.types import QueueState, Task

__all__ = ["AddressQueue", "WorkQueues"]

_CENSUS_HEAD: Final = 160
_PROFILE_HEAD: Final = 8
"""每拍只看队首这么多个：一桶额度至多约 100 次轮询、10 次画像，多看也派不出去。"""


class AddressQueue:
    """已在队里的地址不会重复排队，也不改变原来的位次。"""

    def __init__(self, limit: int | None = None) -> None:
        """`limit` 为 None 不限长度。"""
        self._items: dict[str, None] = {}
        self._limit = limit

    def push(self, address: str) -> bool:
        """排到队尾；队列满了返回 False。已在队里视为成功。"""
        if address in self._items:
            return True
        if self._limit is not None and len(self._items) >= self._limit:
            return False
        self._items[address] = None
        return True

    def extend(self, addresses: Iterable[str]) -> None:
        """依次排到队尾。"""
        for address in addresses:
            self.push(address)

    def replace(self, addresses: Iterable[str]) -> None:
        """整队换掉。"""
        self._items = dict.fromkeys(addresses)

    def discard(self, address: str) -> None:
        """移出；不在队里则什么也不做。"""
        self._items.pop(address, None)

    def head(self, count: int) -> tuple[str, ...]:
        """队首至多 `count` 个，不移出。"""
        return tuple(islice(self._items, max(0, count)))

    def __contains__(self, address: object) -> bool:
        return address in self._items

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)


class WorkQueues:
    """调度器的全部队列。

    Attributes:
        events: 去抖到期、要因成交重拉的地址。
        probes: 等探测的新地址（有上限）。
        rescan: 断线补扫与种子核对，排在普查前面。
        census: 排行榜普查。
        profiles: 等画像增量的地址。
        polling: 正在请求账户状态的地址。
        profiling: 正在做画像增量的地址；同一时刻只做一个。
    """

    def __init__(self, probe_limit: int) -> None:
        self.events = AddressQueue()
        self.probes = AddressQueue(probe_limit)
        self.rescan = AddressQueue()
        self.census = AddressQueue()
        self.profiles = AddressQueue()
        self.polling: set[str] = set()
        self.profiling: set[str] = set()

    def state(self, *, with_profiles: bool) -> QueueState:
        """交给 `plan` 的快照。"""
        rescan = self.rescan.head(_CENSUS_HEAD)
        want_profiles = with_profiles and not self.profiling
        return QueueState(
            events=tuple(self.events),
            probes=tuple(self.probes),
            census=(*rescan, *self.census.head(_CENSUS_HEAD - len(rescan))),
            profiles=self.profiles.head(_PROFILE_HEAD) if want_profiles else (),
            in_flight=frozenset(self.polling),
        )

    def start(self, task: Task) -> None:
        """任务派发出去：移出队列、登记为进行中。一次轮询满足所有等着它的理由。"""
        if task.kind == "fills":
            self.profiles.discard(task.address)
            self.profiling.add(task.address)
            return
        self.drop(task.address)
        self.polling.add(task.address)

    def drop(self, address: str) -> None:
        """从各条轮询队列里移出。"""
        for queue in (self.events, self.probes, self.rescan, self.census):
            queue.discard(address)

    def set_profiles(self, addresses: Iterable[str]) -> None:
        """换一份待画像名单；正在做的不重复排。"""
        self.profiles.replace(a for a in addresses if a not in self.profiling)

    def polls_pending(self) -> bool:
        """有没有排着的或进行中的轮询。"""
        waiting = (self.events, self.probes, self.rescan, self.census, self.polling)
        return any(len(queue) > 0 for queue in waiting)

    def sizes(self) -> dict[str, int]:
        """各队列长度，给日志用。"""
        return {
            "events": len(self.events), "probes": len(self.probes),
            "rescan": len(self.rescan), "census": len(self.census),
            "profiles": len(self.profiles), "polling": len(self.polling),
            "profiling": len(self.profiling),
        }  # fmt: skip
