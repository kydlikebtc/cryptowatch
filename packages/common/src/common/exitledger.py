"""看门狗的退出记录：一小时内最多退出几次，次数落在磁盘上，重启之后接着数。

重启治不好的卡死（例如数据本身让它卡住）会让服务反复重启，每次都要重新预热、重连数据源。所以限制
次数：到了上限就不再退出，只记错误日志，留给健康检查与人。

几种异常的口径：
- **时钟被回拨**：记录里的时刻跑到了将来，按「刚刚发生」算，并把换算后的时刻写回。直接丢掉会越过
  上限，原样留着则要等钟重新走到那一刻，中间一直不许退出。
- **文件内容损坏**：从头记起并写一份好的，最多多放行一轮。
- **读不了、写不进、没有地方写**：不退出。数不清退过几次时重启就没有上限了。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from common.logging import get_logger

__all__ = ["ExitDecision", "ExitLedger"]

_log = get_logger(__name__)
_WINDOW_MS: Final = 3_600_000
_LIMIT: Final = 3
_KEY: Final = "exits_ms"
_TMP_SUFFIX: Final = ".tmp"


@dataclass(frozen=True, slots=True)
class ExitDecision:
    """能不能退出；`recent` 是近一小时的次数（放行时含这一次），不放行时 `reason` 说明原因。"""

    allowed: bool
    recent: int
    reason: str = ""


@dataclass(frozen=True, slots=True)
class ExitLedger:
    """`path` 为 None 表示没有地方记（状态文件被关掉了）。"""

    path: Path | None

    def record(self, now_ms: int) -> ExitDecision:
        """问一次能不能退出；能的话先记下这一次再返回。不抛异常。"""
        if self.path is None:
            return ExitDecision(False, 0, "没有配置状态文件，无处记录退出次数")
        try:
            saved = _load(self.path)
        except OSError as exc:
            return ExitDecision(False, 0, f"退出记录读不了: {type(exc).__name__}")
        recent = tuple(min(ts, now_ms) for ts in saved if ts > now_ms - _WINDOW_MS)
        allowed = len(recent) < _LIMIT
        kept = (*recent, now_ms) if allowed else recent
        if kept != saved:
            try:
                _save(self.path, kept)
            except OSError as exc:
                reason = f"退出记录写不进: {type(exc).__name__}"
                return ExitDecision(False, len(recent), reason)
        reason = "" if allowed else f"近一小时已经退出 {len(recent)} 次"
        return ExitDecision(allowed, len(kept), reason)


def _load(path: Path) -> tuple[int, ...]:
    """记录下来的退出时刻；还没有文件、或内容不对时为空。

    Raises:
        OSError: 文件在，但读不了。
    """
    try:
        data = json.loads(path.read_bytes())
        exits = data[_KEY]
        if not isinstance(exits, list) or not all(type(ts) is int for ts in exits):
            raise ValueError("exits_ms 不是整数列表")
    except FileNotFoundError:
        return ()
    except (ValueError, KeyError, TypeError) as exc:
        _log.warning("watchdog_ledger_damaged", file=path.name, error=type(exc).__name__)
        return ()
    return tuple(exits)


def _save(path: Path, exits: tuple[int, ...]) -> None:
    """原子写（临时文件 + rename）：写完紧接着就要硬退出，不能留下半截。"""
    tmp = path.with_name(path.name + _TMP_SUFFIX)
    tmp.write_text(json.dumps({_KEY: list(exits)}, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)
