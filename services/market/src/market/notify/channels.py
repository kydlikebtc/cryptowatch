"""按 `Settings` 构造已配置的推送渠道。

单个渠道的构造在 `sentinelkit.notify.channels`；这里只决定用哪份规则文件。
"""

from __future__ import annotations

from common.logging import get_logger
from market.config import Settings
from market.notify.types import Channel
from market.rules.p2 import load_sentinel_rules
from sentinelkit.notify import channels as kit
from sentinelkit.notify.channels import CHANNEL_ENV, build_channel

__all__ = ["CHANNEL_ENV", "build_channel", "build_channels"]

_log = get_logger(__name__)


def build_channels(settings: Settings) -> tuple[Channel, ...]:
    """按环境变量构造已配置的渠道（顺序 telegram、feishu、wecom）；未配置的不构造。

    `settings.notify_channels()` 给出已配置的渠道名。一个都没配时返回空 tuple（推送整体禁用），
    也不去读规则文件。
    """
    if not settings.notify_channels():
        _log.info("notify_channels_built", channels=[], reason="none_configured")
        return ()
    return kit.build_channels(settings, load_sentinel_rules(settings.sentinel_rules_path))
