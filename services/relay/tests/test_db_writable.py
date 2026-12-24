"""登录库启动时的写探测（探测本身的测试在 `packages/common/tests/test_dbaccess.py`）。

恢复备份之后库文件属主成了 root，是真实发生过的故障：建表时表都在、只读不写，初始化照样成功，
`/healthz` 一直正常，所有登录却都失败。测试里用去掉写权限来模拟（改属主要 root）。
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from relay import db as db_module
from relay.config import Settings
from relay.db import Database, DatabaseError
from relay.runtime import build_runtime
from relay.testing import MutableClock

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")


def _url(path: Path) -> str:
    return f"sqlite:///{path}"


def _add_code(db: Database, code_hash: str) -> None:
    with db.write() as repo:
        repo.create_code(
            code_hash=code_hash, label="x", expires_at=1, max_devices=1, note=None, now_ms=0
        )


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


@pytest.fixture
def path(tmp_path: Path) -> Path:
    """一个建好表、有一行数据、已经正常关掉的库。"""
    path = tmp_path / "relay.db"
    db = Database(_url(path))
    _add_code(db, "a" * 64)
    db.close()
    return path


@pytest.fixture
def live(path: Path, tmp_path: Path) -> Path:
    """连同 `-wal`、`-shm` 一起拷走的现场（没有正常关闭就备份的样子）。"""
    folder = tmp_path / "restored"
    folder.mkdir()
    db = Database(_url(path))
    _add_code(db, "b" * 64)
    for item in path.parent.glob("relay.db*"):
        shutil.copy(item, folder / item.name)
    db.close()
    return folder / path.name


@pytest.fixture
def lock(path: Path) -> Iterator[Callable[[], None]]:
    """占住写锁，像另一个进程里的管理 CLI 那样。"""
    conn = sqlite3.connect(path, isolation_level=None)

    def take() -> None:
        conn.execute("BEGIN IMMEDIATE")

    yield take
    conn.close()


@needs_permissions
@pytest.mark.parametrize("suffix", ["", "-wal", "-shm"])
def test_unwritable_file_fails_at_startup_and_says_what_to_check(
    live: Path, caplog: pytest.LogCaptureFixture, suffix: str
) -> None:
    Path(f"{live}{suffix}").chmod(0o444)
    with pytest.raises(DatabaseError, match=r"检查文件属主/权限（容器以 uid 10001 运行）") as info:
        Database(_url(live))
    assert str(live) in str(info.value)
    (event,) = _events(caplog, "db_init_failed")
    assert event["process_uid"] == os.geteuid()
    assert event["files"][f"relay.db{suffix}"] == f"uid={os.geteuid()} mode=0o444"


@needs_permissions
def test_unwritable_rollback_journal_database_gets_the_same_message(path: Path) -> None:
    """不是 WAL 的库在切日志模式那一步就失败，同样要说清楚是权限。"""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.close()
    path.chmod(0o444)
    with pytest.raises(DatabaseError, match="属主/权限"):
        Database(_url(path))


@needs_permissions
def test_service_refuses_to_start_on_an_unwritable_database(
    settings: Settings, clock: MutableClock
) -> None:
    build_runtime(settings, clock).close()
    Path(settings.db_url.removeprefix("sqlite:///")).chmod(0o444)
    with pytest.raises(DatabaseError, match="属主/权限"):
        build_runtime(settings, clock)


def test_other_failures_do_not_blame_permissions(tmp_path: Path) -> None:
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a sqlite database file at all" * 100)
    with pytest.raises(DatabaseError) as info:
        Database(_url(broken))
    assert "权限" not in str(info.value)


def test_busy_is_not_unwritable(
    path: Path,
    lock: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(db_module, "_SQLITE_BUSY_TIMEOUT_MS", 50)
    caplog.set_level(logging.INFO)
    lock()
    db = Database(_url(path))
    try:
        with db.read() as repo:
            assert len(repo.list_codes()) == 1
    finally:
        db.close()
    assert len(_events(caplog, "db_write_probe_busy")) == 1


@needs_permissions
def test_a_lock_does_not_hide_an_unwritable_file(
    path: Path, lock: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db_module, "_SQLITE_BUSY_TIMEOUT_MS", 50)
    lock()
    path.chmod(0o444)
    with pytest.raises(DatabaseError, match="属主/权限"):
        Database(_url(path))


def test_probe_leaves_no_trace(path: Path) -> None:
    before = path.read_bytes()
    Database(_url(path)).close()
    assert path.read_bytes() == before
    assert [item.name for item in path.parent.iterdir()] == [path.name]


@needs_permissions
def test_reading_does_not_require_a_writable_file(path: Path) -> None:
    path.chmod(0o444)
    db = Database(_url(path), require_write=False)
    try:
        with db.read() as repo:
            assert len(repo.list_codes()) == 1
        with pytest.raises(DatabaseError, match="写入失败"):
            _add_code(db, "c" * 64)
    finally:
        db.close()


def test_reading_does_not_switch_the_journal_mode(path: Path) -> None:
    """切日志模式要改文件头：只读的命令不该动库，也不该因为切不成而失败。"""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
    before = path.read_bytes()
    db = Database(_url(path), require_write=False)
    try:
        with db.read() as repo:
            assert len(repo.list_codes()) == 1
    finally:
        db.close()
    assert path.read_bytes() == before


@needs_permissions
def test_reading_works_on_an_unwritable_rollback_journal_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
    path.chmod(0o444)
    db = Database(_url(path), require_write=False)
    try:
        with db.read() as repo:
            assert len(repo.list_codes()) == 1
    finally:
        db.close()
