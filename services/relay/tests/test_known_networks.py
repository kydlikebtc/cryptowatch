"""近期成功登录过的网段：怎么认、从哪一刻起不再认，以及查库的次数与请求量无关。"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from relay import knownnets
from relay.db import Database, DatabaseError
from relay.knownnets import KNOWN_FOR_MS, RELOAD_MS, KnownNetworks
from relay.models import LoginResult
from relay.repository import Repository
from relay.testing import START_MS

NOW = START_MS
USER_IP = "203.0.113.7"


class CountingDatabase(Database):
    """数一数开了几次读事务。"""

    reads = 0
    broken = False

    @contextmanager
    def read(self) -> Iterator[Repository]:
        self.reads += 1
        if self.broken:
            raise DatabaseError("读不出来")
        with super().read() as repo:
            yield repo


@pytest.fixture
def db() -> Iterator[CountingDatabase]:
    database = CountingDatabase("sqlite://")
    yield database
    database.close()


def _audit(db: Database, ip: str, at: int = NOW, result: LoginResult = LoginResult.SUCCESS) -> None:
    with db.write() as repo:
        repo.add_audit(code_id=None, ip=ip, user_agent="ua", result=result, now_ms=at)


def test_the_whole_network_is_known(db: CountingDatabase) -> None:
    _audit(db, USER_IP)
    _audit(db, "2001:db8:1:2::3")
    known = KnownNetworks(db)
    assert known.contains(USER_IP, NOW)
    assert known.contains("203.0.113.250", NOW), "IPv4 按 /24"
    assert not known.contains("203.0.114.7", NOW)
    assert known.contains("2001:db8:1:ffff::9", NOW), "IPv6 按 /48"
    assert not known.contains("2001:db8:2:2::3", NOW)
    assert known.contains("::ffff:203.0.113.9", NOW), "IPv4 映射地址与原地址是同一处"


@pytest.mark.parametrize(
    "result", [r for r in LoginResult if r is not LoginResult.SUCCESS], ids=lambda r: r.value
)
def test_only_successful_logins_count(db: CountingDatabase, result: LoginResult) -> None:
    _audit(db, USER_IP, result=result)
    assert not KnownNetworks(db).contains(USER_IP, NOW)


def test_nobody_is_known_in_an_empty_database(db: CountingDatabase) -> None:
    assert not KnownNetworks(db).contains(USER_IP, NOW)


@pytest.mark.parametrize("ip", ["unknown", "", "not-an-ip"])
def test_unusable_addresses_are_never_known(db: CountingDatabase, ip: str) -> None:
    """拿不到来源的请求全长一个样，认了等于谁都认。"""
    _audit(db, ip)
    known = KnownNetworks(db)
    known.remember(ip, NOW)
    assert not known.contains(ip, NOW)


def test_thirty_days_is_the_edge(db: CountingDatabase) -> None:
    _audit(db, USER_IP, at=NOW - KNOWN_FOR_MS)
    known = KnownNetworks(db)
    assert known.contains(USER_IP, NOW)
    assert not known.contains(USER_IP, NOW + 1), "缓存还没到期，也要按时不认"


def test_the_latest_login_of_a_network_decides(db: CountingDatabase) -> None:
    _audit(db, "203.0.113.1", at=NOW)
    _audit(db, "203.0.113.2", at=NOW - KNOWN_FOR_MS)
    known = KnownNetworks(db)
    assert known.contains(USER_IP, NOW)  # 两条都在期内，一起读进来
    assert known.contains(USER_IP, NOW + 1), "较早的那条刚过期，不能盖掉较近的"


# ---------------------------------------------------------------- 查库次数


def test_a_flood_of_lookups_reads_the_database_once_per_interval(db: CountingDatabase) -> None:
    known = KnownNetworks(db)
    for i in range(500):
        known.contains(f"198.51.{i % 200}.1", NOW + i)
    assert db.reads == 1
    known.contains(USER_IP, NOW + RELOAD_MS)
    assert db.reads == 2


def test_a_failing_database_is_not_retried_for_every_request(
    db: CountingDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    _audit(db, USER_IP)
    known = KnownNetworks(db)
    assert known.contains(USER_IP, NOW)
    db.broken = True
    for i in range(50):
        assert known.contains(USER_IP, NOW + RELOAD_MS + i), "读不出来时沿用上一份"
    assert db.reads == 2
    db.broken = False
    assert known.contains(USER_IP, NOW + 2 * RELOAD_MS)
    failed = [r for r in caplog.records if r.getMessage() == "known_networks_load_failed"]
    assert len(failed) == 1


def test_a_database_that_never_answered_means_nobody_is_known(db: CountingDatabase) -> None:
    _audit(db, USER_IP)
    db.broken = True
    assert not KnownNetworks(db).contains(USER_IP, NOW)


def test_a_clock_set_back_reloads_instead_of_waiting(db: CountingDatabase) -> None:
    known = KnownNetworks(db)
    known.contains(USER_IP, NOW)
    _audit(db, USER_IP, at=NOW - 3_600_000)
    assert known.contains(USER_IP, NOW - 3_600_000)


def test_new_logins_are_known_without_waiting_for_a_reload(db: CountingDatabase) -> None:
    known = KnownNetworks(db)
    assert not known.contains(USER_IP, NOW)
    known.remember(USER_IP, NOW + 1)
    assert known.contains(USER_IP, NOW + 2)
    assert db.reads == 1


def test_remembering_an_older_login_does_not_shorten_the_window(db: CountingDatabase) -> None:
    known = KnownNetworks(db)
    just_before = NOW + KNOWN_FOR_MS - 10
    known.contains(USER_IP, just_before)  # 名单在这时读进来，之后 10 毫秒内不会重读
    known.remember(USER_IP, NOW)
    known.remember(USER_IP, NOW - 1000)
    assert known.contains(USER_IP, just_before + 10)


def test_only_the_most_recent_logins_are_read(
    db: CountingDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(knownnets, "MAX_ROWS", 3)
    for i in range(5):
        _audit(db, f"198.51.{i}.1", at=NOW + i)
    known = KnownNetworks(db)
    assert [known.contains(f"198.51.{i}.9", NOW + 9) for i in range(5)] == [
        False, False, True, True, True,
    ]  # fmt: skip
    (warned,) = [r for r in caplog.records if r.getMessage() == "known_networks_truncated"]
    assert warned.levelno == logging.WARNING


def test_logs_carry_counts_but_no_addresses(
    db: CountingDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _audit(db, USER_IP)
    known = KnownNetworks(db)
    known.contains(USER_IP, NOW)
    known.remember("198.51.100.4", NOW)
    (loaded,) = [r for r in caplog.records if r.getMessage() == "known_networks_loaded"]
    assert vars(loaded)["ctx"]["networks"] == 1
    everything = " ".join(f"{r.getMessage()} {vars(r).get('ctx')}" for r in caplog.records)
    assert "203.0.113" not in everything
    assert "198.51.100" not in everything
