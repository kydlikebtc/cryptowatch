"""此刻各线程与各异步任务停在哪一行，供看门狗退出前留下现场。

只写「模块.函数:行号」，不写文件路径：日志会被带出去排查问题，本机目录结构不该跟着走。
条数与层数都有上限，任务再多也只是一条日志。
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Collection
from itertools import islice
from types import FrameType
from typing import Final

__all__ = ["task_stacks", "thread_stacks"]

_MAX_FRAMES: Final = 25
_MAX_ENTRIES: Final = 40


def thread_stacks(*, skip: Collection[int] = ()) -> dict[str, list[str]]:
    """每个线程的调用栈，由外到内；层数超限时只留最里面的几层。`skip` 是不想要的线程编号。"""
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    found: dict[str, list[str]] = {}
    for ident, frame in islice(sys._current_frames().items(), _MAX_ENTRIES):
        if ident in skip:
            continue
        name = names.get(ident, f"thread-{ident}")
        found[name if name not in found else f"{name}#{ident}"] = _frames(frame)
    return found


def task_stacks(loop: asyncio.AbstractEventLoop | None) -> dict[str, list[str]]:
    """事件循环里还没结束的任务各自等在哪里，由外到内。可以从别的线程调用。"""
    if loop is None:
        return {}
    tasks = sorted(asyncio.all_tasks(loop), key=lambda task: task.get_name())
    return {task.get_name(): _awaiting(task.get_coro()) for task in tasks[:_MAX_ENTRIES]}


def _frames(frame: FrameType | None) -> list[str]:
    lines: list[str] = []
    while frame is not None and len(lines) < _MAX_FRAMES:
        lines.append(_where(frame))
        frame = frame.f_back
    return lines[::-1]


def _awaiting(waiting: object) -> list[str]:
    """顺着 await 一层层往里走；最里面不是协程时（多半是 Future）写它的类型名。"""
    lines: list[str] = []
    while waiting is not None and len(lines) < _MAX_FRAMES:
        frame = _first_attr(waiting, ("cr_frame", "gi_frame", "ag_frame"))
        if not isinstance(frame, FrameType):
            lines.append(type(waiting).__name__)
            break
        lines.append(_where(frame))
        waiting = _first_attr(waiting, ("cr_await", "gi_yieldfrom", "ag_await"))
    return lines


def _first_attr(owner: object, names: tuple[str, ...]) -> object:
    return next((getattr(owner, name) for name in names if hasattr(owner, name)), None)


def _where(frame: FrameType) -> str:
    module = frame.f_globals.get("__name__", "?")
    return f"{module}.{frame.f_code.co_qualname}:{frame.f_lineno}"
