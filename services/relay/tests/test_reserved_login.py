"""多个来源把全局登录名额刷满之后：老用户的网段还进得来，新来源进不来，总量仍有上限。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator

import pytest

from relay.auth import LoginOutcome
from relay.counters import LoginEvent
from relay.models import LoginResult
from relay.runtime import Runtime, build_runtime
from relay.testing import DAY_MS, IssuedCode, MutableClock, SettingsFactory, issue_code

GLOBAL, RESERVED, PER_IP = 20, 4, 3
HOME = "203.0.113.7"
WRONG = "TEST-AAAA-AAAA"

type Start = Callable[..., Runtime]


@pytest.fixture
def start(make_settings: SettingsFactory, clock: MutableClock) -> Iterator[Start]:
    """每调用一次就用同一个库起一个新的运行时：第二次相当于重启。"""
    opened: list[Runtime] = []

    def factory(reserved: int = RESERVED) -> Runtime:
        settings = make_settings(
            login_ip_limit=PER_IP, login_global_limit=GLOBAL, login_reserved_limit=reserved
        )
        opened.append(build_runtime(settings, clock))
        return opened[-1]

    yield factory
    for runtime in opened:
        runtime.close()


def _login(runtime: Runtime, code: str, ip: str) -> LoginOutcome:
    return runtime.auth.login(code, ip=ip, user_agent="ua")


def _flood(runtime: Runtime, attempts: int = 200) -> int:
    """每个来源只试一次，按来源的上限拦不住；返回放行了几次。"""
    outcomes = [
        _login(runtime, WRONG, f"198.{18 + i // 250}.{i % 250}.1").result for i in range(attempts)
    ]
    return sum(result is not LoginResult.RATE_LIMITED for result in outcomes)


@pytest.fixture
def runtime(start: Start) -> Runtime:
    return start()


@pytest.fixture
def code(runtime: Runtime, clock: MutableClock) -> IssuedCode:
    """一位昨天从 HOME 登录过的用户。"""
    issued = issue_code(runtime)
    assert _login(runtime, issued.plaintext, HOME).result is LoginResult.SUCCESS
    clock.advance(s=DAY_MS // 1000)
    return issued


def test_a_returning_user_gets_in_while_strangers_are_refused(
    runtime: Runtime, code: IssuedCode
) -> None:
    assert _flood(runtime) == GLOBAL
    assert _login(runtime, code.plaintext, "203.0.113.99").result is LoginResult.SUCCESS
    stranger = _login(runtime, code.plaintext, "192.0.2.1")
    assert stranger.result is LoginResult.RATE_LIMITED, "码是对的也不行：来源没见过"
    assert stranger.retry_after_s > 0


def test_it_still_works_right_after_a_restart(
    runtime: Runtime, code: IssuedCode, start: Start
) -> None:
    """名单从审计表里来，不靠内存。"""
    runtime.close()
    restarted = start()
    assert _flood(restarted) == GLOBAL
    assert _login(restarted, code.plaintext, HOME).result is LoginResult.SUCCESS


def test_guessing_from_a_known_network_is_still_bounded(runtime: Runtime, code: IssuedCode) -> None:
    del code
    allowed = _flood(runtime)
    for host in range(1, 200):
        outcome = _login(runtime, WRONG, f"203.0.113.{host}")
        allowed += outcome.result is not LoginResult.RATE_LIMITED
    assert allowed == GLOBAL + RESERVED


def test_zero_reserves_nothing(
    runtime: Runtime,
    code: IssuedCode,
    clock: MutableClock,
    start: Start,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """设成 0：名额用满后老来源与新来源一样被拒，算在「全局」那一层，也不为它去查名单。"""
    runtime.close()
    without = start(0)
    caplog.set_level(logging.INFO)
    assert _flood(without) == GLOBAL
    refused = _login(without, code.plaintext, HOME)
    assert refused.result is LoginResult.RATE_LIMITED
    assert 0 < refused.retry_after_s <= 600
    now_ms, stats = clock.now_ms(), without.login_stats
    assert stats.count(LoginEvent.RATE_LIMITED_RESERVED, now_ms, minutes=10) == 0
    assert stats.count(LoginEvent.RATE_LIMITED_GLOBAL, now_ms, minutes=10) == 200 - GLOBAL + 1
    assert not [r for r in caplog.records if r.getMessage() == "known_networks_loaded"]
    clock.advance(s=600)
    assert _login(without, code.plaintext, HOME).result is LoginResult.SUCCESS, "窗口滑过照常能进"


def test_the_per_ip_limit_is_unchanged(runtime: Runtime, code: IssuedCode) -> None:
    del code
    _flood(runtime)
    results = [_login(runtime, WRONG, HOME).result for _ in range(PER_IP + 1)]
    assert results == [LoginResult.INVALID_CODE] * PER_IP + [LoginResult.RATE_LIMITED]


def test_someone_who_logged_in_seconds_ago_counts(runtime: Runtime, clock: MutableClock) -> None:
    """名单刚读过、下一次刷新还没到，这期间第一次登录成功的用户也算。"""
    issued = issue_code(runtime)
    _flood(runtime)
    clock.advance(s=590)
    assert _login(runtime, WRONG, "192.0.2.1").result is LoginResult.RATE_LIMITED  # 名单在这里重读
    clock.advance(s=10)  # 全局名额空出来了，离下一次重读还有 50 秒
    assert _login(runtime, issued.plaintext, HOME).result is LoginResult.SUCCESS
    assert _flood(runtime) == GLOBAL - 1
    assert _login(runtime, issued.plaintext, HOME).result is LoginResult.SUCCESS


def test_ordinary_logins_are_counted_once_and_never_look_up_the_source(
    runtime: Runtime, code: IssuedCode, caplog: pytest.LogCaptureFixture
) -> None:
    """全局名额没满时与从前完全一样：不查名单，一次尝试也只占一个名额。"""
    del code
    caplog.set_level(logging.INFO)
    results = [_login(runtime, WRONG, HOME).result for _ in range(PER_IP + 1)]
    assert results == [LoginResult.INVALID_CODE] * PER_IP + [LoginResult.RATE_LIMITED]
    assert not [r for r in caplog.records if r.getMessage() == "known_networks_loaded"]


def test_a_login_from_over_thirty_days_ago_does_not_count(
    runtime: Runtime, code: IssuedCode, clock: MutableClock
) -> None:
    clock.advance(s=30 * DAY_MS // 1000)
    _flood(runtime)
    assert _login(runtime, code.plaintext, HOME).result is LoginResult.RATE_LIMITED


def test_refusals_are_counted_apart(
    runtime: Runtime, code: IssuedCode, clock: MutableClock
) -> None:
    del code
    _flood(runtime, GLOBAL + 5)
    for host in range(1, RESERVED + 4):
        _login(runtime, WRONG, f"203.0.113.{host}")
    now_ms, stats = clock.now_ms(), runtime.login_stats
    assert stats.count(LoginEvent.RATE_LIMITED_GLOBAL, now_ms, minutes=10) == 5
    assert stats.count(LoginEvent.RATE_LIMITED_RESERVED, now_ms, minutes=10) == 3


def test_admissions_are_logged_without_the_source(
    runtime: Runtime, code: IssuedCode, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    _flood(runtime)
    caplog.clear()
    _login(runtime, code.plaintext, HOME)
    (admitted,) = [r for r in caplog.records if r.getMessage() == "login_reserved_slot_used"]
    assert vars(admitted)["ctx"] == {"reserved_limit": RESERVED, "global_limit": GLOBAL}
