"""JSON 结构化日志。

用法::

    from common.logging import configure, get_logger

    configure("squeeze")                     # 进程入口调用一次
    log = get_logger(__name__)
    log.info("scan_finished", universe=542, duration_ms=93_000)

每条日志是一行 JSON：`ts / level / service / logger / event` 加上调用方给的键值上下文。
第三方库走标准库 logging 的日志也会被同一个格式化器输出。
"""

from __future__ import annotations

import json
import logging
import os
import sys
import traceback
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final, TextIO

LOG_LEVEL_ENV: Final = "LOG_LEVEL"
DEFAULT_LEVEL: Final = "INFO"
_CTX_ATTR: Final = "ctx"
_RESERVED: Final = frozenset({"ts", "level", "service", "logger", "event", "exc"})
_HANDLER_NAME: Final = "common.logging.json"


class JsonFormatter(logging.Formatter):
    """把 LogRecord 格式化为单行 JSON。"""

    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds")
        payload: dict[str, object] = {
            "ts": ts.replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "service": self._service,
            "logger": record.name,
            "event": record.getMessage(),
        }
        context = getattr(record, _CTX_ATTR, None)
        if isinstance(context, Mapping):
            for key, value in context.items():
                payload[f"ctx_{key}" if key in _RESERVED else str(key)] = value
        if record.exc_info:
            payload["exc"] = "".join(traceback.format_exception(*record.exc_info)).rstrip()
        return json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class StructLogger:
    """带键值上下文的日志器（不可变；`bind` 返回新实例）。"""

    name: str
    context: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))

    def bind(self, **context: object) -> StructLogger:
        """返回附带额外上下文的新日志器，后续每条日志都会带上这些键值。"""
        return StructLogger(self.name, MappingProxyType({**self.context, **context}))

    def debug(self, event: str, **context: object) -> None:
        self._emit(logging.DEBUG, event, context)

    def info(self, event: str, **context: object) -> None:
        self._emit(logging.INFO, event, context)

    def warning(self, event: str, **context: object) -> None:
        self._emit(logging.WARNING, event, context)

    def error(self, event: str, **context: object) -> None:
        self._emit(logging.ERROR, event, context)

    def exception(self, event: str, **context: object) -> None:
        """在 except 块内调用：按 error 级别记录并附带当前异常的堆栈。"""
        self._emit(logging.ERROR, event, context, exc_info=True)

    def _emit(
        self, level: int, event: str, context: Mapping[str, object], *, exc_info: bool = False
    ) -> None:
        logger = logging.getLogger(self.name)
        if not logger.isEnabledFor(level):
            return
        merged = {**self.context, **context}
        logger.log(level, "%s", event, exc_info=exc_info, extra={_CTX_ATTR: merged})


def _resolve_level(level: str | int | None) -> int:
    raw = level if level is not None else os.environ.get(LOG_LEVEL_ENV, "").strip() or DEFAULT_LEVEL
    if isinstance(raw, int):
        return raw
    resolved = logging.getLevelNamesMapping().get(raw.strip().upper())
    if resolved is None:
        raise ValueError(f"未知的日志级别: {raw!r}")
    return resolved


def configure(
    service: str, *, level: str | int | None = None, stream: TextIO | None = None
) -> None:
    """配置进程级 JSON 日志；重复调用只保留最后一次的配置。

    Args:
        service: 服务名（如 "squeeze"、"relay"），写进每条日志的 `service` 字段。
        level: 日志级别；缺省读环境变量 `LOG_LEVEL`，没设或留空为 INFO。
        stream: 输出流，缺省 stderr。
    """
    resolved = _resolve_level(level)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.set_name(_HANDLER_NAME)
    handler.setFormatter(JsonFormatter(service))

    root = logging.getLogger()
    root.handlers[:] = [h for h in root.handlers if h.get_name() != _HANDLER_NAME]
    root.addHandler(handler)
    root.setLevel(resolved)


def get_logger(name: str) -> StructLogger:
    """取结构化日志器；`name` 通常传 `__name__`。"""
    return StructLogger(name)
