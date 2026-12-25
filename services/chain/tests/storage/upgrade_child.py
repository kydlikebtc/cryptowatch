"""升级到一半被 `kill -9` 的进程（只作为独立进程运行）。

用法：`python upgrade_child.py <库路径> <死在哪一步>`。信号发给自己，时机就能对准；进程没有机会做
任何收尾，与外面来一个 `kill -9` 相同。走到底都没死说明时机没对上，退出码为 0，由测试报错。
"""

from __future__ import annotations

import logging
import os
import signal
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from chain.storage import compact, fills_v3, open_store

BATCH_ROWS = 7


def _die(*_args: object, **_kwargs: object) -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def _on_call(target: Callable[..., Any], number: int, *, before: bool) -> Callable[..., Any]:
    """第 `number` 次调用时死掉：`before` 为真死在动手之前，否则死在做完、还没提交的时候。"""
    calls = 0

    def wrapped(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == number and before:
            _die()
        result = target(*args)
        if calls == number:
            _die()
        return result

    return wrapped


def _vacuum_halfway(raw: sqlite3.Connection, scratch: Path) -> None:
    del scratch
    raw.set_progress_handler(_die, 200)
    raw.execute("VACUUM")


def _vacuum_done(vacuum: Callable[..., None]) -> Callable[..., None]:
    def wrapped(raw: sqlite3.Connection, scratch: Path) -> None:
        vacuum(raw, scratch)
        _die()

    return wrapped


def _arrange(point: str) -> None:
    """把对应的函数换成会死的版本。"""
    move = fills_v3._move_batch
    if point == "start_uncommitted":
        compact.request_reclaim = _die  # 第一段事务里的最后一个动作
    elif point == "nothing_moved":
        fills_v3._move_batch = _on_call(move, 1, before=True)
    elif point == "batch_uncommitted":
        fills_v3._move_batch = _on_call(move, 3, before=False)
    elif point == "between_batches":
        fills_v3._move_batch = _on_call(move, 4, before=True)
    elif point == "before_vacuum":
        compact.exclusive = _die  # type: ignore[assignment]
    elif point == "vacuum_halfway":
        compact._vacuum = _vacuum_halfway
    elif point == "vacuum_done":
        compact._vacuum = _vacuum_done(compact._vacuum)
    else:
        raise SystemExit(f"没有这一步: {point}")


def main() -> None:
    logging.disable(logging.CRITICAL)
    path, point = sys.argv[1:]
    fills_v3._BATCH_ROWS = BATCH_ROWS  # type: ignore[misc]
    compact._WORTH_BYTES = 0  # type: ignore[misc]
    fills_v3._wait_until_alone = lambda *_: None  # 独占检查另有测试；这里只让 VACUUM 那一步用独占
    _arrange(point)
    open_store(f"sqlite:///{path}").close()


if __name__ == "__main__":
    main()
