"""疑似共享的判断：三条规则各自的边界、列出哪些订阅码、规则文件本身。"""

from __future__ import annotations

import json

import pytest

from relay import sharing
from relay.config import ConfigError
from relay.models import CodeStatus, LoginResult, SubscriptionCode, SuccessfulLogin
from relay.runtime import Runtime
from relay.sharing import (
    SharingReason,
    SharingReport,
    SharingRules,
    evaluate_sharing,
    load_sharing_rules,
    read_sharing,
)
from relay.testing import START_MS, issue_code

RULES = SharingRules(
    rule_version="test", window_h=24, max_gap_min=30, min_networks=2, min_evictions=3
)
MIN_MS = 60_000
HOUR_MS = 60 * MIN_MS


def _code(code_id: int = 1, *, devices: int = 2) -> SubscriptionCode:
    return SubscriptionCode(
        id=code_id,
        code_hash="h",
        label=f"码{code_id}",
        expires_at=START_MS,
        max_devices=devices,
        status=CodeStatus.ACTIVE,
        note=None,
        created_at=0,
    )


def _login(ip: str, at_min: float, *, evicted: int = 0, code_id: int = 1) -> SuccessfulLogin:
    return SuccessfulLogin(code_id=code_id, ip=ip, at=int(at_min * MIN_MS), evicted=evicted)


def _judge(*logins: SuccessfulLogin, devices: int = 2) -> SharingReport:
    (report,) = evaluate_sharing(logins, {1: _code(devices=devices)}, RULES)
    return report


def test_more_sources_than_devices() -> None:
    """同一网段里的不同地址也算不同来源；刚好等于上限不算。"""
    logins = [_login(f"198.51.100.{n}", n * 60) for n in range(3)]
    over = _judge(*logins, devices=2)
    assert (over.distinct_ips, over.distinct_networks) == (3, 1)
    assert over.reasons == (SharingReason.TOO_MANY_SOURCES,)
    assert over.suspected is True
    assert over.min_gap_ms is None, "只有一个网段，谈不上换网段的间隔"
    level = _judge(*logins, devices=3)
    assert (level.reasons, level.suspected) == ((), False)


@pytest.mark.parametrize(
    ("gap_ms", "suspected"), [(30 * MIN_MS, True), (30 * MIN_MS + 1, False), (0, True)]
)
def test_switching_networks_within_thirty_minutes(gap_ms: int, suspected: bool) -> None:
    first = _login("198.51.100.1", 0)
    second = SuccessfulLogin(code_id=1, ip="203.0.113.1", at=gap_ms, evicted=0)
    report = _judge(second, first)  # 先后以时刻为准，与传入的顺序无关
    assert (report.distinct_networks, report.min_gap_ms) == (2, gap_ms)
    assert report.reasons == ((SharingReason.FAST_NETWORK_SWITCH,) if suspected else ())


@pytest.mark.parametrize(
    ("devices", "networks", "suspected"),
    [(1, 2, True), (2, 2, True), (3, 2, False), (3, 3, True)],
)
def test_fast_switch_needs_as_many_networks_as_devices(
    devices: int, networks: int, suspected: bool
) -> None:
    """3 台设备的码在 Wi-Fi 与蜂窝之间切换很正常；刚好 3 个人各在一处时才提示。"""
    logins = [_login(f"198.51.{n}.1", n) for n in range(networks)]
    report = _judge(*logins, devices=devices)
    assert (SharingReason.FAST_NETWORK_SWITCH in report.reasons) is suspected


def test_gap_only_counts_logins_from_different_networks() -> None:
    """同一处接连登录两次不算快速换网段；要看的是最短的那一次切换。"""
    report = _judge(
        _login("198.51.100.1", 0),
        _login("198.51.100.2", 1),
        _login("203.0.113.1", 60),
        _login("198.51.100.1", 100),
    )
    assert report.min_gap_ms == 40 * MIN_MS


def test_evictions_count_logins_not_devices() -> None:
    """调低上限后的第一次登录会一次踢掉好几台：那是一次挤下线，不是好几次。"""
    once = _judge(_login("198.51.100.1", 0, evicted=5), _login("198.51.100.2", 60))
    assert (once.evictions, once.reasons) == (1, ())
    often = _judge(*(_login("198.51.100.1", n * 60, evicted=1) for n in range(3)))
    assert (often.evictions, often.distinct_ips) == (3, 1)
    assert often.reasons == (SharingReason.FREQUENT_EVICTIONS,)


