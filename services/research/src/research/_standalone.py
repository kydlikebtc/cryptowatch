"""独立命令模块（`python -m research.<模块>`）的公共外壳：读配置、注入时钟、错误转成退出码。

与 `research.cli` 的约定相同：0 成功；1 命令执行失败；2 参数或环境变量不对。
"""

from __future__ import annotations

from collections.abc import Callable

from common.clock import SystemClock
from common.logging import configure, get_logger
from research.commands import CommandContext
from research.config import ConfigError, load_settings
from research.errors import ResearchError

__all__ = ["run_standalone"]

_log = get_logger(__name__)


def run_standalone(name: str, work: Callable[[CommandContext], None]) -> int:
    """跑一个独立命令，返回退出码；可以预期的失败只记一行日志，不打堆栈。"""
    configure("research")
    try:
        settings = load_settings()
    except ConfigError:
        return 2
    _log.info("command_started", command=name)
    try:
        work(CommandContext(settings=settings, clock=SystemClock()))
    except ResearchError as exc:
        _log.error("command_failed", command=name, error=type(exc).__name__, detail=str(exc))
        return 1
    _log.info("command_finished", command=name)
    return 0
