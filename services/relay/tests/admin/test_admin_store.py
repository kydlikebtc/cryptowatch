"""管理后台自己的两张表：与登录库共用文件、写入与登录事务互不冲突、不改既有表。"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from relay.admin import AdminHandle
from relay.admin.store import AdminStore
from relay.db import Database, DatabaseError
from relay.runtime import Runtime
from relay.testing import START_MS, issue_code


def _tables(runtime: Runtime) -> dict[str, str]:
    path = runtime.settings.db_url.removeprefix("sqlite:///")
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
        return {name: sql for name, sql in rows if not name.startswith("sqlite_")}
    finally:
        connection.close()


def test_only_two_tables_are_added(runtime: Runtime) -> None:
    before = _tables(runtime)
    store = AdminStore(runtime.db, runtime.settings.db_url)
    store.close()
    after = _tables(runtime)
    assert set(after) - set(before) == {"admin_audit", "rule_versions_seen"}
    assert {name: after[name] for name in before} == before


def test_version_writes_never_lock_out_logins(runtime: Runtime, handle: AdminHandle) -> None:
    """登录事务先读后写：别的连接在中间提交过，SQLite 会直接报 locked。两边必须共用一把写锁。"""
    store = AdminStore(runtime.db, runtime.settings.db_url)
    issued = issue_code(runtime, devices=1)
    rounds = 60

    def logins() -> list[bool]:
        # 换着 IP 登录，免得撞上限速
        return [
            runtime.auth.login(issued.plaintext, ip=f"198.51.100.{i}", user_agent="ua").token
            is not None
            for i in range(rounds)
        ]

    def touches() -> None:
        for i in range(rounds * 3):
            store.touch_versions("core", (("schema_version", f"v{i % 7}"),), START_MS + i)

    with ThreadPoolExecutor(3) as pool:
        login_result = pool.submit(logins)
        for future in [pool.submit(touches), pool.submit(touches)]:
            future.result()
        assert all(login_result.result())
    versions = store.list_versions()
    assert len(versions) == 7
    assert max(v.last_seen_ms for v in versions) == START_MS + rounds * 3 - 1
    store.close()


def test_last_seen_never_goes_backwards(runtime: Runtime) -> None:
    store = AdminStore(runtime.db, runtime.settings.db_url)
    for seen in (100, 300, 200):
        store.touch_versions("core", (("schema_version", "core-1.0"),), seen)
    (row,) = store.list_versions()
    assert (row.first_seen_ms, row.last_seen_ms) == (100, 300)
    store.close()


def test_errors_become_database_error(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    store = AdminStore(runtime.db, runtime.settings.db_url)
    path = runtime.settings.db_url.removeprefix("sqlite:///")
    connection = sqlite3.connect(path)
    with connection:
        connection.execute("DROP TABLE admin_audit")
    connection.close()
    with pytest.raises(DatabaseError):
        store.list_actions(10)
    with pytest.raises(DatabaseError):
        store.begin_action("x", "y", {}, "127.0.0.1", 1)
    store.close()


def test_unwritable_database_fails_at_startup(runtime: Runtime, tmp_path: object) -> None:
    blocked = Database(runtime.settings.db_url)
    try:
        with pytest.raises(DatabaseError):
            AdminStore(blocked, "sqlite:////dev/null/nope/relay.db")
    finally:
        blocked.close()
