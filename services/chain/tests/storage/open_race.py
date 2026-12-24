"""并发首次开库的参赛进程（只作为独立进程运行）。

用法：`python open_race.py <编号>`。就绪后输出一行 `ready`；之后标准输入每来一行库路径，就打开它、
写一行读数、关闭，再输出一行结果：`ok`，或失败的原因。标准输入关闭即退出。
"""

from __future__ import annotations

import logging
import sys

from chain.domain import MetricPoint
from chain.errors import StorageError
from chain.storage import open_store
from chain.testing import NOW_MS


def open_and_write(path: str, index: int) -> str:
    """打开库、写一行、关闭；成功返回 `ok`，失败返回单行的错误文本。"""
    try:
        store = open_store(f"sqlite:///{path}")
        try:
            store.insert_metric_points([MetricPoint("race", "BTC", NOW_MS + index, 1.0, "v")])
        finally:
            store.close()
    except StorageError as exc:
        return str(exc).replace("\n", " ")
    return "ok"


def main() -> None:
    logging.disable(logging.CRITICAL)  # 标准输出只放结果，由父进程断言
    index = int(sys.argv[1])
    sys.stdout.write("ready\n")
    sys.stdout.flush()
    for line in sys.stdin:
        sys.stdout.write(f"{open_and_write(line.strip(), index)}\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
