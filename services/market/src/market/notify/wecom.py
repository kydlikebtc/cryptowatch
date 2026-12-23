"""企业微信群机器人渠道。实现在 `sentinelkit.notify.wecom`，这里原样再导出。"""

from __future__ import annotations

from sentinelkit.notify.wecom import WECOM_TEXT_MAX_BYTES, build_wecom, wecom_payload, wecom_result

__all__ = ["WECOM_TEXT_MAX_BYTES", "build_wecom", "wecom_payload", "wecom_result"]
