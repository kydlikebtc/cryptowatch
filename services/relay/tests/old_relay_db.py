"""第一版的登录库（表结构与样例行），以及查看库文件的小工具。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from relay.credentials import hash_code, hash_token
from relay.testing import PEPPER, START_MS

# 第一版的表结构（从 sqlite_master 原样导出，user_version = 0）。这是历史事实，不随代码改。
OLD_SCHEMA = """
CREATE TABLE subscription_codes (
  id INTEGER NOT NULL, code_hash VARCHAR(64) NOT NULL, label VARCHAR(200) NOT NULL,
  expires_at BIGINT NOT NULL, max_devices INTEGER NOT NULL, status VARCHAR(16) NOT NULL,
  note VARCHAR(500), created_at BIGINT NOT NULL,
  PRIMARY KEY (id), UNIQUE (code_hash)
);
CREATE TABLE sessions (
  id INTEGER NOT NULL, code_id INTEGER NOT NULL, token_hash VARCHAR(64) NOT NULL,
  created_at BIGINT NOT NULL, last_seen_at BIGINT NOT NULL, user_agent VARCHAR(300) NOT NULL,
  ip VARCHAR(64) NOT NULL,
  PRIMARY KEY (id),
  FOREIGN KEY(code_id) REFERENCES subscription_codes (id) ON DELETE CASCADE, UNIQUE (token_hash)
);
CREATE TABLE login_audit (
  id INTEGER NOT NULL, code_id INTEGER, ip VARCHAR(64) NOT NULL, user_agent VARCHAR(300) NOT NULL,
  result VARCHAR(16) NOT NULL, at BIGINT NOT NULL,
  PRIMARY KEY (id),
  FOREIGN KEY(code_id) REFERENCES subscription_codes (id) ON DELETE SET NULL
);
CREATE INDEX ix_sessions_code_id ON sessions (code_id);
CREATE INDEX ix_login_audit_at ON login_audit (at);
"""
# 管理后台自己建的两张表，同在这个库文件里；没启用过后台的库没有它们。
OLD_ADMIN_SCHEMA = """
CREATE TABLE admin_audit (
  id INTEGER NOT NULL, at BIGINT NOT NULL, action VARCHAR(32) NOT NULL, target VARCHAR(64) NOT NULL,
  detail_json TEXT NOT NULL, ip VARCHAR(64) NOT NULL, PRIMARY KEY (id)
);
CREATE INDEX ix_admin_audit_at ON admin_audit (at);
CREATE TABLE rule_versions_seen (
  block VARCHAR(64) NOT NULL, "key" VARCHAR(100) NOT NULL, version VARCHAR(200) NOT NULL,
  first_seen_ms BIGINT NOT NULL, last_seen_ms BIGINT NOT NULL, PRIMARY KEY (block, "key", version)
);
INSERT INTO admin_audit VALUES (1, 1799990000000, 'login', '-', '{}', '203.0.113.1');
INSERT INTO rule_versions_seen VALUES ('squeeze', 'rules', 'v0.1', 1, 2);
"""
PLAIN_CODE = "TEST-OLD-CODE-0001"
OLD_TOKEN = "old-cookie-token"
DAY_MS = 86_400_000
OLD_ROWS: dict[str, list[tuple[Any, ...]]] = {
    "subscription_codes": [
        (1, hash_code(PEPPER, PLAIN_CODE), "张三", START_MS + 30 * DAY_MS, 2, "active", None, 7),
        (4, "b" * 64, "已吊销", START_MS + DAY_MS, 1, "revoked", "备注", START_MS - DAY_MS),
    ],
    "sessions": [
        (2, 1, hash_token(OLD_TOKEN), START_MS - 9000, START_MS - 8000, "ua-a", "203.0.113.1"),
        (3, 1, "d" * 64, START_MS - 7000, START_MS - 6000, "ua-b", "2001:db8::1"),
    ],
    "login_audit": [
        (1, 1, "203.0.113.1", "ua-a", "success", START_MS - 9000),
        (2, None, "203.0.113.9", "", "invalid_code", START_MS - 8500),
        (5, 4, "203.0.113.2", "ua-c", "revoked", START_MS - 7500),
    ],
}


def url_of(path: Path) -> str:
    return f"sqlite:///{path}"


def run_script(path: Path, script: str) -> None:
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.executescript(script)


def version_of(path: Path) -> int:
    with closing(sqlite3.connect(path)) as raw:
        return int(raw.execute("PRAGMA user_version").fetchone()[0])


def rows_of(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    """三张旧表里旧有的那些列。"""
    with closing(sqlite3.connect(path)) as raw:
        return {
            table: [row[: len(rows[0])] for row in raw.execute(f"SELECT * FROM {table} ORDER BY 1")]  # noqa: S608
            for table, rows in OLD_ROWS.items()
        }


def schema_of(path: Path) -> dict[str, object]:
    """库的完整结构：对象清单，每张表的列（顺序、类型、可空、默认值）、外键与索引。"""
    with closing(sqlite3.connect(path)) as raw:
        objects = raw.execute("SELECT type, name, tbl_name FROM sqlite_master").fetchall()
        found: dict[str, object] = {"objects": sorted(objects)}
        for kind, name, _table in objects:
            if kind != "table":
                continue
            indexes = [row[1:] for row in raw.execute(f"PRAGMA index_list({name})")]
            found[name] = (
                raw.execute(f"PRAGMA table_xinfo({name})").fetchall(),
                raw.execute(f"PRAGMA foreign_key_list({name})").fetchall(),
                {row: raw.execute(f"PRAGMA index_xinfo({row[0]})").fetchall() for row in indexes},
            )
        return found


def fill_old_database(path: Path) -> None:
    """建一份第一版的库，每张表都有行；日志模式是默认的回滚日志。"""
    run_script(path, OLD_SCHEMA)
    with closing(sqlite3.connect(path)) as raw, raw:
        for table, rows in OLD_ROWS.items():
            marks = ", ".join("?" * len(rows[0]))
            raw.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)  # noqa: S608


def assert_not_in_use(path: Path) -> None:
    """这个库此刻能被独占：没有留下没关的事务或连接。"""
    with closing(sqlite3.connect(path, timeout=0.1, isolation_level=None)) as raw:
        raw.execute("BEGIN EXCLUSIVE")
        raw.execute("ROLLBACK")
