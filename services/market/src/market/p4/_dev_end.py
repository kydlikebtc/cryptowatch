"""留出集的封条：交换文件有没有越过登记的开发区终点。结构对照与事后表现导入共用这一个判断。

终点以随包发布的证据文件为准。文件自己写的 `dev_end_ms` 只说明它导出时按哪个终点算的：只拿它跟
自己的内容比，一份自称终点更晚的文件就能把留出集带进来。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final, Protocol

from common.logging import get_logger
from quant.evidence import load_evidence

__all__ = ["Marked", "day_text", "registered_dev_end", "seal_problem"]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000


class Marked(Protocol):
    """带开发区标记的说明文件：导出清单、长回放汇总。"""

    @property
    def dev_end_ms(self) -> int | None: ...

    @property
    def past_dev_end(self) -> bool | None: ...

    @property
    def to_ms(self) -> int: ...


def registered_dev_end() -> int:
    """登记的开发区终点。

    Raises:
        quant.rules.RulesError: 证据文件读不到或内容有误。
    """
    return load_evidence().dev_end_ms


def day_text(ts_ms: int) -> str:
    """给人看的时刻，例：2025-07-31 12:00 UTC。"""
    return datetime.fromtimestamp(ts_ms / _MS_PER_S, UTC).strftime("%Y-%m-%d %H:%M UTC")


def seal_problem(name: str, marked: Marked, dev_end_ms: int) -> str | None:
    """这份说明文件能不能收：能收返回 None，否则返回原因（调用方补上该怎么办再抛出）。

    Args:
        name: 文件名或目录名，写进日志。
        marked: 清单或汇总。只看说明，不碰序列文件，所以可以在打开任何数据之前判断。
        dev_end_ms: 登记的开发区终点。
    """
    claimed_ms, to_ms = marked.dev_end_ms, marked.to_ms
    if claimed_ms is None:
        reason = "没有登记开发区终点（dev_end_ms），看不出是否混进了留出集"
    elif marked.past_dev_end or to_ms > dev_end_ms or claimed_ms > dev_end_ms:
        reason = (
            f"越过了登记的开发区终点 {day_text(dev_end_ms)}"
            f"（它自称的终点 {day_text(claimed_ms)}，内容到 {day_text(to_ms)}），整份拒收"
        )
    else:
        return None
    _log.warning("holdout_seal_refused", file=name, claimed_ms=claimed_ms, to_ms=to_ms,
                 past_dev_end=marked.past_dev_end, dev_end_ms=dev_end_ms)  # fmt: skip
    return reason
