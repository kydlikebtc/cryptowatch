"""出站代理地址的格式校验：REST 与 WebSocket 两边都认得才放行。"""

from __future__ import annotations

from typing import Final
from urllib.parse import urlsplit

__all__ = ["check_proxy_url"]

_SCHEMES: Final = ("http", "https", "socks5", "socks5h")
_SHAPE: Final = "应形如 http://主机:端口 或 socks5://用户名:密码@主机:端口"


def check_proxy_url(value: str) -> str:
    """原样返回合法的代理地址。

    只有用户名、没有密码的写法 REST 客户端接受、WebSocket 客户端拒绝；不在启动时拦下，就会变成
    「REST 正常、所有实时流连不上」。

    Raises:
        ValueError: 格式不对；说明里不带原值（里面可能有凭据）。
    """
    try:
        parts = urlsplit(value)
        host, _port = parts.hostname, parts.port  # 端口不是数字时在这里抛错，原文带取值
    except ValueError:
        raise ValueError(f"代理地址解析不了，{_SHAPE}；密码里的特殊字符要转义") from None
    if parts.scheme not in _SCHEMES:
        raise ValueError(f"代理地址的协议只能是 {' / '.join(_SCHEMES)}，{_SHAPE}")
    if not host:
        raise ValueError(f"代理地址缺主机名，{_SHAPE}")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError(f"代理地址不能带路径或参数，{_SHAPE}")
    if parts.username is not None and parts.password is None:
        raise ValueError("代理地址只有用户名没有密码：WebSocket 连不上；没有密码就写成「用户名:@」")
    return value
