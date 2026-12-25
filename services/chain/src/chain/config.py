"""运行配置（规格第 12 节）：全部来自环境变量，密钥缺失启动即报错。

业务阈值、权重预算、层容量都不在这里，在 `chain.rules`。数据源主机的默认值是各采集器模块里的
常量：这里的覆盖项为 None 表示「用采集器的默认值」。

P6 规格第 1.10 节新增：`CHAIN_WATCHDOG_STALL_S, CHAIN_LIQ_CALIBRATE_INTERVAL_S,
CHAIN_CONTEXT_MAX_AGE_S`。

变量留空（`FOO=`）等同没设，用默认值；空值另有含义的列在 `_BLANK_HAS_MEANING`。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from chain._proxy import check_proxy_url
from chain.errors import ConfigError
from common.envvars import blank_is_unset
from common.logging import get_logger
from contract import CEX_VENUES, CexVenue

__all__ = ["ConfigError", "Settings", "load_settings"]

_log = get_logger(__name__)
_PLACEHOLDER_PREFIX: Final = "CHANGE_ME"
_MS_PER_S: Final = 1000
_BLANK_HAS_MEANING: Final = (
    "CHAIN_STATUS_PATH",  # 不写状态文件
    "CHAIN_CEX_VENUES",  # 交易所一家都不接
)
"""默认值不是空、而空值又有自己含义的变量；默认就是空的（如 `CHAIN_MARKET_DB_URL`）不必列。"""

PosInt = Annotated[int, Field(gt=0)]
NonNegInt = Annotated[int, Field(ge=0)]
PosFloat = Annotated[float, Field(gt=0)]
NonNegFloat = Annotated[float, Field(ge=0)]
HttpUrl = Annotated[str, Field(pattern=r"^https?://\S+$")]
WsUrl = Annotated[str, Field(pattern=r"^wss?://\S+$")]


class Settings(BaseSettings):
    """chain 服务的运行配置；字段的环境变量名见各自的 `validation_alias`。

    `http_*` 字段满足 `netkit.HttpSettings`，`notify_*` 与 `http_*` 满足
    `sentinelkit.notify.NotifySettings`，可以直接传过去。
    """

    # hide_input：校验异常的文本（含堆栈里的）不带取值，代理地址与 webhook 本身就是凭据
    model_config = SettingsConfigDict(
        frozen=True, extra="ignore", env_file=None, hide_input_in_errors=True
    )

    # ------------------------------------------------------------ 规格第 12 节
    db_url: str = Field("sqlite:///data/chain.db", validation_alias="CHAIN_DB_URL")
    market_db_url: str | None = Field(
        None,
        validation_alias="CHAIN_MARKET_DB_URL",
        description="只读市场库；留空 = 不读，依赖它的模块输出 null",
    )
    symbol: str = Field("BTC", pattern=r"^[A-Z0-9]{1,20}$", validation_alias="CHAIN_SYMBOL")
    http_proxy: str | None = Field(None, validation_alias="CHAIN_HTTP_PROXY")
    interval_s: PosInt = Field(60, validation_alias="CHAIN_INTERVAL_S")
    cex_interval_s: PosInt = Field(300, validation_alias="CHAIN_CEX_INTERVAL_S")
    cex_venues: Annotated[tuple[CexVenue, ...], NoDecode] = Field(
        CEX_VENUES,
        validation_alias="CHAIN_CEX_VENUES",
        description="逗号分隔；被去掉的场所在块里保留行、数值为 null。归一成固定顺序",
    )
    hl_enabled: bool = Field(True, validation_alias="CHAIN_HL_ENABLED")
    rules_dir: Path | None = Field(
        None,
        validation_alias="CHAIN_RULES_DIR",
        description="规则文件覆盖目录；目录里没有的文件用包内默认",
    )
    status_path: Path | None = Field(
        Path("data/chain.status.json"),
        validation_alias="CHAIN_STATUS_PATH",
        description="运行状态文件，容器探活读它；设为空串（None）则不写",
    )
    retention_days: PosFloat = Field(
        220.0,
        validation_alias="CHAIN_RETENTION_DAYS",
        description="只管 cex_* 六张表；其余表的保留期在规则文件里",
    )
    relay_ingest_url: HttpUrl = Field("http://127.0.0.1:8081", validation_alias="RELAY_INGEST_URL")
    relay_ingest_secret: SecretStr = Field(min_length=1, validation_alias="RELAY_INGEST_SECRET")

    # ------------------------------------------------------------ P6 规格第 1.10 节
    watchdog_stall_s: NonNegInt = Field(
        900,
        validation_alias="CHAIN_WATCHDOG_STALL_S",
        description=(
            "主循环超过多少秒没走完一轮就以非 0 退出，交给容器重启；0 = 关闭。"
            "要明显大于 `CHAIN_INTERVAL_S`，否则正常的一轮也会被当成卡死"
        ),
    )
    liq_calibrate_interval_s: NonNegInt = Field(
        86_400,
        validation_alias="CHAIN_LIQ_CALIBRATE_INTERVAL_S",
        description="多久自动尝试一次强平模型校准；0 = 不自动尝试，只能手动执行命令",
    )
    context_max_age_s: PosInt = Field(
        600,
        validation_alias="CHAIN_CONTEXT_MAX_AGE_S",
        description="行情侧写下的上下文句超过多少秒就算过期，哨兵事件不再附上它",
    )

    # ------------------------------------------------------------ 主机覆盖（None = 采集器默认）
    hl_base_url: HttpUrl | None = Field(None, validation_alias="CHAIN_HL_BASE_URL")
    hl_ws_url: WsUrl | None = Field(None, validation_alias="CHAIN_HL_WS_URL")
    hl_leaderboard_url: HttpUrl | None = Field(None, validation_alias="CHAIN_HL_LEADERBOARD_URL")
    binance_fapi_base_url: HttpUrl | None = Field(
        None, validation_alias="CHAIN_BINANCE_FAPI_BASE_URL"
    )
    binance_fapi_ws_url: WsUrl | None = Field(None, validation_alias="CHAIN_BINANCE_FAPI_WS_URL")
    bybit_base_url: HttpUrl | None = Field(None, validation_alias="CHAIN_BYBIT_BASE_URL")
    bybit_ws_url: WsUrl | None = Field(None, validation_alias="CHAIN_BYBIT_WS_URL")
    okx_base_url: HttpUrl | None = Field(None, validation_alias="CHAIN_OKX_BASE_URL")
    okx_ws_url: WsUrl | None = Field(None, validation_alias="CHAIN_OKX_WS_URL")

    # ------------------------------------------------------------ 推送（与 market 共用同一组变量）
    notify_telegram_bot_token: SecretStr | None = Field(
        None, validation_alias="NOTIFY_TELEGRAM_BOT_TOKEN"
    )
    notify_telegram_chat_id: str | None = Field(None, validation_alias="NOTIFY_TELEGRAM_CHAT_ID")
    notify_feishu_webhook: SecretStr | None = Field(None, validation_alias="NOTIFY_FEISHU_WEBHOOK")
    notify_feishu_secret: SecretStr | None = Field(None, validation_alias="NOTIFY_FEISHU_SECRET")
    notify_wecom_webhook: SecretStr | None = Field(None, validation_alias="NOTIFY_WECOM_WEBHOOK")
    notify_min_severity: Literal["info", "warn", "alert"] = Field(
        "warn", validation_alias="NOTIFY_MIN_SEVERITY"
    )

    # ------------------------------------------------------------ 发布
    publish_retries: Annotated[int, Field(ge=0)] = Field(
        3, validation_alias="CHAIN_PUBLISH_RETRIES"
    )
    publish_backoff_s: NonNegFloat = Field(2.0, validation_alias="CHAIN_PUBLISH_BACKOFF_S")
    publish_timeout_s: PosFloat = Field(10.0, validation_alias="CHAIN_PUBLISH_TIMEOUT_S")

    # ------------------------------------------------------------ HTTP（netkit.HttpSettings）
    http_user_agent: str = Field("chain-collector/0.1", validation_alias="CHAIN_HTTP_USER_AGENT")
    http_timeout_s: PosFloat = Field(10.0, validation_alias="CHAIN_HTTP_TIMEOUT_S")
    http_max_retries: Annotated[int, Field(ge=0)] = Field(
        3, validation_alias="CHAIN_HTTP_MAX_RETRIES"
    )
    http_backoff_base_s: NonNegFloat = Field(0.5, validation_alias="CHAIN_HTTP_BACKOFF_BASE_S")
    http_backoff_max_s: NonNegFloat = Field(20.0, validation_alias="CHAIN_HTTP_BACKOFF_MAX_S")
    http_backoff_jitter: Annotated[float, Field(ge=0, le=1)] = Field(
        0.2, validation_alias="CHAIN_HTTP_BACKOFF_JITTER"
    )
    http_retry_after_max_s: NonNegFloat = Field(
        30.0, validation_alias="CHAIN_HTTP_RETRY_AFTER_MAX_S"
    )
    http_health_fail_threshold: PosInt = Field(
        3, validation_alias="CHAIN_HTTP_HEALTH_FAIL_THRESHOLD"
    )
    http_health_stale_cycles: PosFloat = Field(
        3.0,
        validation_alias="CHAIN_HTTP_HEALTH_STALE_CYCLES",
        description="距最近一次成功超过多少个采集周期判为数据源不可用",
    )
    http_symbol_error_statuses: tuple[int, ...] = Field(
        (400, 404), validation_alias="CHAIN_HTTP_SYMBOL_ERROR_STATUSES"
    )

    # ------------------------------------------------------------ WS
    ws_open_timeout_s: PosFloat = Field(10.0, validation_alias="CHAIN_WS_OPEN_TIMEOUT_S")
    ws_ping_interval_s: PosFloat = Field(20.0, validation_alias="CHAIN_WS_PING_INTERVAL_S")
    ws_ping_timeout_s: PosFloat = Field(20.0, validation_alias="CHAIN_WS_PING_TIMEOUT_S")
    ws_reconnect_max_s: PosFloat = Field(
        30.0, validation_alias="CHAIN_WS_RECONNECT_MAX_S", description="重连退避的上限"
    )

    @field_validator("cex_venues", mode="before")
    @classmethod
    def _split_venues(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip().lower() for part in value.split(",") if part.strip())
        return value

    @field_validator("cex_venues", mode="after")
    @classmethod
    def _canonical_order(cls, value: tuple[CexVenue, ...]) -> tuple[CexVenue, ...]:
        return tuple(venue for venue in CEX_VENUES if venue in value)

    @field_validator("http_proxy", mode="after")
    @classmethod
    def _proxy_is_usable(cls, value: str | None) -> str | None:
        return None if value is None else check_proxy_url(value)

    @field_validator("relay_ingest_secret", mode="after")
    @classmethod
    def _reject_placeholder(cls, value: SecretStr) -> SecretStr:
        if _is_placeholder(value):
            raise ValueError("仍是 .env.example 里的占位值，请换成随机密钥")
        return value

    @field_validator(
        "notify_telegram_bot_token",
        "notify_feishu_webhook",
        "notify_feishu_secret",
        "notify_wecom_webhook",
        mode="after",
    )
    @classmethod
    def _reject_notify_placeholder(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and _is_placeholder(value):
            raise ValueError("仍是 .env.example 里的占位值；不用该渠道就留空")
        return value

    @field_validator("notify_feishu_webhook", "notify_wecom_webhook", mode="after")
    @classmethod
    def _webhook_is_https(cls, value: SecretStr | None) -> SecretStr | None:
        # 报错信息里不带取值：webhook 地址本身就是密钥。
        if value is not None and not value.get_secret_value().startswith("https://"):
            raise ValueError("webhook 必须是 https:// 开头的完整地址")
        return value

    @field_validator(
        "market_db_url",
        "http_proxy",
        "rules_dir",
        "status_path",
        "hl_base_url",
        "hl_ws_url",
        "hl_leaderboard_url",
        "binance_fapi_base_url",
        "binance_fapi_ws_url",
        "bybit_base_url",
        "bybit_ws_url",
        "okx_base_url",
        "okx_ws_url",
        "notify_telegram_bot_token",
        "notify_telegram_chat_id",
        "notify_feishu_webhook",
        "notify_feishu_secret",
        "notify_wecom_webhook",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _notify_pairs(self) -> Self:
        if (self.notify_telegram_bot_token is None) != (self.notify_telegram_chat_id is None):
            raise ValueError(
                "NOTIFY_TELEGRAM_BOT_TOKEN 与 NOTIFY_TELEGRAM_CHAT_ID 必须同时配置或同时留空"
            )
        if self.notify_feishu_secret is not None and self.notify_feishu_webhook is None:
            raise ValueError("配置了 NOTIFY_FEISHU_SECRET 就必须配置 NOTIFY_FEISHU_WEBHOOK")
        return self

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

    def health_stale_ms(self, interval_s: int | None = None) -> int:
        """健康过期时长：`http_health_stale_cycles` 个周期；`interval_s` 缺省用主周期。"""
        cycle_s = self.interval_s if interval_s is None else interval_s
        return int(self.http_health_stale_cycles * cycle_s * _MS_PER_S)


def _is_placeholder(value: SecretStr) -> bool:
    return value.get_secret_value().strip().upper().startswith(_PLACEHOLDER_PREFIX)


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
        symbol=settings.symbol,
        interval_s=settings.interval_s,
        cex_interval_s=settings.cex_interval_s,
        cex_venues=list(settings.cex_venues),
        hl_enabled=settings.hl_enabled,
        market_db=settings.market_db_url is not None,
        proxy=settings.http_proxy is not None,
        rules_dir=str(settings.rules_dir or ""),
        watchdog_stall_s=settings.watchdog_stall_s,
        liq_calibrate_interval_s=settings.liq_calibrate_interval_s,
        context_max_age_s=settings.context_max_age_s,
        notify_min_severity=settings.notify_min_severity,
    )
    return settings
