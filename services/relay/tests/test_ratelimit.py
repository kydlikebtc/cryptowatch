"""登录限速：按 IP 与全局的滑动窗口。"""

from __future__ import annotations

import pytest

from relay.ratelimit import LoginRateLimiter, rate_key

WINDOW_S = 600


def _limiter(ip_limit: int = 3, global_limit: int = 100) -> LoginRateLimiter:
    return LoginRateLimiter(ip_limit=ip_limit, global_limit=global_limit, window_s=WINDOW_S)


def test_allows_up_to_ip_limit_then_blocks() -> None:
    limiter = _limiter(ip_limit=3)
    assert all(limiter.check_and_record("1.1.1.1", 1000 + i).allowed for i in range(3))
    blocked = limiter.check_and_record("1.1.1.1", 2000)
    assert not blocked.allowed
    assert blocked.scope == "ip"
    assert 0 < blocked.retry_after_s <= WINDOW_S


def test_other_ip_unaffected() -> None:
    limiter = _limiter(ip_limit=1)
    assert limiter.check_and_record("1.1.1.1", 0).allowed
    assert not limiter.check_and_record("1.1.1.1", 1).allowed
    assert limiter.check_and_record("2.2.2.2", 2).allowed


def test_window_slides() -> None:
    limiter = _limiter(ip_limit=2)
    assert limiter.check_and_record("1.1.1.1", 0).allowed
    assert limiter.check_and_record("1.1.1.1", 300_000).allowed
    assert not limiter.check_and_record("1.1.1.1", 599_999).allowed
    # 第一次尝试滑出窗口后放行一次
    assert limiter.check_and_record("1.1.1.1", 600_000).allowed
    assert not limiter.check_and_record("1.1.1.1", 600_001).allowed


def test_retry_after_points_to_oldest_expiry() -> None:
    limiter = _limiter(ip_limit=1)
    limiter.check_and_record("1.1.1.1", 0)
    assert limiter.check_and_record("1.1.1.1", 590_000).retry_after_s == 10


def test_blocked_attempts_do_not_extend_the_window() -> None:
    limiter = _limiter(ip_limit=1)
    limiter.check_and_record("1.1.1.1", 0)
    for t in range(1, 50):
        assert not limiter.check_and_record("1.1.1.1", t * 1000).allowed
    assert limiter.check_and_record("1.1.1.1", 600_000).allowed


def test_global_limit() -> None:
    limiter = _limiter(ip_limit=10, global_limit=3)
    for i in range(3):
        assert limiter.check_and_record(f"10.0.0.{i}", i).allowed
    blocked = limiter.check_and_record("10.0.0.99", 10)
    assert not blocked.allowed
    assert blocked.scope == "global"


def test_stale_ip_entries_are_pruned() -> None:
    limiter = _limiter()
    for i in range(20):
        limiter.check_and_record(f"10.0.0.{i}", 0)
    limiter.check_and_record("10.9.9.9", 700_000)
    assert limiter.tracked_ips == 1


def test_ipv6_grouped_by_slash_64() -> None:
    assert rate_key("2001:db8:1:2::1") == rate_key("2001:db8:1:2:ffff::9")
    assert rate_key("2001:db8:1:2::1") != rate_key("2001:db8:1:3::1")
    assert rate_key("192.0.2.7") == "192.0.2.7"
    assert rate_key("not-an-ip") == "not-an-ip"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"ip_limit": 0, "global_limit": 1, "window_s": 1},
        {"ip_limit": 1, "global_limit": 0, "window_s": 1},
        {"ip_limit": 1, "global_limit": 1, "window_s": 0},
    ],
)
def test_rejects_non_positive_config(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="必须为正"):
        LoginRateLimiter(**kwargs)
