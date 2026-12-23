"""运行配置（P1 规格第 8 节）：全部来自环境变量，密钥缺失启动即报错。

规格列出的变量：`MARKET_DB_URL, MARKET_SYMBOL, MARKET_HTTP_PROXY, MARKET_INTERVAL_S,
MARKET_OPTIONS_INTERVAL_S, MARKET_MACRO_INTERVAL_S`，
复用 `RELAY_INGEST_URL` 与 `RELAY_INGEST_SECRET`。
其余 `MARKET_*` 是带默认值的调优项。业务阈值不在这里，在 `market.rules`。

P2 规格第 8 节新增推送配置：`NOTIFY_TELEGRAM_BOT_TOKEN, NOTIFY_TELEGRAM_CHAT_ID,
NOTIFY_FEISHU_WEBHOOK, NOTIFY_FEISHU_SECRET, NOTIFY_WECOM_WEBHOOK, NOTIFY_MIN_SEVERITY`。
令牌与 webhook 都是密钥（`SecretStr`），未配置即该渠道禁用；任何日志里都不许出现它们的取值。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from common.logging import get_logger

__all__ = ["DEFAULT_VENUE_LIMITS", "ConfigError", "Settings", "VenueLimit", "load_settings"]

_log = get_logger(__name__)
_PLACEHOLDER_PREFIX: Final = "CHANGE_ME"
_MS_PER_S: Final = 1000


class ConfigError(Exception):
    """环境变量缺失或取值非法。"""


class VenueLimit(BaseModel):
    """一个数据源的出站限流：令牌桶速率、桶容量、每主机并发上限。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rps: Annotated[float, Field(gt=0)]
    burst: Annotated[float, Field(gt=0)]
    max_concurrency: Annotated[int, Field(ge=1)]


_FALLBACK_LIMIT: Final = VenueLimit(rps=2.0, burst=4.0, max_concurrency=2)
DEFAULT_VENUE_LIMITS: Final[Mapping[str, VenueLimit]] = MappingProxyType(
    {
        "binance": VenueLimit(rps=10.0, burst=20.0, max_concurrency=6),
        "binance_coinm": VenueLimit(rps=4.0, burst=8.0, max_concurrency=2),
        "bybit": VenueLimit(rps=5.0, burst=10.0, max_concurrency=4),
        "okx": VenueLimit(rps=5.0, burst=10.0, max_concurrency=4),
        "coinbase": VenueLimit(rps=3.0, burst=6.0, max_concurrency=3),
        "hyperliquid": VenueLimit(rps=2.0, burst=4.0, max_concurrency=2),
        "deribit": VenueLimit(rps=2.0, burst=4.0, max_concurrency=2),
        "defillama": VenueLimit(rps=0.5, burst=2.0, max_concurrency=1),
    }
)
"""保守的缺省限流（自定基线，远低于各所公开上限的量级）。

采集器实现方必须对照官方文档核实各自的限流规则；需要调高时用 `MARKET_VENUE_LIMITS` 覆盖，
或在核实后改这里的默认值并在 README 写明依据。
"""


