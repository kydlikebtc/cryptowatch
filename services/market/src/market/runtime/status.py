"""运行状态文件：每轮把「上次成功采集 / 发布的时刻」原子地写到磁盘，供容器探活读取。

为什么不用库文件的修改时间当探活信号：成交流任务即使全部断线也会每分钟落一个空桶，发布全部
被拒时采集照样写库——库一直在被写，只能说明事件循环活着，说明不了「还在产出数据」。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from common.logging import get_logger
from publish import Vitals

__all__ = ["CycleStatus", "write_status"]

_log = get_logger(__name__)
_TMP_SUFFIX = ".tmp"


@dataclass(frozen=True, slots=True)
class CycleStatus(Vitals):
    """一轮结束时的状态快照（时刻都是 UTC 毫秒）；内存与发布次数见 `Vitals`。

    Attributes:
        cycle_ms: 最近一轮的开始时刻（只说明主循环还在转）。
        collected_ms: 最近一次**采集成功**的轮次时刻：至少有一个数据源本轮没有任何失败；
            还没有过为 None。
        published_ms: 最近一次**全部块发布成功**的轮次时刻；还没有过为 None。
        blocks: 最近一轮算出的块。
    """

    cycle_ms: int
    collected_ms: int | None
    published_ms: int | None
    blocks: tuple[str, ...]


def write_status(path: Path, status: CycleStatus) -> bool:
    """原子写（临时文件 + rename）；失败只记日志并返回 False——状态文件写不了不该让这一轮失败。"""
    tmp = path.with_name(path.name + _TMP_SUFFIX)
    try:
        tmp.write_text(json.dumps(asdict(status), separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        _log.warning("status_write_failed", path=str(path), error=type(exc).__name__,
                     detail=str(exc))  # fmt: skip
        return False
    return True
