"""HTTP 周边的小工具：网段、客户端 IP、Origin 同源、Content-Type、ETag。全部是纯函数。"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence
from typing import Final
from urllib.parse import urlsplit

type Network = ipaddress.IPv4Network | ipaddress.IPv6Network

UNKNOWN_IP: Final = "unknown"
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}
_JSON_MEDIA_TYPE: Final = "application/json"
_IPV4_NETWORK_PREFIX: Final = 24
_IPV6_NETWORK_PREFIX: Final = 48


def parse_networks(items: Iterable[str]) -> tuple[Network, ...]:
    """把 IP / CIDR 字符串解析成网段。

    Raises:
        ValueError: 有条目不是合法的 IP 或网段。
    """
    networks = []
    for item in items:
        try:
            networks.append(ipaddress.ip_network(item.strip(), strict=False))
        except ValueError as exc:
            raise ValueError(f"不是合法的 IP 或网段: {item!r}") from exc
    return tuple(networks)


def ip_in_networks(ip: str | None, networks: Sequence[Network]) -> bool:
    if ip is None:
        return False
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return False
    return any(addr.version == net.version and addr in net for net in networks)


def is_internal_ip(ip: str | None) -> bool:
    """是否为内网 / 回环 / 链路本地地址（不可能是公网客户端的真实地址）。"""
    if ip is None:
        return False
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback or addr.is_link_local


def network_key(ip: str) -> str:
    """来源所在的网段：IPv4 按 /24、IPv6 按 /48 归并；不是合法地址的原样返回。

    比限速的分桶（`relay.ratelimit.rate_key`）更粗：那边认的是一户，这边认的是一处。
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is None:
            return str(ipaddress.ip_network((addr, _IPV6_NETWORK_PREFIX), strict=False))
        addr = addr.ipv4_mapped
    return str(ipaddress.ip_network((addr, _IPV4_NETWORK_PREFIX), strict=False))


def is_ip(value: str) -> bool:
    """是不是一个合法的 IP 地址。"""
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def resolve_client_ip(
    peer: str | None, forwarded_for: str | None, trusted: Sequence[Network]
) -> str:
    """客户端 IP：只有直连对端是可信代理时才看 `X-Forwarded-For`。

    从右往左走 XFF，跳过可信代理，第一个不可信的地址就是客户端；遇到非法条目立即停下，
    不再信任它左边的任何内容（那部分可由客户端伪造）。
    """
    if peer is None:
        return UNKNOWN_IP
    if not forwarded_for or not ip_in_networks(peer, trusted):
        return peer
    client = peer
    for hop in reversed([part.strip() for part in forwarded_for.split(",") if part.strip()]):
        if not is_ip(hop):
            break
        client = hop
        if not ip_in_networks(hop, trusted):
            break
    return client


def _host_port(netloc: str, scheme: str | None) -> tuple[str, int | None] | None:
    try:
        parts = urlsplit(f"//{netloc}")
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return parts.hostname.lower(), port if port is not None else _DEFAULT_PORTS.get(scheme or "")


def origin_matches_host(origin: str | None, host: str | None) -> bool:
    """`Origin` 与 `Host` 是否同源；没带 Origin 视为通过（非浏览器或同源 GET 式请求）。

    中继在反代后面拿不到可靠的协议，所以只比主机名与端口：Host 不带端口时，
    Origin 必须是该协议的默认端口。
    """
    if origin is None:
        return True
    if host is None:
        return False
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in _DEFAULT_PORTS or not parsed.netloc:
        return False
    origin_hp = _host_port(parsed.netloc, parsed.scheme)
    host_hp = _host_port(host, parsed.scheme)
    return origin_hp is not None and origin_hp == host_hp


def is_json_content_type(value: str | None) -> bool:
    if value is None:
        return False
    return value.split(";", 1)[0].strip().lower() == _JSON_MEDIA_TYPE


def etag_matches(if_none_match: str | None, content_hash: str) -> bool:
    """`If-None-Match` 是否命中（弱比较：忽略 `W/` 前缀；支持列表与 `*`）。"""
    if not if_none_match:
        return False
    target = f'"{content_hash}"'
    for raw in if_none_match.split(","):
        candidate = raw.strip()
        if candidate == "*" or candidate.removeprefix("W/") == target:
            return True
    return False
