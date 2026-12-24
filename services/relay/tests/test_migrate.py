"""登录库的结构迁移：旧库升级后一行不少、与新库完全同构；中途失败整体回滚；只许加东西。"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import create_engine

from relay import db as db_module
from relay.admin.store import AdminStore
from relay.config import Settings
from relay.db import Database, DatabaseError
from relay.migrate import MIGRATIONS, SCHEMA_VERSION, migrate
from relay.models import LoginResult
from relay.public import create_public_app
from relay.runtime import build_runtime
from relay.testing import BASE_URL, START_MS, MutableClock, login

from .old_relay_db import (
    OLD_ADMIN_SCHEMA,
    OLD_ROWS,
    OLD_TOKEN,
    PLAIN_CODE,
    assert_not_in_use,
    fill_old_database,
    rows_of,
    run_script,
    schema_of,
    url_of,
    version_of,
)

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


@pytest.fixture
def old(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "relay.db"
    fill_old_database(path)
    yield path
    path.chmod(0o644)
    assert_not_in_use(path)


# ---------------------------------------------------------------- 新库与旧库


def test_new_database_gets_the_current_version(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "relay.db"
    Database(url_of(path)).close()
    assert version_of(path) == SCHEMA_VERSION == 3
    assert [step.version for step in MIGRATIONS] == list(range(1, SCHEMA_VERSION + 1))


def test_in_memory_database_works() -> None:
    db = Database("sqlite://")
    with db.write() as repo:
        repo.add_audit(code_id=None, ip="ip", user_agent="ua", result=LoginResult.EXPIRED, now_ms=1)
    with db.read() as repo:
        (entry,) = repo.list_audit()
    assert (entry.session_id, entry.evicted) == (None, 0)
    db.close()


def test_old_database_is_upgraded_and_keeps_every_row(
    old: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    Database(url_of(old)).close()
    assert version_of(old) == SCHEMA_VERSION
    assert rows_of(old) == OLD_ROWS
    with closing(sqlite3.connect(old)) as raw:
        added = raw.execute("SELECT session_id, evicted FROM login_audit").fetchall()
        assert raw.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []
    assert added == [(None, 0)] * len(OLD_ROWS["login_audit"])
    (done,) = _events(caplog, "relay_db_migrated")
    assert (done["from_version"], done["to_version"]) == (0, SCHEMA_VERSION)
    assert done["applied"] == [step.name for step in MIGRATIONS]


def test_upgraded_and_new_databases_are_identical(old: Path, tmp_path: Path) -> None:
    fresh = tmp_path / "fresh.db"
    Database(url_of(old)).close()
    Database(url_of(fresh)).close()
    assert schema_of(old) == schema_of(fresh)


def _upgrade_only_to(path: Path, version: int) -> None:
    """停在较早的某个版本，相当于上一个发行版留下的库。"""
    engine = create_engine(url_of(path))
    steps = tuple(step for step in MIGRATIONS if step.version <= version)
    migrate(engine, steps)
    engine.dispose()
    # 补建缺的表时用的是当前的定义；上一版没有这个索引，去掉才是它当时的样子。
    run_script(path, "DROP INDEX IF EXISTS ix_login_audit_result_at_ip")


def test_version_two_gets_the_index_and_nothing_else(old: Path, tmp_path: Path) -> None:
    _upgrade_only_to(old, 2)
    run_script(old, "UPDATE login_audit SET session_id = 3, evicted = 2 WHERE id = 1")
    assert version_of(old) == 2
    fresh = tmp_path / "fresh.db"
    Database(url_of(fresh)).close()
    assert schema_of(old) != schema_of(fresh)
    Database(url_of(old)).close()
    assert version_of(old) == SCHEMA_VERSION
    assert schema_of(old) == schema_of(fresh)
    assert rows_of(old) == OLD_ROWS
    with closing(sqlite3.connect(old)) as raw:
        kept = raw.execute("SELECT session_id, evicted FROM login_audit WHERE id = 1").fetchone()
    assert kept == (3, 2)


def test_looking_up_recent_logins_never_touches_the_failed_ones(old: Path) -> None:
    """被刷登录时失败的行可能上百万：按来源找成功登录必须只走索引，不碰表。"""
    Database(url_of(old)).close()
    with closing(sqlite3.connect(old)) as raw:
        plan = raw.execute(
            "EXPLAIN QUERY PLAN SELECT ip, at FROM login_audit"
            " WHERE result = 'success' AND at >= 0 ORDER BY at DESC LIMIT 10"
        ).fetchall()
    assert [row[-1] for row in plan] == [
        "SEARCH login_audit USING COVERING INDEX ix_login_audit_result_at_ip (result=? AND at>?)"
    ]


def test_admin_tables_are_left_alone(old: Path) -> None:
    run_script(old, OLD_ADMIN_SCHEMA)
    before = schema_of(old)
    Database(url_of(old)).close()
    after = schema_of(old)
    for table in ("admin_audit", "rule_versions_seen"):
        assert after[table] == before[table]
    with closing(sqlite3.connect(old)) as raw:
        assert raw.execute("SELECT target FROM admin_audit").fetchall() == [("-",)]


def test_both_readers_return_the_new_columns(old: Path) -> None:
    """仓储与管理后台各自把行转成对象，漏掉新列会悄悄变成默认值。"""
    db = Database(url_of(old))
    store = AdminStore(db, url_of(old))
    run_script(old, "UPDATE login_audit SET session_id = 3, evicted = 2 WHERE id = 1")
    with db.read() as repo:
        from_repo = [(e.id, e.session_id, e.evicted) for e in repo.list_audit()]
    with db.read() as repo:
        _total, newest_first = repo.recent_audit(0, 10)
    store.close()
    db.close()
    assert from_repo == [(1, 3, 2), (2, None, 0), (5, None, 0)]
    assert [(e.id, e.session_id, e.evicted) for e in newest_first] == from_repo[::-1]


async def test_logins_and_old_cookies_work_after_the_upgrade(
    old: Path, settings: Settings, clock: MutableClock
) -> None:
    assert settings.db_url == url_of(old), "夹具里的库与配置必须是同一个文件"
    runtime = build_runtime(settings, clock)
    transport = httpx.ASGITransport(app=create_public_app(runtime), client=("203.0.113.7", 5000))
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
        me = await client.get("/api/me", headers={"Cookie": f"sid={OLD_TOKEN}"})
        assert (me.status_code, me.json()["label"]) == (200, "张三")
        assert (await login(client, PLAIN_CODE)).status_code == 204
    with runtime.db.read() as repo:
        newest = repo.list_audit()[-1]
        assert len(repo.list_sessions(1)) == 2, "设备上限是 2：挤掉一台，新登录一台"
    assert (newest.result, newest.code_id) == (LoginResult.SUCCESS, 1)
    runtime.close()


def test_the_previous_release_can_still_write(old: Path) -> None:
    """旧版本的中继不认识新列：它原样的写入语句在升级后的库上必须照样成功。"""
    Database(url_of(old)).close()
    run_script(
        old,
        "INSERT INTO login_audit (code_id, ip, user_agent, result, at)"
        " VALUES (1, 'ip', 'ua', 'success', 9)",
    )
    with closing(sqlite3.connect(old)) as raw:
        last = raw.execute("SELECT session_id, evicted FROM login_audit ORDER BY id").fetchall()[-1]
    assert last == (None, 0)


# ---------------------------------------------------------------- 已是最新


@pytest.mark.parametrize("require_write", [True, False])
def test_reopening_writes_nothing(old: Path, require_write: bool) -> None:
    Database(url_of(old)).close()
    before = old.read_bytes()
    Database(url_of(old), require_write=require_write).close()
    assert old.read_bytes() == before


def test_queries_open_an_up_to_date_database_while_someone_else_is_writing(old: Path) -> None:
    Database(url_of(old)).close()
    with closing(sqlite3.connect(old, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        db = Database(url_of(old), require_write=False)
        with db.read() as repo:
            assert len(repo.list_codes()) == 2
        db.close()
        assert time.monotonic() - started < 2, "只读打开不该去等写锁"


def test_missing_tables_are_rebuilt(old: Path) -> None:
    Database(url_of(old)).close()
    run_script(old, "DROP TABLE login_audit")
    Database(url_of(old)).close()
    with closing(sqlite3.connect(old)) as raw:
        assert raw.execute("SELECT count(*) FROM login_audit").fetchone() == (0,)


# ---------------------------------------------------------------- 只读用法遇到旧库


def test_a_query_upgrades_an_old_database(old: Path) -> None:
    db = Database(url_of(old), require_write=False)
    with db.read() as repo:
        assert len(repo.list_audit()) == 3
    db.close()
    assert version_of(old) == SCHEMA_VERSION


@needs_permissions
def test_a_query_still_works_on_an_old_database_it_cannot_write(
    old: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """恢复备份后忘了改属主：命令行仍要能列出订阅码，好让人查明原因。"""
    old.chmod(0o444)
    db = Database(url_of(old), require_write=False)
    with db.read() as repo:
        assert len(repo.list_codes()) == 2
    db.close()
    (skipped,) = _events(caplog, "relay_db_upgrade_skipped")
    assert (skipped["found"], skipped["supported"]) == (0, SCHEMA_VERSION)
    with pytest.raises(DatabaseError, match="属主/权限"):
        Database(url_of(old))


def test_a_query_still_works_on_an_old_database_that_stays_locked(
    old: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """写不进不只有权限一种：写锁一直被占、磁盘满时，查询命令同样要能用。"""
    monkeypatch.setattr(db_module, "_SQLITE_BUSY_TIMEOUT_MS", 50)
    with closing(sqlite3.connect(old, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        db = Database(url_of(old), require_write=False)
        with db.read() as repo:
            assert len(repo.list_codes()) == 2
        db.close()
    (skipped,) = _events(caplog, "relay_db_upgrade_skipped")
    assert "locked" in skipped["error"]
    assert version_of(old) == 0


@needs_permissions
def test_a_query_fails_clearly_when_tables_are_missing_and_cannot_be_created(old: Path) -> None:
    run_script(old, "DROP TABLE sessions")
    old.chmod(0o444)
    with pytest.raises(DatabaseError, match="属主/权限"):
        Database(url_of(old), require_write=False)


# ---------------------------------------------------------------- 库比代码新


def test_newer_database_is_used_with_a_warning(old: Path, caplog: pytest.LogCaptureFixture) -> None:
    Database(url_of(old)).close()
    newer = SCHEMA_VERSION + 3
    run_script(old, f"ALTER TABLE login_audit ADD COLUMN later TEXT; PRAGMA user_version = {newer}")
    before = schema_of(old)
    db = Database(url_of(old))
    with db.write() as repo:
        repo.add_audit(
            code_id=1, ip="ip", user_agent="ua", result=LoginResult.SUCCESS, now_ms=START_MS
        )
    with db.read() as repo:
        assert len(repo.list_audit()) == 4
    db.close()
    (warned,) = [r for r in caplog.records if r.getMessage() == "relay_db_schema_too_new"]
    assert warned.levelno == logging.WARNING
    context = vars(warned)["ctx"]
    assert (context["found"], context["supported"]) == (newer, SCHEMA_VERSION)
    assert version_of(old) == newer, "版本号不许往回写"
    assert schema_of(old) == before
