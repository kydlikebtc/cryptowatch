"""运行配置（规格第 8 节）：全部来自环境变量，密钥缺失启动即报错。

采集器自己的限流 / 重试参数在 `squeeze.collectors.config`，不在这里。

P6 规格第 1.10 节新增：`SQUEEZE_WATCHDOG_STALL_S, SQUEEZE_INPUTS_INTERVAL_S,
SQUEEZE_INPUTS_DAYS, SQUEEZE_BENCHFILL_INTERVAL_S`。

变量留空（`FOO=`）等同没设，用默认值；空值另有含义的列在 `_BLANK_HAS_MEANING`。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from common.envvars import blank_is_unset
from common.logging import get_logger

_log = get_logger(__name__)
_PLACEHOLDER_PREFIX = "CHANGE_ME"
_BLANK_HAS_MEANING: Final = ("SQUEEZE_STATUS_PATH",)  # 不写状态文件
"""默认值不是空、而空值又有自己含义的变量；默认就是空的（如 `SQUEEZE_RULES_PATH`）不必列。"""


class ConfigError(Exception):
    """环境变量缺失或取值非法。"""


class Settings(BaseSettings):
    """妖币雷达的运行配置；字段的环境变量名见各自的 `validation_alias`。"""

    model_config = SettingsConfigDict(frozen=True, extra="ignore", env_file=None)

    db_url: str = Field("sqlite:///data/squeeze.db", validation_alias="SQUEEZE_DB_URL")
    interval_s: Annotated[int, Field(gt=0)] = Field(600, validation_alias="SQUEEZE_INTERVAL_S")
    http_proxy: str | None = Field(None, validation_alias="SQUEEZE_HTTP_PROXY")
    rules_path: Path | None = Field(None, validation_alias="SQUEEZE_RULES_PATH")
    status_path: Path | None = Field(
        Path("data/squeeze.status.json"),
        validation_alias="SQUEEZE_STATUS_PATH",
        description="每轮写一次的运行状态文件（容器探活读它）；留空不写",
    )

    relay_ingest_url: str = Field(
        "http://127.0.0.1:8081", pattern=r"^https?://", validation_alias="RELAY_INGEST_URL"
    )
    relay_ingest_secret: SecretStr = Field(min_length=1, validation_alias="RELAY_INGEST_SECRET")

    publish_retries: Annotated[int, Field(ge=0)] = Field(
        3, validation_alias="SQUEEZE_PUBLISH_RETRIES"
    )
    publish_backoff_s: Annotated[float, Field(ge=0)] = Field(
        2.0, validation_alias="SQUEEZE_PUBLISH_BACKOFF_S"
    )
    publish_timeout_s: Annotated[float, Field(gt=0)] = Field(
        10.0, validation_alias="SQUEEZE_PUBLISH_TIMEOUT_S"
    )
    backfill_give_up_h: Annotated[float, Field(ge=0)] = Field(
        48.0, validation_alias="SQUEEZE_BACKFILL_GIVE_UP_H"
    )
    backfill_max_signals: Annotated[int, Field(gt=0)] = Field(
        300, validation_alias="SQUEEZE_BACKFILL_MAX_SIGNALS"
    )

    scan_budget_ratio: Annotated[float, Field(gt=0, le=1)] = Field(
        0.5,
        validation_alias="SQUEEZE_SCAN_BUDGET_RATIO",
        description="单个交易所一轮扫描的时间预算，占扫描周期的比例；超时只丢这一所本轮的结果",
    )
    scan_budget_margin: Annotated[float, Field(ge=0, lt=1)] = Field(
        0.2,
        validation_alias="SQUEEZE_SCAN_BUDGET_MARGIN",
        description="启动自检：估算的最短扫描耗时离预算不足这个比例就告警",
    )
    backfill_budget_ratio: Annotated[float, Field(gt=0, le=1)] = Field(
        0.2,
        validation_alias="SQUEEZE_BACKFILL_BUDGET_RATIO",
        description="归因回填阶段的时间预算，占扫描周期的比例",
    )
    backfill_max_consecutive_failures: Annotated[int, Field(ge=1)] = Field(
        3,
        validation_alias="SQUEEZE_BACKFILL_MAX_CONSECUTIVE_FAILURES",
        description="同一交易所连续多少条回填失败就本轮熔断",
    )
    retention_days: Annotated[float, Field(gt=0)] = Field(
        90.0,
        validation_alias="SQUEEZE_RETENTION_DAYS",
        description="runs / signals / 归因结果的保留天数；小于统计与回填所需时按所需下限",
    )
    inputs_interval_s: Annotated[int, Field(ge=0)] = Field(
        3600,
        validation_alias="SQUEEZE_INPUTS_INTERVAL_S",
        description="打分输入最多多久留存一份，供离线重打分；0 = 不留存",
    )
    inputs_days: Annotated[int, Field(gt=0)] = Field(
        180, validation_alias="SQUEEZE_INPUTS_DAYS", description="打分输入的保留天数"
    )
    benchfill_interval_s: Annotated[int, Field(ge=0)] = Field(
        21_600,
        validation_alias="SQUEEZE_BENCHFILL_INTERVAL_S",
        description="每隔多久给空着的同期基准补算一次（有得补才联网）；0 = 不自动补",
    )
    watchdog_stall_s: Annotated[int, Field(ge=0)] = Field(
        3600,
        validation_alias="SQUEEZE_WATCHDOG_STALL_S",
        description=(
            "主循环超过多少秒没走完一轮就以非 0 退出，交给容器重启；0 = 关闭。"
            "要明显大于 `SQUEEZE_INTERVAL_S`；扫描周期本来就长，默认比另外两个服务宽"
        ),
    )

    @field_validator("relay_ingest_secret", mode="after")
    @classmethod
    def _reject_placeholder(cls, value: SecretStr) -> SecretStr:
        if value.get_secret_value().strip().upper().startswith(_PLACEHOLDER_PREFIX):
            raise ValueError("仍是 .env.example 里的占位值，请换成随机密钥")
        return value

    @field_validator("http_proxy", "rules_path", "status_path", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """留空的变量当成没设；空值另有含义的照旧传进来。"""
        env = blank_is_unset(EnvSettingsSource(settings_cls), keep=_BLANK_HAS_MEANING)
        return init_settings, env, dotenv_settings, file_secret_settings


def load_settings() -> Settings:
    """读取并校验环境变量。

    Raises:
        ConfigError: 列出出问题的环境变量名与原因（不含取值，避免泄露密钥）。
    """
    try:
        settings = Settings()
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        _log.error("config_invalid", problems=problems)
        raise ConfigError(f"环境变量配置有误: {'; '.join(problems)}") from exc
    _log.info(
        "config_loaded",
        interval_s=settings.interval_s,
        proxy=settings.http_proxy is not None,
        rules_path=str(settings.rules_path or ""),
        retention_days=settings.retention_days,
        inputs_interval_s=settings.inputs_interval_s,
        inputs_days=settings.inputs_days,
        benchfill_interval_s=settings.benchfill_interval_s,
        watchdog_stall_s=settings.watchdog_stall_s,
    )
    return settings
