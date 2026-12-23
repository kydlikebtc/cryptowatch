"""推送通道的类型与协议（P2 规格 4.4）。实现在 `sentinelkit.notify.types`，这里原样再导出。"""

from __future__ import annotations

from sentinelkit.notify.types import Channel, SendResult
from sentinelkit.reexport import rehome

__all__ = ["Channel", "SendResult"]

rehome(__name__, Channel, SendResult)
