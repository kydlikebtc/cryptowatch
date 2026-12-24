"""客户端 IP 解析、网段解析、Origin 同源、ETag 匹配。"""

from __future__ import annotations

import pytest

from relay.netutil import (
    etag_matches,
    ip_in_networks,
    is_json_content_type,
    network_key,
    origin_matches_host,
    parse_networks,
    resolve_client_ip,
)

TRUSTED = parse_networks(("10.0.0.0/8", "127.0.0.1", "::1"))


def test_parse_networks_accepts_ip_and_cidr() -> None:
    assert ip_in_networks("10.2.3.4", TRUSTED)
    assert ip_in_networks("127.0.0.1", TRUSTED)
    assert ip_in_networks("::1", TRUSTED)
    assert not ip_in_networks("192.0.2.1", TRUSTED)
    assert not ip_in_networks("garbage", TRUSTED)
    assert not ip_in_networks(None, TRUSTED)


def test_parse_networks_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="网段"):
        parse_networks(("not-a-network",))


@pytest.mark.parametrize(
    ("peer", "xff", "expected"),
    [
        # 直连对端不可信：忽略 XFF（防伪造）
        ("203.0.113.5", "1.2.3.4", "203.0.113.5"),
        # 可信代理：取最右侧第一个非可信地址
        ("10.0.0.2", "198.51.100.7", "198.51.100.7"),
        ("10.0.0.2", "6.6.6.6, 198.51.100.7, 10.0.0.9", "198.51.100.7"),
        # 全是可信地址：取最左
        ("10.0.0.2", "10.0.0.5, 10.0.0.6", "10.0.0.5"),
        # 没有 XFF / 空 XFF
        ("10.0.0.2", None, "10.0.0.2"),
        ("10.0.0.2", " , ", "10.0.0.2"),
        # XFF 里有非法条目：到此为止，不再向左信任
        ("10.0.0.2", "198.51.100.7, bogus, 10.0.0.9", "10.0.0.9"),
        ("10.0.0.2", "bogus", "10.0.0.2"),
        (None, "1.2.3.4", "unknown"),
    ],
)
def test_resolve_client_ip(peer: str | None, xff: str | None, expected: str) -> None:
    assert resolve_client_ip(peer, xff, TRUSTED) == expected


@pytest.mark.parametrize(
    ("origin", "host", "ok"),
    [
        (None, "desk.example.com", True),
        ("https://desk.example.com", "desk.example.com", True),
        ("https://DESK.example.com", "desk.example.com", True),
        ("http://localhost:5173", "localhost:5173", True),
        ("https://desk.example.com:443", "desk.example.com", True),
        ("http://desk.example.com:80", "desk.example.com", True),
        ("https://evil.example.com", "desk.example.com", False),
        ("https://desk.example.com:8443", "desk.example.com", False),
        ("null", "desk.example.com", False),
        ("garbage", "desk.example.com", False),
        ("https://desk.example.com", None, False),
    ],
)
def test_origin_matches_host(origin: str | None, host: str | None, ok: bool) -> None:
    assert origin_matches_host(origin, host) is ok


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("application/json", True),
        ("application/json; charset=utf-8", True),
        ("Application/JSON", True),
        ("text/plain", False),
        ("application/x-www-form-urlencoded", False),
        (None, False),
    ],
)
def test_is_json_content_type(value: str | None, ok: bool) -> None:
    assert is_json_content_type(value) is ok


@pytest.mark.parametrize(
    ("header", "ok"),
    [
        ('"abc"', True),
        ('W/"abc"', True),
        ('"zzz", "abc"', True),
        ("*", True),
        ('"zzz"', False),
        ("abc", False),
        ("", False),
        (None, False),
    ],
)
def test_etag_matches(header: str | None, ok: bool) -> None:
    assert etag_matches(header, "abc") is ok


@pytest.mark.parametrize(
    ("ip", "expected"),
    [
        ("198.51.100.77", "198.51.100.0/24"),
        ("::ffff:198.51.100.77", "198.51.100.0/24"),  # 双栈监听时 IPv4 来源的写法
        ("2001:db8:1:2:3::4", "2001:db8:1::/48"),
        ("unknown", "unknown"),
        ("", ""),
    ],
)
def test_network_key(ip: str, expected: str) -> None:
    assert network_key(ip) == expected
