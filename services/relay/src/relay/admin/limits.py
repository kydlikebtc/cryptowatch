"""管理后台的上限与时间窗。

规格 10 给了默认值但第 14 节没有对应环境变量的都放在这里；要做成可配置时，
由中继接线模块在 `relay.config` 里加变量，再传一个 `AdminLimits` 进来。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["DEFAULT_LIMITS", "AdminLimits"]


@dataclass(frozen=True, slots=True)
class AdminLimits:
    # 登录限速：规格 10 默认 5 次 / 10 分钟（按直连来源 IP）；全局上限防止换着来源试。
    login_ip_limit: int = 5
    login_global_limit: int = 50
    login_window_s: int = 600
    max_sessions: int = 20  # 同时有效的管理会话数，超出时最早登录的失效

    max_body_bytes: int = 16 * 1024
    max_days: int = 3650
    max_devices: int = 100
    max_label_chars: int = 200  # 与订阅码表的列宽一致
    max_note_chars: int = 500

    # 会话的 `last_seen_at` 至多每 30 秒刷新一次、SSE 每 20 秒校验一次：3 分钟没动静就算离线。
    online_window_s: int = 180

    default_audit_hours: int = 24
    max_audit_hours: int = 720  # 登录审计默认只保留 30 天
    audit_rows: int = 500
    share_window_h: int = 24

    archive_stats_ttl_s: int = 60
    version_touch_interval_s: int = 300  # 版本没变时，「最近出现」至多多久写一次库
    observer_drain_s: float = 5.0  # 退出时最多等旁路队列多久


DEFAULT_LIMITS: Final = AdminLimits()
