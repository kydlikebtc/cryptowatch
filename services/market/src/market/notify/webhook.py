"""三个推送渠道共用的骨架。实现在 `sentinelkit.notify.webhook`，这里原样再导出。"""

from __future__ import annotations

from sentinelkit.notify.webhook import BuildPayload, Judge, WebhookChannel

__all__ = ["BuildPayload", "Judge", "WebhookChannel"]
