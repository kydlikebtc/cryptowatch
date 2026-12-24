"""另一个进程此刻占多少内存、累计用了多少 CPU 时间；读不到时返回 None，不影响压测本身。"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = ["ProcSample", "parse_cpu_time", "read_process"]

_PROC: Final = Path("/proc")
_KIB: Final = 1024
_PS_TIMEOUT_S: Final = 5
# /proc/<pid>/stat 里去掉「(进程名)」之后的字段序号（从 0 起）：用户态与内核态时钟滴答数。
_UTIME, _STIME = 11, 12
_RSS_PAGES: Final = 1  # /proc/<pid>/statm 的第二个数


@dataclass(frozen=True, slots=True)
class ProcSample:
    rss_bytes: int
    cpu_s: float


def parse_cpu_time(text: str) -> float:
    """`ps` 的累计 CPU 时间：`[[天-]时:]分:秒[.百分秒]`。

    Raises:
        ValueError: 不是这种格式。
    """
    days, _, clock = text.strip().rpartition("-")
    seconds = 0.0
    for part in clock.split(":"):
        seconds = seconds * 60 + float(part)
    return int(days or 0) * 86_400 + seconds


def _from_proc(pid: int) -> ProcSample:
    fields = (_PROC / str(pid) / "stat").read_text().rpartition(")")[2].split()
    pages = int((_PROC / str(pid) / "statm").read_text().split()[_RSS_PAGES])
    ticks = int(fields[_UTIME]) + int(fields[_STIME])
    return ProcSample(pages * os.sysconf("SC_PAGE_SIZE"), ticks / os.sysconf("SC_CLK_TCK"))


def _from_ps(pid: int) -> ProcSample:
    done = subprocess.run(  # noqa: S603
        ["ps", "-o", "rss=,time=", "-p", str(pid)],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=_PS_TIMEOUT_S,
        check=True,
    )
    rss_kib, cpu_time = done.stdout.split()
    return ProcSample(int(rss_kib) * _KIB, parse_cpu_time(cpu_time))


def read_process(pid: int) -> ProcSample | None:
    """Linux 读 /proc（精简镜像里没有 ps），其他系统用 ps。"""
    try:
        return _from_proc(pid) if (_PROC / "self" / "stat").exists() else _from_ps(pid)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
