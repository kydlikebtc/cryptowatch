"""时刻的文字写法（纯函数）：哨兵文案里写公布时刻、核对时刻用。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

__all__ = ["fmt_utc"]

_MS_PER_S: Final = 1000


def fmt_utc(ts_ms: int) -> str:
    """UTC 毫秒 → 月-日 时:分，与推送页脚同一写法。例：01-08 13:30 UTC。"""
    return datetime.fromtimestamp(ts_ms / _MS_PER_S, tz=UTC).strftime("%m-%d %H:%M UTC")