class Settings(BaseSettings):
    """market 服务的运行配置；字段的环境变量名见各自的 `validation_alias`。

    `http_*` 字段的命名满足 `netkit.HttpSettings`，可直接传给 `RetryPolicy.from_settings`。
    """

    model_config = SettingsConfigDict(frozen=True, extra="ignore", env_file=None)

    # ------------------------------------------------------------ 规格第 8 节
    db_url: str = Field("sqlite:///data/market.db", validation_alias="MARKET_DB_URL")
    symbol: str = Field("BTC", pattern=r"^[A-Z0-9]{1,20}$", validation_alias="MARKET_SYMBOL")
    http_proxy: str | None = Field(None, validation_alias="MARKET_HTTP_PROXY")
    interval_s: Annotated[int, Field(gt=0)] = Field(60, validation_alias="MARKET_INTERVAL_S")
    options_interval_s: Annotated[int, Field(gt=0)] = Field(
        300, validation_alias="MARKET_OPTIONS_INTERVAL_S"
    )
    macro_interval_s: Annotated[int, Field(gt=0)] = Field(
        3600, validation_alias="MARKET_MACRO_INTERVAL_S"
    )
    relay_ingest_url: str = Field(
        "http://127.0.0.1:8081", pattern=r"^https?://", validation_alias="RELAY_INGEST_URL"
    )
    relay_ingest_secret: SecretStr = Field(min_length=1, validation_alias="RELAY_INGEST_SECRET")

    # ------------------------------------------------------------ P2 规格第 8 节：推送
    notify_telegram_bot_token: SecretStr | None = Field(
        None, validation_alias="NOTIFY_TELEGRAM_BOT_TOKEN"
    )
    notify_telegram_chat_id: str | None = Field(None, validation_alias="NOTIFY_TELEGRAM_CHAT_ID")
    notify_feishu_webhook: SecretStr | None = Field(None, validation_alias="NOTIFY_FEISHU_WEBHOOK")
    notify_feishu_secret: SecretStr | None = Field(
        None,
        validation_alias="NOTIFY_FEISHU_SECRET",
        description="飞书自定义机器人的签名密钥；没开签名校验就留空",
    )
    notify_wecom_webhook: SecretStr | None = Field(None, validation_alias="NOTIFY_WECOM_WEBHOOK")
    notify_min_severity: Literal["info", "warn", "alert"] = Field(
        "warn",
        validation_alias="NOTIFY_MIN_SEVERITY",
        description="推送的默认最低严重度；规则文件可按渠道覆盖",
    )

    # ------------------------------------------------------------ 规则与回补
    rules_path: Path | None = Field(None, validation_alias="MARKET_RULES_PATH")
    structure_rules_path: Path | None = Field(
        None,
        validation_alias="MARKET_STRUCTURE_RULES_PATH",
        description="结构规则文件；缺省用包内的 structure_v1.json",
    )
    sentinel_rules_path: Path | None = Field(
        None,
        validation_alias="MARKET_SENTINEL_RULES_PATH",
        description="哨兵规则文件；缺省用包内的 sentinels_v1.json",
    )
    pivots_interval_s: Annotated[int, Field(gt=0)] = Field(
        900, validation_alias="MARKET_PIVOTS_INTERVAL_S", description="pivots 块的发布周期"
    )
    backfill_days: Annotated[int, Field(gt=0)] = Field(
        63,
        validation_alias="MARKET_BACKFILL_DAYS",
        description=(
            "回补的 1m K 线天数。63 = 上一个完整自然月（最长 31 天）+ 当月至今（最长 31 天）再留"
            " 1 天余量：成交量分布的「上月」要求整月覆盖，少于 62 天时它在每月大部分日子是 null"
        ),
    )
    status_path: Path | None = Field(
        Path("data/market.status.json"),
        validation_alias="MARKET_STATUS_PATH",
        description=(
            "运行状态文件：每轮写入上次成功采集 / 发布的时刻，容器探活读它；设为空串（None）则不写"
        ),
    )
    retention_days: Annotated[float, Field(gt=0)] = Field(
        220.0,
        validation_alias="MARKET_RETENTION_DAYS",
        description="1m 条与快照的保留天数；裸 POC 回看 6 个月，不能小于它需要的天数",
    )
    book_depth_pct: Annotated[float, Field(gt=0, le=50)] = Field(
        3.0, validation_alias="MARKET_BOOK_DEPTH_PCT", description="订单簿采集范围：中间价 ±百分比"
    )
    stablecoin_days: Annotated[int, Field(gt=0)] = Field(
        14, validation_alias="MARKET_STABLECOIN_DAYS", description="每轮拉取的稳定币市值天数"
    )

    # ------------------------------------------------------------ 发布与实时价
    publish_retries: Annotated[int, Field(ge=0)] = Field(
        3, validation_alias="MARKET_PUBLISH_RETRIES"
    )
    publish_backoff_s: Annotated[float, Field(ge=0)] = Field(
        2.0, validation_alias="MARKET_PUBLISH_BACKOFF_S"
    )
    publish_timeout_s: Annotated[float, Field(gt=0)] = Field(
        10.0, validation_alias="MARKET_PUBLISH_TIMEOUT_S"
    )
    price_push_interval_s: Annotated[float, Field(gt=0)] = Field(
        1.0, validation_alias="MARKET_PRICE_PUSH_INTERVAL_S", description="实时价推送的最小间隔"
    )
    price_ws_stale_s: Annotated[float, Field(gt=0)] = Field(
        5.0,
        validation_alias="MARKET_PRICE_WS_STALE_S",
        description="行情流超过该秒数没有新价就退回 REST 轮询",
    )
    price_poll_interval_s: Annotated[float, Field(gt=0)] = Field(
        2.0, validation_alias="MARKET_PRICE_POLL_INTERVAL_S", description="REST 兜底轮询间隔"
    )

    # ------------------------------------------------------------ HTTP（netkit.HttpSettings）
    http_timeout_s: Annotated[float, Field(gt=0)] = Field(
        10.0, validation_alias="MARKET_HTTP_TIMEOUT_S"
    )
    http_max_retries: Annotated[int, Field(ge=0)] = Field(
        3, validation_alias="MARKET_HTTP_MAX_RETRIES"
    )
    http_backoff_base_s: Annotated[float, Field(ge=0)] = Field(
        0.5, validation_alias="MARKET_HTTP_BACKOFF_BASE_S"
    )
    http_backoff_max_s: Annotated[float, Field(ge=0)] = Field(
        20.0, validation_alias="MARKET_HTTP_BACKOFF_MAX_S"
    )
    http_backoff_jitter: Annotated[float, Field(ge=0, le=1)] = Field(
        0.2, validation_alias="MARKET_HTTP_BACKOFF_JITTER"
    )
    http_retry_after_max_s: Annotated[float, Field(ge=0)] = Field(
        30.0,
        validation_alias="MARKET_HTTP_RETRY_AFTER_MAX_S",
        description="Retry-After 超过该秒数就不原地等待（周期只有 60 秒，等不起）",
    )
    http_health_fail_threshold: Annotated[int, Field(ge=1)] = Field(
        3, validation_alias="MARKET_HTTP_HEALTH_FAIL_THRESHOLD"
    )
    http_health_stale_cycles: Annotated[float, Field(gt=0)] = Field(
        3.0,
        validation_alias="MARKET_HTTP_HEALTH_STALE_CYCLES",
        description="距最近一次成功超过多少个采集周期判为数据源不可用",
    )
    http_symbol_error_statuses: tuple[int, ...] = Field(
        (400, 404), validation_alias="MARKET_HTTP_SYMBOL_ERROR_STATUSES"
    )
    http_user_agent: str = Field("market-collector/0.1", validation_alias="MARKET_HTTP_USER_AGENT")
    venue_limits: dict[str, VenueLimit] = Field(
        default_factory=dict,
        validation_alias="MARKET_VENUE_LIMITS",
        description='限流覆盖，JSON：{"bybit": {"rps": 8, "burst": 16, "max_concurrency": 4}}',
    )

    # ------------------------------------------------------------ WS
    ws_open_timeout_s: Annotated[float, Field(gt=0)] = Field(
        10.0, validation_alias="MARKET_WS_OPEN_TIMEOUT_S"
    )
    ws_ping_interval_s: Annotated[float, Field(gt=0)] = Field(
        20.0, validation_alias="MARKET_WS_PING_INTERVAL_S"
    )
    ws_ping_timeout_s: Annotated[float, Field(gt=0)] = Field(
        20.0, validation_alias="MARKET_WS_PING_TIMEOUT_S"
    )
    ws_reconnect_max_s: Annotated[float, Field(gt=0)] = Field(
        30.0, validation_alias="MARKET_WS_RECONNECT_MAX_S", description="重连退避的上限"
    )

    @field_validator("relay_ingest_secret", mode="after")
    @classmethod
    def _reject_placeholder(cls, value: SecretStr) -> SecretStr:
        if value.get_secret_value().strip().upper().startswith(_PLACEHOLDER_PREFIX):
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
        if value is not None and value.get_secret_value().strip().upper().startswith(
            _PLACEHOLDER_PREFIX
        ):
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
        "http_proxy",
        "rules_path",
        "status_path",
        "structure_rules_path",
        "sentinel_rules_path",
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

    def notify_channels(self) -> tuple[Literal["telegram", "feishu", "wecom"], ...]:
        """已配置（因而启用）的推送渠道，固定顺序 telegram、feishu、wecom；都没配为空。"""
        enabled: list[Literal["telegram", "feishu", "wecom"]] = []
        if self.notify_telegram_bot_token is not None:
            enabled.append("telegram")
        if self.notify_feishu_webhook is not None:
            enabled.append("feishu")
        if self.notify_wecom_webhook is not None:
            enabled.append("wecom")
        return tuple(enabled)

    def limit_for(self, source: str) -> VenueLimit:
        """某个数据源的限流：环境变量覆盖 > 内置默认 > 兜底（最保守）。"""
        override = self.venue_limits.get(source)
        if override is not None:
            return override
        return DEFAULT_VENUE_LIMITS.get(source, _FALLBACK_LIMIT)

    def health_stale_ms(self, interval_s: int | None = None) -> int:
        """健康过期时长：`http_health_stale_cycles` 个周期；`interval_s` 缺省用主周期。"""
        cycle_s = self.interval_s if interval_s is None else interval_s
        return int(self.http_health_stale_cycles * cycle_s * _MS_PER_S)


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
        options_interval_s=settings.options_interval_s,
        macro_interval_s=settings.macro_interval_s,
        proxy=settings.http_proxy is not None,
        notify_channels=list(settings.notify_channels()),
        notify_min_severity=settings.notify_min_severity,
    )
    return settings
