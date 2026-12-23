"""数据源健康统计：实现已上移到共享包 `netkit.health`，这里原样再导出。"""

from __future__ import annotations

from netkit.health import DEFAULT_GROUP, GroupState, HealthState, HealthTracker

__all__ = ["DEFAULT_GROUP", "GroupState", "HealthState", "HealthTracker"]