def test_every_reason_that_applies_is_given() -> None:
    report = _judge(*(_login(f"198.51.{n}.1", n, evicted=1) for n in range(4)))
    assert report.reasons == tuple(SharingReason)


def test_ipv6_sources_and_networks_are_grouped() -> None:
    """来源按 /64、网段按 /48 归并：换网段内地址的同一户人家不算两处。"""
    report = _judge(
        _login("2001:db8:1:1::1", 0),
        _login("2001:db8:1:1::2", 1),
        _login("2001:db8:1:2::1", 2),
        _login("2001:db8:2:1::1", 60),
    )
    assert (report.distinct_ips, report.distinct_networks) == (3, 2)
    assert report.min_gap_ms == 58 * MIN_MS


def test_which_codes_are_listed_and_in_what_order() -> None:
    """只有一个来源又没有疑点的不列；疑似的在前，其次来源多的在前。"""
    logins = [
        _login("198.51.100.1", 0, code_id=1),
        *(_login(f"198.51.100.{n}", n * 60, code_id=2) for n in range(2)),
        *(_login(f"198.51.100.{n}", n * 60, code_id=3) for n in range(3)),
        *(_login("198.51.100.1", n * 60, code_id=4, evicted=1) for n in range(3)),
        *(_login(f"198.51.100.{n}", n * 60, code_id=99) for n in range(9)),  # 码已经不在了
    ]
    codes = {n: _code(n, devices=5) for n in (1, 2, 3, 4)}
    reports = evaluate_sharing(logins, codes, RULES)
    assert [(r.code_id, r.suspected) for r in reports] == [(4, True), (3, False), (2, False)]
    assert reports[0].label == "码4"
    assert evaluate_sharing([], codes, RULES) == ()


def test_reading_takes_only_successful_logins_in_the_window(runtime: Runtime) -> None:
    first, second = (issue_code(runtime, devices=1).record.id for _ in range(2))
    now_ms = START_MS
    with runtime.db.write() as repo:
        for code_id, ip, at, result in (
            (first, "198.51.100.1", now_ms - HOUR_MS, LoginResult.SUCCESS),
            (first, "203.0.113.1", now_ms - 24 * HOUR_MS, LoginResult.SUCCESS),  # 恰好在边上，算
            (first, "192.0.2.1", now_ms - 24 * HOUR_MS - 1, LoginResult.SUCCESS),
            (first, "192.0.2.2", now_ms, LoginResult.EXPIRED),
            (second, "198.51.100.1", now_ms, LoginResult.SUCCESS),
            (second, "198.51.100.2", now_ms, LoginResult.SUCCESS),
        ):
            repo.add_audit(code_id=code_id, ip=ip, user_agent="", result=result, now_ms=at)
    with runtime.db.read() as repo:
        reports = read_sharing(repo, now_ms=now_ms, rules=RULES)
        only = read_sharing(repo, now_ms=now_ms, rules=RULES, code_id=second)
    assert {r.code_id: r.distinct_ips for r in reports} == {first: 2, second: 2}
    assert [r.code_id for r in only] == [second]


# ---------------------------------------------------------------- 规则文件


def test_packaged_rules_match_the_spec() -> None:
    rules = load_sharing_rules()
    assert rules.rule_version == "sharing-v1"
    assert (rules.window_h, rules.max_gap_min) == (24, 30)
    assert (rules.min_networks, rules.min_evictions) == (2, 3)


@pytest.mark.parametrize(
    "change", [{"window_h": 0}, {"min_networks": 1}, {"typo": 1}, {"rule_version": ""}, None]
)
def test_bad_rules_are_a_config_error(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, object] | None
) -> None:
    """写错规则要在启动时就说清楚，不能悄悄换成别的门槛。"""
    good = load_sharing_rules().model_dump()
    text = "{" if change is None else json.dumps({**good, **change})
    monkeypatch.setattr(sharing, "_read_packaged", lambda: text)
    with pytest.raises(ConfigError, match=r"sharing_v1\.json"):
        load_sharing_rules()
