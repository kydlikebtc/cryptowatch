"""每个渠道的待发队列与后台任务。实现在 `sentinelkit.notify.lanes`，这里原样再导出。"""

from __future__ import annotations

from sentinelkit.notify.lanes import Lane, LaneDeps, SkipReason, skip_reason

__all__ = ["Lane", "LaneDeps", "SkipReason", "skip_reason"]
