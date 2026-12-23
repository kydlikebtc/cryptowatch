"""错误文本脱敏：健康条目与日志里不许带出 URL 里的用户名、密码或令牌。"""

from __future__ import annotations

import re
from typing import Final

__all__ = ["describe_error", "redact_userinfo"]

# 取到同一段文字里最后一个 @：密码里可能有没转义的 @ 或 /，宁可多盖不可漏
_USERINFO: Final = re.compile(r"://\S*@")
_MASKED: Final = "://***@"


def redact_userinfo(text: str) -> str:
    """把文本里每个 URL 的用户名密码段换成 `***`，其余原样。"""
    return _USERINFO.sub(_MASKED, text)


def describe_error(exc: BaseException) -> str:
    """异常的简短说明：类型名 + 脱敏后的消息；没有消息就只有类型名。"""
    text = redact_userinfo(str(exc).strip())
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__
