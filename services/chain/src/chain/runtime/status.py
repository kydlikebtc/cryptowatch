"""运行状态文件：每轮原子地写一次，容器探活读它（规格第 12 节）。

不用库文件的修改时间当探活信号：发布全部被拒时库照样在写，只能说明进程活着，说明不了「还在产出」。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from common.logging import get_logger
from publish import Vitals

__all__ = ["ChainStatus", "write_status"]

_log = get_logger(__name__)
_TMP_SUFFIX: Final = ".tmp"


@dataclass(frozen=True, slots=True)
class ChainStatus(Vitals):
    """一轮结束时的状态（时刻都是 UTC 毫秒）。前四项的名字与 market 的状态文件相同。

    内存与发布次数见 `Vitals`，三个服务共用同一组名字。

    Attributes:
        cycle_ms: 最近一轮的开始时刻（只说明主循环还在转）。
        collected_ms: 自有数据源里最近一次成功取到数据的时刻（只读市场库不算）；还没有为 None。
        published_ms: 最近一次「这一轮的块全部发布成功」的时刻；还没有为 None。
        blocks: 最近一轮快车道产出的块（另两条车道的块不在其中：`cex_positions`、`liq_est`、
            `chain_sentinel_stats`）。
        coverage_pct: HL 覆盖率；算不出为 None。
        hl_weight_1h: 近一小时花掉的 HL 权重；HL 停用为 None。
    """

    cycle_ms: int
    collected_ms: int | None
    published_ms: int | None
    blocks: tuple[str, ...]
    coverage_pct: float | None
    hl_weight_1h: int | None


def write_status(path: Path, status: ChainStatus) -> bool:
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
