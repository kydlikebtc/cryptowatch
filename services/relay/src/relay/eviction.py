"""设备淘汰策略：纯函数，不碰数据库与时钟。"""

from __future__ import annotations

from collections.abc import Sequence

from relay.models import EvictionPolicy, Session


def pick_session_to_evict(sessions: Sequence[Session], policy: EvictionPolicy) -> Session:
    """从同一订阅码的有效会话里选出该踢的一个。

    - `least_recently_active`：踢 `last_seen_at` 最早的（最久没用的设备）。
    - `oldest_login`：踢 `created_at` 最早的（最早登录的设备）。

    时间相同则踢 id 最小的，保证结果确定。

    Raises:
        ValueError: `sessions` 为空。
    """
    if not sessions:
        raise ValueError("没有可淘汰的会话")
    if policy is EvictionPolicy.OLDEST_LOGIN:
        return min(sessions, key=lambda s: (s.created_at, s.id))
    return min(sessions, key=lambda s: (s.last_seen_at, s.id))
