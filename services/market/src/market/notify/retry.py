"""带退避的发送循环。实现在 `sentinelkit.notify.retry`，这里原样再导出。"""

from __future__ import annotations

from sentinelkit.notify.retry import Outcome, Sleep, backoff_s, pause_s, send_with_retry

__all__ = ["Outcome", "Sleep", "backoff_s", "pause_s", "send_with_retry"]
