"""按 `Settings` 构造已配置的推送渠道。

令牌与 webhook 只在这里从 `Settings`（环境变量）里取出来，直接交给渠道；本模块的日志只写
渠道名，不写任何取值。
"""

from __future__ import annotations

from collections.abc import Callable

from common.clock import SystemClock
from common.logging import get_logger
from market.config import Settings
from market.notify.feishu import build_feishu
from market.notify.http import build_client
from market.notify.telegram import build_telegram
from market.notify.types import Channel
from market.notify.wecom import build_wecom
from market.rules.p2 import load_sentinel_rules
from market.sentinel.types import ChannelName, EngineCfg

__all__ = ["CHANNEL_ENV", "build_channel", "build_channels"]

_log = get_logger(__name__)

CHANNEL_ENV: dict[ChannelName, tuple[str, ...]] = {
    "telegram": ("NOTIFY_TELEGRAM_BOT_TOKEN", "NOTIFY_TELEGRAM_CHAT_ID"),
    "feishu": ("NOTIFY_FEISHU_WEBHOOK",),
    "wecom": ("NOTIFY_WECOM_WEBHOOK",),
}
"""启用每个渠道必须配置的环境变量（给用户看的提示用；`NOTIFY_FEISHU_SECRET` 是可选的）。"""


def build_channel(
    name: ChannelName,
    settings: Settings,
    cfg: EngineCfg,
    *,
    now_ms: Callable[[], int] | None = None,
) -> Channel | None:
    """构造一个渠道；它没有配置时返回 None。

    Args:
        cfg: 取 `notify.timeout_s`（单次请求超时）与 `categories`（类别中文名）。
        now_ms: 飞书签名用的时钟；缺省用系统时钟。
    """
    timeout_s, cat_names = cfg.notify.timeout_s, cfg.categories
    token, chat_id = settings.notify_telegram_bot_token, settings.notify_telegram_chat_id
    if name == "telegram" and token is not None and chat_id is not None:
        return build_telegram(
            build_client(settings, timeout_s),
            token=token.get_secret_value(),
            chat_id=chat_id,
            cat_names=cat_names,
            timeout_s=timeout_s,
        )
    if name == "feishu" and settings.notify_feishu_webhook is not None:
        secret = settings.notify_feishu_secret
        return build_feishu(
            build_client(settings, timeout_s),
            webhook=settings.notify_feishu_webhook.get_secret_value(),
            secret=None if secret is None else secret.get_secret_value(),
            cat_names=cat_names,
            timeout_s=timeout_s,
            now_ms=now_ms or SystemClock().now_ms,
        )
    if name == "wecom" and settings.notify_wecom_webhook is not None:
        return build_wecom(
            build_client(settings, timeout_s),
            webhook=settings.notify_wecom_webhook.get_secret_value(),
            cat_names=cat_names,
            timeout_s=timeout_s,
        )
    return None


def build_channels(settings: Settings) -> tuple[Channel, ...]:
    """按环境变量构造已配置的渠道（顺序 telegram、feishu、wecom）；未配置的不构造。

    `settings.notify_channels()` 给出已配置的渠道名。一个都没配时返回空 tuple（推送整体禁用）。
    """
    names = settings.notify_channels()
    if not names:
        _log.info("notify_channels_built", channels=[], reason="none_configured")
        return ()
    cfg = load_sentinel_rules(settings.sentinel_rules_path)
    built = tuple(
        channel for name in names if (channel := build_channel(name, settings, cfg)) is not None
    )
    _log.info(
        "notify_channels_built",
        channels=[channel.name for channel in built],
        timeout_s=cfg.notify.timeout_s,
        proxy=settings.http_proxy is not None,
        feishu_signed=settings.notify_feishu_secret is not None,
    )
    return built
