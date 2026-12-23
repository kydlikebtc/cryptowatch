"""推送对运行配置的全部要求：窄协议，各服务的 `Settings` 有同名字段即可直接传入。

字段都是只读的；令牌与 webhook 用 `SecretStr`，任何日志里都不许出现它们的取值。
"""

from __future__ import annotations

from typing import Protocol

from pydantic import SecretStr

__all__ = ["HttpClientSettings", "NotifySettings"]


class HttpClientSettings(Protocol):
    """构造渠道 HTTP 客户端需要的两项。"""

    @property
    def http_proxy(self) -> str | None:
        """出站代理地址；不走代理为 None。"""
        ...

    @property
    def http_user_agent(self) -> str:
        """请求的 User-Agent。"""
        ...


class NotifySettings(HttpClientSettings, Protocol):
    """各渠道的令牌与地址，对应环境变量 `NOTIFY_*`；没有配置为 None，即该渠道禁用。

    Telegram 的令牌与会话要么都有、要么都没有；飞书的签名密钥只在机器人开了签名校验时才有。
    这两条约束由各服务加载配置时校验，这里不重复检查。
    """

    @property
    def notify_telegram_bot_token(self) -> SecretStr | None: ...

    @property
    def notify_telegram_chat_id(self) -> str | None: ...

    @property
    def notify_feishu_webhook(self) -> SecretStr | None: ...

    @property
    def notify_feishu_secret(self) -> SecretStr | None: ...

    @property
    def notify_wecom_webhook(self) -> SecretStr | None: ...
