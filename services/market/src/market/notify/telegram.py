"""Telegram Bot 渠道。实现在 `sentinelkit.notify.telegram`，这里原样再导出。"""

from __future__ import annotations

from sentinelkit.notify.telegram import (
    TELEGRAM_API_URL,
    build_telegram,
    telegram_payload,
    telegram_result,
    telegram_url,
)

__all__ = [
    "TELEGRAM_API_URL",
    "build_telegram",
    "telegram_payload",
    "telegram_result",
    "telegram_url",
]
