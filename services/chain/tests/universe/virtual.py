"""假时间的事件循环：没有就绪任务时直接跳到下一个定时器，`asyncio.sleep` 不真的等。

线程池改为就地执行，结果因此是确定的。
"""

from __future__ import annotations

import asyncio
import selectors
from collections.abc import Callable, Coroutine
from concurrent.futures import Executor
from typing import Any

from chain.testing import NOW_MS

__all__ = ["LoopClock", "run_virtual"]


class _SkippingSelector(selectors.DefaultSelector):
    """要等多久就把循环的时间拨多久。"""

    def __init__(self) -> None:
        super().__init__()
        self.now_s = 0.0

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        if timeout is None:
            raise RuntimeError("所有任务都在等，且没有任何定时器：死锁")
        self.now_s += max(0.0, timeout)
        return super().select(0)


class _VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self._skipping = _SkippingSelector()
        super().__init__(self._skipping)

    def time(self) -> float:
        return self._skipping.now_s

    def run_in_executor[*Ts, R](
        self, executor: Executor | None, func: Callable[[*Ts], R], *args: *Ts
    ) -> asyncio.Future[R]:
        future: asyncio.Future[R] = self.create_future()
        try:
            future.set_result(func(*args))
        except Exception as exc:
            future.set_exception(exc)
        return future


class LoopClock:
    """满足 `common.clock.Clock`：读当前循环的假时间。

    Attributes:
        shift_ms: 墙钟比循环时间多走了多少。系统睡眠时循环时间不走、墙钟照走，测试里加上睡掉的
            时长就是「刚醒来」；减就是墙钟被往回拨。
    """

    def __init__(self) -> None:
        self.shift_ms = 0

    def now_ms(self) -> int:
        return NOW_MS + self.shift_ms + round(asyncio.get_running_loop().time() * 1000)


def run_virtual[T](main: Coroutine[Any, Any, T]) -> T:
    """在假时间里跑完一个协程。"""
    with asyncio.Runner(loop_factory=_VirtualLoop) as runner:
        return runner.run(main)
