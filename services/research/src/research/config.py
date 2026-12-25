"""运行配置（P4 规格第 14 节）：全部来自环境变量，都有默认值，没有密钥；留空等同没设。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Annotated

from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from common.logging import get_logger

__all__ = ["ConfigError", "Settings", "load_settings"]

_log = get_logger(__name__)


class ConfigError(Exception):
    """环境变量取值非法。"""


class Settings(BaseSettings):
    """离线研究的运行配置；字段的环境变量名见各自的 `validation_alias`。"""

    model_config = SettingsConfigDict(
        frozen=True, extra="ignore", env_file=None, env_ignore_empty=True
    )

    db_url: str = Field(
        "sqlite:///data/research.db", min_length=1, validation_alias="RESEARCH_DB_URL"
    )
    data_dir: Path = Field(
        Path("data/research"),
        validation_alias="RESEARCH_DATA_DIR",
        description="产物目录；每次运行写 `runs/<run_id>/`",
    )
    from_date: dt.date = Field(
        dt.date(2020, 1, 1),
        validation_alias="RESEARCH_FROM",
        description="回补与研究的默认起点（UTC 日期）",
    )
    symbol: str = Field("BTC", pattern=r"^[A-Z0-9]{2,20}$", validation_alias="RESEARCH_SYMBOL")
    http_proxy: str | None = Field(
        None,
        repr=False,
        validation_alias="RESEARCH_HTTP_PROXY",
        description="单独的出站代理；地址可能带口令，不许进日志",
    )
    backfill_rate_share: Annotated[float, Field(gt=0, le=1)] = Field(
        0.2,
        validation_alias="RESEARCH_BACKFILL_RATE_SHARE",
        description="每个来源的回补速率占其公开限额的比例",
    )

    @field_validator("http_proxy", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def from_ms(self) -> int:
        """`from_date` 当天 00:00 UTC 的毫秒时间戳。"""
        midnight = dt.datetime.combine(self.from_date, dt.time(), tzinfo=dt.UTC)
        return int(midnight.timestamp() * 1000)

    @property
    def runs_dir(self) -> Path:
        """各次运行产物的根目录。"""
        return self.data_dir / "runs"


def load_settings() -> Settings:
    """读取并校验环境变量。

    Raises:
        ConfigError: 列出出问题的环境变量名与原因（不含取值）。
    """
    try:
        return Settings()
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        _log.error("config_invalid", problems=problems)
        raise ConfigError(f"环境变量配置有误: {'; '.join(problems)}") from exc
