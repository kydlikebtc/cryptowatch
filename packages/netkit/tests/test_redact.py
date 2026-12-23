"""错误文本脱敏。"""

from __future__ import annotations

import pytest

from netkit import describe_error, redact_userinfo


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("没有地址", "没有地址"),
        ("https://host/path?x=1", "https://host/path?x=1"),
        ("http://TOKEN@host:1 坏了", "http://***@host:1 坏了"),
        ("a socks5://u:p@h, b wss://u:p@ss@h/ws", "a socks5://***@h, b wss://***@h/ws"),
        ("http://u:pa/ss@host", "http://***@host"),
        ("联系 ops@example.com", "联系 ops@example.com"),
    ],
)
def test_redact_userinfo(text: str, expected: str) -> None:
    assert redact_userinfo(text) == expected


def test_describe_error_names_the_type_and_hides_credentials() -> None:
    assert describe_error(TimeoutError()) == "TimeoutError"
    assert describe_error(OSError(" 断了 ")) == "OSError: 断了"
    assert describe_error(ValueError("http://TOKEN@h")) == "ValueError: http://***@h"
