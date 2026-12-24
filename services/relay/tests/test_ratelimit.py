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


# ---------------------------------------------------------------- 预留名额


def _reserved(
    *, ip_limit: int = 10, global_limit: int = 2, reserved_limit: int = 2
) -> LoginRateLimiter:
    return LoginRateLimiter(
        ip_limit=ip_limit,
        global_limit=global_limit,
        reserved_limit=reserved_limit,
        window_s=WINDOW_S,
    )


def _fill_global(limiter: LoginRateLimiter, count: int, now_ms: int = 0) -> None:
    for i in range(count):
        assert limiter.check_and_record(f"10.0.0.{i}", now_ms).allowed


def test_known_sources_use_the_reserved_slots_only_after_the_global_ones_are_gone() -> None:
    limiter = _reserved()
    first = limiter.check_and_record("192.0.2.1", 0, known=True)
    assert (first.allowed, first.reserved) == (True, False), "全局还有名额时不动预留的"
    limiter.check_and_record("192.0.2.2", 0, known=True)
    for i in range(2):
        used = limiter.check_and_record(f"192.0.2.{10 + i}", 1, known=True)
        assert (used.allowed, used.reserved) == (True, True)
    assert limiter.check_and_record("198.51.100.1", 2).scope == "global"
    gone = limiter.check_and_record("192.0.2.20", 2, known=True)
    assert (gone.allowed, gone.scope) == (False, "reserved")


def test_reserved_attempts_still_count_against_the_ip() -> None:
    limiter = _reserved(ip_limit=3, reserved_limit=50)
    _fill_global(limiter, 2)
    results = [limiter.check_and_record("192.0.2.1", 1, known=True) for _ in range(5)]
    assert [r.allowed for r in results] == [True, True, True, False, False]
    assert results[-1].scope == "ip"


def test_reserved_window_slides_too() -> None:
    limiter = _reserved(reserved_limit=1)
    _fill_global(limiter, 2, now_ms=300_000)
    assert limiter.check_and_record("192.0.2.1", 300_000, known=True).allowed
    blocked = limiter.check_and_record("192.0.2.2", 400_000, known=True)
    assert (blocked.allowed, blocked.retry_after_s) == (False, 500)
    assert limiter.check_and_record("192.0.2.2", 900_000, known=True).allowed


def test_used_reserved_slots_come_back_even_when_the_global_ones_are_full_again() -> None:
    """持续被刷的情形：全局名额每个窗口都立刻又满，预留的那份必须自己滑出去。"""
    limiter = _reserved(reserved_limit=1)
    _fill_global(limiter, 2, now_ms=0)
    assert limiter.check_and_record("192.0.2.1", 0, known=True).reserved
    _fill_global(limiter, 2, now_ms=600_000)
    again = limiter.check_and_record("192.0.2.1", 600_000, known=True)
    assert (again.allowed, again.reserved) == (True, True)


def test_a_known_source_waits_for_whichever_slot_frees_first() -> None:
    limiter = _reserved(reserved_limit=1)
    _fill_global(limiter, 2, now_ms=0)
    assert limiter.check_and_record("192.0.2.1", 200_000, known=True).reserved
    # 全局的先到期：600 秒 - 300 秒；预留的要再等 200 秒。
    assert limiter.check_and_record("192.0.2.2", 300_000, known=True).retry_after_s == 300


def test_total_attempts_stay_bounded_even_if_every_source_looks_known() -> None:
    limiter = _reserved(global_limit=30, reserved_limit=5)
    allowed = sum(
        limiter.check_and_record(f"192.0.2.{i % 250}", i, known=True).allowed for i in range(500)
    )
    assert allowed == 35


def test_without_reserved_slots_known_sources_are_treated_like_the_rest() -> None:
    limiter = _reserved(reserved_limit=0)
    _fill_global(limiter, 2)
    assert limiter.check_and_record("192.0.2.1", 1, known=True).scope == "global"


def test_rejects_a_negative_reserve() -> None:
    with pytest.raises(ValueError, match="不能为负"):
        _reserved(reserved_limit=-1)
