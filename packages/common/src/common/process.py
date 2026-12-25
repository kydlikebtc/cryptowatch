"""本进程占了多少内存：各服务写进状态文件，长期运行有没有涨看它。

常驻内存（RSS）是真正占着的物理内存，也是容器内存上限管的那个数。两种系统的读法与单位都不同，
这里统一换算成 MB（1024×1024 字节）。读不到为 None，不能写成 0。

不引入第三方库：Linux 读 `/proc/self/statm`，macOS 问系统库 `libproc`；峰值两边都用 `getrusage`。
"""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from common.logging import get_logger

__all__ = ["MemoryUsage", "memory_usage", "peak_rss_mb", "rss_mb"]

_log = get_logger(__name__)
_MB: Final = 1024 * 1024
_STATM: Final = Path("/proc/self/statm")
_PROC_PIDTASKINFO: Final = 4


@dataclass(frozen=True, slots=True)
class MemoryUsage:
    """现在的常驻内存与进程启动以来的峰值，MB；读不到为 None。"""

    rss_mb: float | None
    peak_rss_mb: float | None


class _TaskInfo(ctypes.Structure):
    """`<sys/proc_info.h>` 的 `proc_taskinfo`；只用到第二项，后面的合起来占位。"""

    _fields_ = [
        ("virtual_size", ctypes.c_uint64),
        ("resident_size", ctypes.c_uint64),
        ("rest", ctypes.c_uint8 * 80),
    ]


def _darwin_rss() -> int | None:
    info = _TaskInfo()
    size = ctypes.sizeof(info)
    library = ctypes.CDLL("/usr/lib/libproc.dylib")
    filled = library.proc_pidinfo(
        os.getpid(), _PROC_PIDTASKINFO, ctypes.c_uint64(0), ctypes.byref(info), size
    )
    return int(info.resident_size) if filled == size else None


def _linux_rss() -> int:
    """`statm` 第二列是常驻页数。"""
    return int(_STATM.read_text(encoding="ascii").split()[1]) * os.sysconf("SC_PAGE_SIZE")


def _max_rss() -> int:
    import resource  # 只有类 Unix 系统才有

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _system() -> str:
    """单独一个函数：直接写 `sys.platform` 的话，类型检查只看当前系统那一支。"""
    return sys.platform


def _to_mb(size: float | None) -> float | None:
    return None if size is None else round(size / _MB, 1)


def rss_mb() -> float | None:
    """现在的常驻内存，MB。"""
    try:
        if _system() == "darwin":
            return _to_mb(_darwin_rss())
        if _system() == "linux":
            return _to_mb(_linux_rss())
    except (OSError, ValueError, IndexError, AttributeError) as exc:
        _log.debug("rss_unreadable", error=type(exc).__name__, detail=str(exc))
    return None


def peak_rss_mb() -> float | None:
    """进程启动以来常驻内存的最大值，MB。`ru_maxrss` 在 macOS 上是字节，在 Linux 上是 KiB。"""
    if _system() == "darwin":
        return _to_mb(_max_rss())
    if _system() == "linux":
        return _to_mb(_max_rss() * 1024)
    return None


def memory_usage() -> MemoryUsage:
    """两个读数一起取。"""
    return MemoryUsage(rss_mb(), peak_rss_mb())
