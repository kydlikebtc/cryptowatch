"""运行状态文件：每轮结束原子地写一次「上次成功采集 / 发布的时刻」，容器探活读它。

不用库文件的修改时间当探活信号：发布全部被拒（密钥配错、中继还不认识新版的块）、两所都采不到时，
每轮照样写库——那只能说明进程活着，说明不了「还在产出数据」。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from common.logging import get_logger
from publish import Vitals

__all__ = ["SqueezeStatus", "StatusFile", "write_status"]

_log = get_logger(__name__)
_TMP_SUFFIX: Final = ".tmp"


@dataclass(frozen=True, slots=True)
class SqueezeStatus(Vitals):
    """一轮结束时的状态（时刻都是 UTC 毫秒）。字段名与 market / chain 的状态文件相同。

    内存与发布次数见 `Vitals`。

    Attributes:
        cycle_ms: 最近一轮结束的时刻（只说明主循环还在转）。
        collected_ms: 最近一次**采集成功**的那一轮：至少有一个交易所评出了合约，或全市场正常、
            只是没有合约入围；还没有过为 None。
        published_ms: 最近一次**该发的块全部发布成功**的那一轮；还没有过为 None。一所都没采到的
            那轮只该发数据源状态：发出去了也算，「没采到」由 `collected_ms` 反映。
    """

    cycle_ms: int
    collected_ms: int | None
    published_ms: int | None


def write_status(path: Path, status: SqueezeStatus) -> bool:
    """原子写（临时文件 + rename）；失败只记日志并返回 False，不该让这一轮失败。"""
    tmp = path.with_name(path.name + _TMP_SUFFIX)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(asdict(status), separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        _log.warning(
            "status_write_failed", path=str(path), error=type(exc).__name__, detail=str(exc)
        )
        return False
    return True


class StatusFile:
    """跨轮记住上次成功的时刻，每轮写一次文件；`path` 为 None 时不写。

    只记本进程见过的成功，不读旧文件：重启后若一直采不到或发不出去，应当很快被看出来，
    而不是靠上一个进程的成绩再撑半小时。`vitals` 取写文件那一刻的内存与发布次数。
    """

    def __init__(self, path: Path | None, *, vitals: Callable[[], Vitals] = Vitals) -> None:
        self._path = path
        self._vitals = vitals
        self._last: SqueezeStatus | None = None

    def record(self, *, now_ms: int, collected: bool, published: bool) -> SqueezeStatus:
        """记下这一轮的结果并写文件，返回写下的状态。"""
        last = self._last
        status = SqueezeStatus(
            cycle_ms=now_ms,
            collected_ms=now_ms if collected else (last.collected_ms if last else None),
            published_ms=now_ms if published else (last.published_ms if last else None),
            **asdict(self._vitals()),
        )
        self._last = status
        if self._path is not None:
            write_status(self._path, status)
        return status
