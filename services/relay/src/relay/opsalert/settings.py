"""运维告警的环境变量 `RELAY_OPS_*`，以及交给 `sentinelkit.notify` 的窄接口。

与哨兵群的 `NOTIFY_*` 分开：运维消息只该进运维群，用单独的机器人。全部可以不填；
一个渠道都没有时照常判断，只记日志与管理后台。令牌、webhook 与心跳地址都是密钥，日志里只写有没有。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

import httpx
from pydantic import Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from sentinelkit import ChannelName

__all__ = ["CHANNEL_ENV", "NotifyAdapter", "OpsSettings"]

CHANNEL_ENV: Final[dict[ChannelName, tuple[str, ...]]] = {
    "telegram": ("RELAY_OPS_TELEGRAM_BOT_TOKEN", "RELAY_OPS_TELEGRAM_CHAT_ID"),
    "feishu": ("RELAY_OPS_FEISHU_WEBHOOK",),
    "wecom": ("RELAY_OPS_WECOM_WEBHOOK",),
}
"""启用每个渠道必须设置的环境变量，给命令行提示用。"""

_USER_AGENT: Final = "relay-ops/0.1"
_PLACEHOLDER_PREFIX: Final = "CHANGE_ME"
_PROXY_SCHEMES: Final = frozenset({"http", "https", "socks5", "socks5h"})
_HEARTBEAT_SCHEMES: Final = frozenset({"http", "https"})


@dataclass(frozen=True, slots=True)
class NotifyAdapter:
    """满足 `sentinelkit.notify.settings.NotifySettings`：字段名是那边定的。"""

    http_proxy: str | None
    http_user_agent: str
    notify_telegram_bot_token: SecretStr | None
    notify_telegram_chat_id: str | None
    notify_feishu_webhook: SecretStr | None
    notify_feishu_secret: SecretStr | None
    notify_wecom_webhook: SecretStr | None


def _is_url(raw: str, schemes: frozenset[str]) -> bool:
    try:
        parsed = httpx.URL(raw)
    except httpx.InvalidURL:
        return False
    return parsed.scheme in schemes and bool(parsed.host)


class OpsSettings(BaseSettings):
    """`relay serve` 的完整配置包含这些字段；`admin ops-test` 只装载这一份。"""

    model_config = SettingsConfigDict(
        env_prefix="RELAY_", frozen=True, extra="ignore", env_ignore_empty=True
    )

    ops_enabled: bool = Field(default=True, description="关掉就不判断、不推送、不发心跳")
    ops_telegram_bot_token: SecretStr | None = None
    ops_telegram_chat_id: str | None = Field(default=None, validate_default=True)
    ops_feishu_webhook: SecretStr | None = None
    ops_feishu_secret: SecretStr | None = Field(
        default=None, description="飞书机器人的签名密钥；没开签名校验就不填"
    )
    ops_wecom_webhook: SecretStr | None = None
    ops_http_proxy: str | None = Field(default=None, description="推送与心跳共用的出站代理")
    ops_heartbeat_url: SecretStr | None = Field(
        default=None, description="每分钟 GET 一次；收不到时由外面的监控报警"
    )
    ops_backup_status_path: Path | None = Field(
        default=None, description="备份脚本写的状态文件；不设就不判断备份"
    )

    @field_validator(
        "ops_telegram_bot_token",
        "ops_telegram_chat_id",
        "ops_feishu_webhook",
        "ops_feishu_secret",
        "ops_wecom_webhook",
        "ops_http_proxy",
        "ops_heartbeat_url",
        "ops_backup_status_path",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator(
        "ops_telegram_bot_token",
        "ops_feishu_webhook",
        "ops_feishu_secret",
        "ops_wecom_webhook",
        "ops_heartbeat_url",
        mode="after",
    )
    @classmethod
    def _not_a_placeholder(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and value.get_secret_value().strip().upper().startswith(
            _PLACEHOLDER_PREFIX
        ):
            raise ValueError("仍是 .env.example 里的占位值；不用就留空")
        return value

    @field_validator("ops_feishu_webhook", "ops_wecom_webhook", mode="after")
    @classmethod
    def _webhook_is_https(cls, value: SecretStr | None) -> SecretStr | None:
        # 报错信息里不带取值：webhook 地址本身就是密钥。下面几项同理。
        if value is not None and not _is_url(value.get_secret_value(), frozenset({"https"})):
            raise ValueError("webhook 必须是 https:// 开头的完整地址")
        return value

    @field_validator("ops_heartbeat_url", mode="after")
    @classmethod
    def _heartbeat_is_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not _is_url(value.get_secret_value(), _HEARTBEAT_SCHEMES):
            raise ValueError("必须是 http:// 或 https:// 开头的完整地址")
        return value

    @field_validator("ops_http_proxy", mode="after")
    @classmethod
    def _proxy_is_url(cls, value: str | None) -> str | None:
        if value is not None and not _is_url(value, _PROXY_SCHEMES):
            raise ValueError("必须是 http://、https:// 或 socks5:// 开头的代理地址")
        return value

    @field_validator("ops_telegram_chat_id", mode="after")
    @classmethod
    def _telegram_is_a_pair(cls, value: str | None, info: ValidationInfo) -> str | None:
        # 令牌自己没通过校验时不在 data 里：那一条错误已经够清楚，不再追加。
        if "ops_telegram_bot_token" in info.data and (
            (info.data["ops_telegram_bot_token"] is None) != (value is None)
        ):
            raise ValueError("要与 RELAY_OPS_TELEGRAM_BOT_TOKEN 同时设置或同时留空")
        return value

    @field_validator("ops_feishu_secret", mode="after")
    @classmethod
    def _feishu_secret_needs_webhook(
        cls, value: SecretStr | None, info: ValidationInfo
    ) -> SecretStr | None:
        if value is not None and info.data.get("ops_feishu_webhook", value) is None:
            raise ValueError("设置了它就要同时设置 RELAY_OPS_FEISHU_WEBHOOK")
        return value

    def ops_channels(self) -> tuple[ChannelName, ...]:
        """已配置的渠道，固定顺序。"""
        configured: dict[ChannelName, bool] = {
            "telegram": self.ops_telegram_bot_token is not None,
            "feishu": self.ops_feishu_webhook is not None,
            "wecom": self.ops_wecom_webhook is not None,
        }
        return tuple(name for name, is_set in configured.items() if is_set)

    def ops_notify(self) -> NotifyAdapter:
        return NotifyAdapter(
            http_proxy=self.ops_http_proxy,
            http_user_agent=_USER_AGENT,
            notify_telegram_bot_token=self.ops_telegram_bot_token,
            notify_telegram_chat_id=self.ops_telegram_chat_id,
            notify_feishu_webhook=self.ops_feishu_webhook,
            notify_feishu_secret=self.ops_feishu_secret,
            notify_wecom_webhook=self.ops_wecom_webhook,
        )
