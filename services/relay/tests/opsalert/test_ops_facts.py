"""取数：块与数据源、登录次数、共享、备份状态文件、磁盘；一项取不到不影响其余。"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from contract import DataHealth, build_envelope, parse_envelope
from relay.blocks import StoredBlock
from relay.config import Settings
from relay.counters import LoginEvent
from relay.models import LoginResult
from relay.opsalert.backup import read_backup_status
from relay.opsalert.disks import read_disks
from relay.opsalert.facts import FactsReader
from relay.opsalert.model import BackupState, SourceReport
from relay.opsalert.rules import load_ops_rules
from relay.runtime import Runtime
from relay.sharing import load_sharing_rules
from relay.testing import MutableClock, fixture_bytes, issue_code

from .ops_kit import GIB, MIN, S, logged

CFG = load_ops_rules()


@cache
def _sample(name: str) -> Any:
    return parse_envelope(name, fixture_bytes(name))


def put_block(runtime: Runtime, name: str, generated_ms: int, *health: DataHealth) -> None:
    """放一份契约样例块；给了 `health` 就换掉它的数据源健康（只有几个块带着它）。"""
    envelope = _sample(name)
    changes = {"data_health": health} if health else {}
    rebuilt = build_envelope(
        name,
        envelope.payload.model_copy(update=changes),
        generated_ms=generated_ms,
        cadence_s=envelope.cadence_s,
    )
    runtime.blocks.put(StoredBlock.from_envelope(rebuilt, runtime.clock.now_ms()))


@pytest.fixture
def reader(runtime: Runtime, clock: MutableClock) -> FactsReader:
    return FactsReader(runtime, CFG, started_ms=clock.now_ms())


def test_blocks_carry_cadence_and_sources(
    runtime: Runtime, reader: FactsReader, clock: MutableClock
) -> None:
    now_ms = clock.now_ms()
    down = DataHealth(
        source="binance.rest", ok=False, last_ok_ms=now_ms - MIN, latency_ms=None, error="x"
    )
    put_block(runtime, "market", now_ms - 5 * S, down)
    snap = reader.read(installed_ms=now_ms)
    assert snap.blocks is not None
    (market,) = snap.blocks
    assert (market.name, market.generated_ms) == ("market", now_ms - 5 * S)
    assert market.cadence_s == parse_envelope("market", fixture_bytes("market")).cadence_s
    assert market.sources == (SourceReport("binance.rest", False, now_ms - MIN, "x"),)


def test_first_failure_of_a_source_that_never_worked_is_remembered(
    runtime: Runtime, reader: FactsReader, clock: MutableClock
) -> None:
    first_ms = clock.now_ms()
    never = DataHealth(
        source="bea.rest", ok=False, last_ok_ms=None, latency_ms=None, error="http_403"
    )
    put_block(runtime, "market", first_ms, never)
    reader.read(installed_ms=first_ms)
    clock.advance(s=60)
    assert reader.read(installed_ms=first_ms).never_ok_since == {("market", "bea.rest"): first_ms}
    fine = never.model_copy(update={"ok": True, "last_ok_ms": clock.now_ms(), "error": None})
    put_block(runtime, "market", clock.now_ms(), fine)
    assert reader.read(installed_ms=first_ms).never_ok_since == {}


def _audit(
    runtime: Runtime, result: LoginResult, ip: str, times: int = 1, *, ago_s: int = 0
) -> None:
    with runtime.db.write() as repo:
        for _ in range(times):
            repo.add_audit(
                code_id=None,
                ip=ip,
                user_agent="ua",
                result=result,
                now_ms=runtime.clock.now_ms() - ago_s * S,
            )


def test_login_counts_merge_sources_into_networks(
    runtime: Runtime, reader: FactsReader, clock: MutableClock
) -> None:
    _audit(runtime, LoginResult.INVALID_CODE, "203.0.113.7", 3)
    _audit(runtime, LoginResult.INVALID_CODE, "203.0.113.9", 2)
    _audit(runtime, LoginResult.RATE_LIMITED, "203.0.113.9")
    _audit(runtime, LoginResult.RATE_LIMITED, "2001:db8:1:1::1")
    _audit(runtime, LoginResult.RATE_LIMITED, "2001:db8:1:1::2")  # 同一个 /64 是同一个来源
    _audit(runtime, LoginResult.SUCCESS, "198.51.100.1", 5)
    _audit(runtime, LoginResult.INVALID_CODE, "198.51.100.2", 9, ago_s=601)
    stats, now_ms = runtime.login_stats, clock.now_ms()
    for event, times in {
        LoginEvent.RATE_LIMITED_GLOBAL: 4,
        LoginEvent.RATE_LIMITED_RESERVED: 2,
        LoginEvent.CLIENT_IP_LOST: 3,
        LoginEvent.ADMIN_INVALID_TOKEN: 2,
        LoginEvent.ADMIN_RATE_LIMITED: 1,
    }.items():
        for _ in range(times):
            stats.record(event, now_ms)
    logins = reader.read(installed_ms=now_ms).logins
    assert logins is not None
    assert (logins.invalid_codes, logins.limited_sources) == (5, 2)
    assert logins.networks == (("203.0.113.0/24", 6), ("2001:db8:1::/48", 2))
    assert (logins.global_limited, logins.reserved_limited, logins.ip_lost) == (4, 2, 3)
    assert (logins.admin_invalid, logins.admin_limited) == (2, 1)


def test_sharing_is_read_only_every_few_minutes(
    runtime: Runtime, reader: FactsReader, clock: MutableClock
) -> None:
    code = issue_code(runtime, label="甲组", devices=1).record
    with runtime.db.write() as repo:
        for i in range(3):
            repo.add_audit(
                code_id=code.id,
                ip=f"203.0.{i}.1",
                user_agent="ua",
                result=LoginResult.SUCCESS,
                now_ms=clock.now_ms(),
            )
    first = reader.read(installed_ms=0).sharing
    assert first is not None
    assert [(report.code_id, report.suspected) for report in first] == [(code.id, True)]
    clock.advance(s=30)
    assert reader.read(installed_ms=0).sharing is None  # 还没到下一次：维持现状
    clock.advance(s=CFG.rule("ops_code_sharing").param("every_s"))
    assert reader.read(installed_ms=0).sharing is not None
    assert load_sharing_rules().window_h == 24


def test_one_broken_part_leaves_the_others(
    runtime: Runtime,
    reader: FactsReader,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("坏了")

    caplog.set_level("INFO")
    monkeypatch.setattr(runtime.login_stats, "count", boom)
    for _ in range(3):
        snap = reader.read(installed_ms=0)
        assert snap.logins is None
        assert snap.blocks == ()
        assert snap.disks
    assert caplog.text.count("ops_fact_unavailable") == 1  # 一直坏着只记一次
    monkeypatch.undo()
    assert reader.read(installed_ms=0).logins is not None
    assert "ops_fact_back" in logged(caplog)


# ---------------------------------------------------------------- 备份状态文件

STATUS = {"finished_ms": 5, "ok": True, "failures": 0, "shrunk": ["market"], "last_ok_ms": 5}


def test_backup_status_file(tmp_path: Path) -> None:
    path = tmp_path / "backup.status.json"
    assert read_backup_status(None).state is BackupState.OFF
    assert read_backup_status(path).state is BackupState.MISSING
    path.write_text(json.dumps({**STATUS, "added_later": 1}))
    status = read_backup_status(path)
    assert status.state is BackupState.PRESENT
    assert (status.finished_ms, status.ok, status.failures) == (5, True, 0)
    assert (status.shrunk, status.last_ok_ms) == (("market",), 5)


@pytest.mark.parametrize(
    "text", ["", "{", "[]", '{"ok": true}', json.dumps({**STATUS, "finished_ms": "昨天"})]
)
def test_broken_backup_status_is_unreadable_not_fine(tmp_path: Path, text: str) -> None:
    path = tmp_path / "backup.status.json"
    path.write_text(text)
    assert read_backup_status(path).state is BackupState.UNREADABLE
    path.write_bytes(b"\xff\xfe\x00")
    assert read_backup_status(path).state is BackupState.UNREADABLE
    path.unlink()
    path.mkdir()
    assert read_backup_status(path).state is BackupState.UNREADABLE


# ---------------------------------------------------------------- 磁盘


def _usage(free: int) -> Callable[[Path], Any]:
    return lambda _path: shutil._ntuple_diskusage(100 * GIB, 100 * GIB - free, free)


def test_directories_on_the_same_disk_are_listed_once(settings: Settings, tmp_path: Path) -> None:
    same = settings.model_copy(update={"archive_db_url": f"sqlite:///{tmp_path / 'a' / 'a.db'}"})
    (disk,) = read_disks(same, usage=_usage(3 * GIB))
    assert (disk.name, disk.free_bytes, disk.total_bytes) == ("数据目录", 3 * GIB, 100 * GIB)


def test_archive_on_another_disk_is_listed_too(settings: Settings, tmp_path: Path) -> None:
    other = settings.model_copy(update={"archive_db_url": f"sqlite:///{tmp_path / 'x' / 'a.db'}"})
    devices = iter((1, 2))
    disks = read_disks(other, usage=_usage(3 * GIB), device=lambda _path: next(devices))
    assert [disk.name for disk in disks] == ["数据目录", "归档目录"]
    off = other.model_copy(update={"archive_enabled": False})
    assert [disk.name for disk in read_disks(off, usage=_usage(3 * GIB))] == ["数据目录"]


def test_secret_settings_never_reach_the_facts(reader: FactsReader, runtime: Runtime) -> None:
    hidden = runtime.settings.model_copy(
        update={"ops_heartbeat_url": SecretStr("https://beat.invalid/test-only-beat")}
    )
    snap = FactsReader(replace(runtime, settings=hidden), CFG, started_ms=0).read(installed_ms=0)
    assert "test-only-beat" not in repr(snap)
