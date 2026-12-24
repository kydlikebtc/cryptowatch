"""中继自己的数据目录所在磁盘还剩多少。"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from sqlalchemy.engine import make_url

from relay.config import Settings
from relay.opsalert.model import DiskState

__all__ = ["read_disks"]

_DATA: Final = "数据目录"
_ARCHIVE: Final = "归档目录"


def _existing(path: Path) -> Path:
    """目录可能还没建：往上找到第一个存在的，容量是同一块盘的。"""
    absolute = path.absolute()
    return next(p for p in (absolute, *absolute.parents) if p.exists())


def _device(path: Path) -> int:
    return path.stat().st_dev


def _archive_dir(settings: Settings) -> Path | None:
    url = make_url(settings.archive_db_url)
    is_file = url.drivername.startswith("sqlite") and url.database not in (None, "", ":memory:")
    return Path(str(url.database)).parent if settings.archive_enabled and is_file else None


def read_disks(
    settings: Settings,
    *,
    usage: Callable[[Path], Any] = shutil.disk_usage,
    device: Callable[[Path], int] = _device,
) -> tuple[DiskState, ...]:
    """两个目录在同一块盘上时只列数据目录：同一件事不报两遍。

    Raises:
        OSError: 目录或磁盘读不了。
    """
    archive_dir = _archive_dir(settings)
    wanted = ((_DATA, settings.data_dir), (_ARCHIVE, archive_dir))
    by_device: dict[int, DiskState] = {}
    for name, directory in wanted:
        if directory is None:
            continue
        found = _existing(directory)
        number = device(found)
        if number not in by_device:
            measured = usage(found)
            by_device = {**by_device, number: DiskState(name, measured.free, measured.total)}
    return tuple(by_device.values())
