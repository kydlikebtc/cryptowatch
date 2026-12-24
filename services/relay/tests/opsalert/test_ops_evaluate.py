"""规则判断（纯函数）：什么算越线、什么说不准要维持现状、文案里有什么没有什么。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from contract import BLOCK_SPECS
from relay.opsalert.evaluate import evaluate
from relay.opsalert.model import (
    BackupState,
    BackupStatus,
    BlockState,
    DiskState,
    Finding,
    LoginState,
    Snapshot,
    Verdict,
)
from relay.opsalert.publishers import PUBLISHERS, publisher_of
from relay.opsalert.rules import load_ops_rules

from .ops_kit import GIB, HOUR, MIN, NOW, S, block, shared_code, snapshot, source

CFG = load_ops_rules()


def _judge(snap: Snapshot) -> Verdict:
    return evaluate(snap, CFG)


def _found(snap: Snapshot) -> dict[str, Finding]:
    return {finding.key: finding for finding in _judge(snap).findings}


def _members(finding: Finding) -> set[str]:
    return {member.name for member in finding.members}


# ---------------------------------------------------------------- 块停更


def test_all_quiet_when_everything_is_fine() -> None:
    verdict = _judge(snapshot(block("market", 30, source("binance.rest", ok=True))))
    assert verdict == Verdict()


@pytest.mark.parametrize(
    ("cadence_s", "age_s", "stale"),
    [(60, 180, False), (60, 181, True), (30, 170, False), (300, 900, False), (300, 901, True)],
)
def test_stale_line_is_the_larger_of_three_minutes_and_three_cycles(
    cadence_s: int, age_s: int, stale: bool
) -> None:
    found = _found(snapshot(block("market", age_s, cadence_s=cadence_s)))
    assert bool(found) is stale


def test_stale_blocks_are_grouped_by_the_service_that_publishes_them() -> None:
    found = _found(
        snapshot(
            block("market", 240),
            block("ladder", 200),
            block("options", 200, cadence_s=300),
            block("hl_positions", 600),
            block("squeeze", 60, cadence_s=600),
        )
    )
    assert set(found) == {"ops_block_stale:market", "ops_block_stale:chain"}
    market = found["ops_block_stale:market"]
    assert _members(market) == {"market", "ladder"}
    assert market.severity == "alert"
    text = " ".join(market.lines)
    assert "market" in text
    assert "ladder" in text
    assert "4 分钟" in text
    assert "1 个" in text  # options 还没过期


def test_every_contract_block_has_a_known_publisher() -> None:
    listed = [name for publisher in PUBLISHERS for name in publisher.blocks]
    assert sorted(listed) == sorted(BLOCK_SPECS)
    assert publisher_of("not_yet_known").key == "not_yet_known"


def test_never_received_blocks_are_not_reported() -> None:
    assert _judge(snapshot()) == Verdict()


def test_blocks_restored_from_disk_get_their_own_limit_after_a_restart() -> None:
    """盘上那份停在重启之前：从启动算起，给每个块一个完整的期限，期间维持现状。"""
    dead = block("options", 3600, cadence_s=300)
    just_started = snapshot(dead, started_ms=NOW - 600 * S)
    verdict = _judge(just_started)
    assert verdict.findings == ()
    assert "ops_block_stale:market" in verdict.held
    assert _found(replace(just_started, started_ms=NOW - 901 * S))


def test_unavailable_facts_hold_the_rules_instead_of_clearing_them() -> None:
    verdict = _judge(snapshot(blocks=None, logins=None, sharing=None, backup=None, disks=None))
    assert verdict.findings == ()
    assert verdict.held_rules == frozenset(CFG.rules)


# ---------------------------------------------------------------- 数据源


def test_source_is_down_after_five_minutes_without_success() -> None:
    failing = block("market", 10, source("binance.rest", last_ok_min=4.9))
    verdict = _judge(snapshot(failing))
    assert verdict.findings == ()
    assert "ops_source_down:binance.rest" in verdict.held  # 失败着，只是还没到时候
    found = _found(snapshot(block("market", 10, source("binance.rest", last_ok_min=5.1))))
    finding = found["ops_source_down:binance.rest"]
    assert finding.severity == "warn"
    assert "http_503" in " ".join(finding.lines)
    assert "行情服务" in " ".join(finding.lines)


def test_source_that_never_worked_waits_ten_minutes_from_the_first_failure() -> None:
    failing = block("macro", 10, source("bea", last_ok_min=None), cadence_s=3600)
    key = ("market", "bea")
    early = snapshot(failing, never_ok_since={key: NOW - 9 * MIN})
    assert _judge(early).findings == ()
    late = snapshot(failing, never_ok_since={key: NOW - 11 * MIN})
    assert "从未成功" in " ".join(_found(late)["ops_source_down:bea"].lines)


def test_sources_inside_a_stale_block_are_not_reported_one_by_one() -> None:
    dead = block(
        "market", 600, source("binance.rest", last_ok_min=20), source("okx.rest", last_ok_min=20)
    )
    verdict = _judge(snapshot(dead))
    assert [finding.key for finding in verdict.findings] == ["ops_block_stale:market"]
    assert {"ops_source_down:binance.rest", "ops_source_down:okx.rest"} <= verdict.held


def test_newest_report_of_a_service_wins() -> None:
    """期权块五分钟一次：里面那条「失败」已经过时，刚到的行情块说它好了。"""
    old = block("options", 280, source("binance.rest", last_ok_min=20), cadence_s=300)
    new = block("market", 10, source("binance.rest", ok=True, last_ok_min=0))
    assert _judge(snapshot(old, new)) == Verdict()


def test_one_source_failing_in_two_services_is_one_finding() -> None:
    found = _found(
        snapshot(
            block("market", 10, source("binance.rest", last_ok_min=6)),
            block("squeeze", 10, source("binance.rest", last_ok_min=30), cadence_s=600),
        )
    )
    assert set(found) == {"ops_source_down:binance.rest"}
    text = " ".join(found["ops_source_down:binance.rest"].lines)
    assert "行情服务" in text
    assert "妖币雷达" in text
    assert "30 分钟" in text


# ---------------------------------------------------------------- 登录


def test_login_rules_and_their_lines() -> None:
    logins = LoginState(
        global_limited=12,
        invalid_codes=45,
        limited_sources=6,
        networks=(("203.0.113.0/24", 31), ("2001:db8:1::/48", 14)),
        ip_lost=3,
        admin_invalid=5,
        admin_limited=2,
    )
    found = _found(snapshot(logins=logins))
    assert {key: finding.severity for key, finding in found.items()} == {
        "ops_login_global_limited": "alert",
        "ops_login_bruteforce": "warn",
        "ops_client_ip_lost": "warn",
        "ops_admin_login_failed": "alert",
    }
    brute = " ".join(found["ops_login_bruteforce"].lines)
    assert "45 次" in brute
    assert "6 个" in brute
    assert "203.0.113.0/24（31 次）" in brute


def test_full_login_quota_says_who_can_still_get_in() -> None:
    def lines(logins: LoginState) -> str:
        return " ".join(_found(snapshot(logins=logins))["ops_login_global_limited"].lines)

    strangers_only = lines(LoginState(global_limited=12))
    assert "12 次" in strangers_only
    assert "仍能登录" in strangers_only
    assert "谁都" not in strangers_only
    everyone = lines(LoginState(global_limited=12, reserved_limited=3))
    assert "15 次" in everyone
    assert "3 次" in everyone
    assert "谁都登录不进来" in everyone


@pytest.mark.parametrize(
    ("logins", "hit"),
    [
        (LoginState(invalid_codes=29, limited_sources=4), False),
        (LoginState(invalid_codes=30), True),
        (LoginState(limited_sources=5), True),
        (LoginState(admin_invalid=4), False),
        (LoginState(), False),
        (LoginState(global_limited=1), True),
        (LoginState(reserved_limited=1), True),
    ],
)
def test_login_thresholds(logins: LoginState, hit: bool) -> None:
    assert bool(_judge(snapshot(logins=logins)).findings) is hit


# ---------------------------------------------------------------- 共享


def test_sharing_names_the_code_by_id_and_label_only() -> None:
    found = _found(snapshot(sharing=(shared_code(),)))
    finding = found["ops_code_sharing:7"]
    assert finding.notice
    assert finding.severity == "info"
    assert finding.label == "#7 甲组"
    assert "5 个来源" in " ".join(finding.lines)


def test_only_suspected_codes_count() -> None:
    fine = replace(shared_code(), reasons=())
    assert _judge(snapshot(sharing=(fine,))) == Verdict()


# ---------------------------------------------------------------- 备份


def _backup(age_h: float = 0, **changes: object) -> BackupStatus:
    at = NOW - int(age_h * HOUR)
    base = BackupStatus(BackupState.PRESENT, finished_ms=at, ok=True, last_ok_ms=at)
    return replace(base, **changes)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (_backup(25.9), None),
        (_backup(26.1), "26 小时"),
        (_backup(1, ok=False, failures=2, last_ok_ms=NOW - 50 * HOUR), "2 项"),
        (_backup(1, ok=False, failures=2, last_ok_ms=NOW - 50 * HOUR), "2 天"),
        (_backup(1, ok=False, failures=1, last_ok_ms=None), "没有成功过"),
        (_backup(1, shrunk=("market",)), "market"),
        (BackupStatus(BackupState.UNREADABLE), "读不出来"),
    ],
)
def test_backup_problems(status: BackupStatus, expected: str | None) -> None:
    found = _found(snapshot(backup=status))
    if expected is None:
        assert found == {}
        return
    assert set(found) == {"ops_backup"}
    assert expected in " ".join(found["ops_backup"].lines)


def test_missing_backup_file_is_mentioned_once_after_two_days() -> None:
    missing = BackupStatus(BackupState.MISSING)
    early = _judge(snapshot(backup=missing, installed_ms=NOW - 47 * HOUR))
    assert early.findings == ()
    assert "ops_backup" in early.held  # 之前报过失败的话，文件不见了不等于恢复
    late = _found(snapshot(backup=missing, installed_ms=NOW - 49 * HOUR))
    assert set(late) == {"ops_backup:never"}
    assert late["ops_backup:never"].notice
    assert "还没有做过备份" in " ".join(late["ops_backup:never"].lines)


def test_backup_rule_is_off_without_a_status_path() -> None:
    verdict = _judge(snapshot(backup=BackupStatus(BackupState.OFF)))
    assert verdict.findings == ()
    assert verdict.off_rules == {"ops_backup"}


# ---------------------------------------------------------------- 磁盘


@pytest.mark.parametrize(
    ("free_gib", "total_gib", "severity"),
    [
        # 百分比与绝对值同时越线才算：大硬盘剩得少，也还够用很久
        (129.1, 1858.2, None),
        (60, 1000, None),
        (30, 1000, None),
        (29.9, 1000, "warn"),
        (11, 100, None),
        (10, 100, None),
        (9.9, 100, "warn"),
        # 小硬盘：百分比还过得去，绝对值已经不够
        (3, 40, "warn"),
        (5, 20, None),
        (4.9, 20, "warn"),
        (2, 4, "warn"),
        (1.9, 4, "alert"),
        # 严重档：低于 5% 且不足 15 GB，或直接不足 2 GB
        (4.9, 100, "alert"),
        (5, 100, "warn"),
        (15, 1000, "warn"),
        (14.9, 1000, "alert"),
        (0, 40, "alert"),
        (0, 0, None),
    ],
)
def test_disk_lines(free_gib: float, total_gib: float, severity: str | None) -> None:
    disk = DiskState("数据目录", int(free_gib * GIB), int(total_gib * GIB))
    found = _found(snapshot(disks=(disk,)))
    if severity is None:
        assert found == {}
        return
    finding = found["ops_disk_low:数据目录"]
    assert finding.severity == severity
    assert "GB" in " ".join(finding.lines)


# ---------------------------------------------------------------- 开关


def test_disabled_rule_is_off_not_cleared() -> None:
    rule = CFG.rule("ops_block_stale").model_copy(update={"enabled": False})
    cfg = CFG.model_copy(update={"rules": {**CFG.rules, "ops_block_stale": rule}})
    verdict = evaluate(snapshot(block("market", 600)), cfg)
    assert verdict.findings == ()
    assert verdict.off_rules == {"ops_block_stale"}


def test_future_timestamps_do_not_crash() -> None:
    ahead = BlockState("market", NOW + HOUR, 60, (source("binance.rest", last_ok_min=-5),))
    assert _judge(snapshot(ahead)).findings == ()
