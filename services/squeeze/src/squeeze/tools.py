"""离线命令共用：只读库地址与规则文件两项配置，不要求中继密钥（它们既不扫描也不发布）。"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Final

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from common.logging import configure
from squeeze.config import Settings

__all__ = ["EXIT_CONFIG", "EXIT_FAILED", "EXIT_OK", "ToolSettings", "start_logging"]

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_CONFIG: Final = 2


class ToolSettings(BaseSettings):
    """离线命令的配置；变量名、默认值与「留空等同没设」都同常驻服务。"""

    model_config = SettingsConfigDict(
        frozen=True, extra="ignore", env_file=None, env_ignore_empty=True
    )

    db_url: str = Field(
        Settings.model_fields["db_url"].default, min_length=1, validation_alias="SQUEEZE_DB_URL"
    )
    rules_path: Path | None = Field(None, validation_alias="SQUEEZE_RULES_PATH")

    @field_validator("rules_path", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value


def start_logging(service: str) -> None:
    """日志走标准错误，标准输出只留给命令的结果；HTTP 库逐条请求的日志关掉。"""
    configure(service, stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
