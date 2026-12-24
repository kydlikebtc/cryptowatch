"""管理 CLI：`python -m relay admin ...` 的每个子命令。"""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
from pathlib import Path

import pytest
from pydantic import SecretStr

from relay import cli
from relay.config import AdminSettings
from relay.credentials import CODE_ALPHABET, hash_code, hash_token
from relay.db import Database
from relay.models import CodeStatus
from relay.testing import DAY_MS, PEPPER, START_MS, MutableClock

CODE_RE = re.compile(rf"^VIP-[{CODE_ALPHABET}]{{4}}-[{CODE_ALPHABET}]{{4}}$")


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "nested" / "relay.db"
    monkeypatch.setenv("RELAY_DB_URL", f"sqlite:///{path}")
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_CODE_PREFIX", "VIP")
    monkeypatch.delenv("RELAY_INGEST_SECRET", raising=False)  # 管理命令不需要写入口密钥
    return path


def run(clock: MutableClock, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(["admin", *argv], out=out, clock=clock)
    return code, out.getvalue()


def _db(db_path: Path) -> Database:
    return Database(f"sqlite:///{db_path}")


def _add_session(db_path: Path, code_id: int, token: str, now_ms: int) -> int:
    db = _db(db_path)
    try:
        with db.write() as repo:
            return repo.create_session(
                code_id=code_id,
                token_hash=hash_token(token),
                now_ms=now_ms,
                user_agent="Mozilla/5.0 (测试)",
                ip="198.51.100.9",
            ).id
    finally:
        db.close()


def test_codes_create_prints_plaintext_once_and_stores_only_hash(
    db_path: Path, clock: MutableClock
) -> None:
    code, out = run(
        clock, "codes", "create", "--label", "首批用户", "--days", "30", "--devices", "3",
        "--count", "4", "--note", "内测",
    )  # fmt: skip
    assert code == 0
    lines = out.splitlines()
    assert len(lines) == 4
    assert len(set(lines)) == 4
    assert all(CODE_RE.match(line) for line in lines)

    db = _db(db_path)
    try:
        with db.read() as repo:
            codes = repo.list_codes()
    finally:
        db.close()
    assert {c.code_hash for c in codes} == {hash_code(PEPPER, line) for line in lines}
    for c in codes:
        assert (c.label, c.max_devices, c.status, c.note) == (
            "首批用户",
            3,
            CodeStatus.ACTIVE,
            "内测",
        )
        assert c.expires_at == START_MS + 30 * DAY_MS
        assert c.created_at == START_MS

    raw = db_path.read_bytes()
    wal = db_path.with_name(db_path.name + "-wal")
    raw += wal.read_bytes() if wal.exists() else b""
    for line in lines:
        assert line.encode() not in raw
        assert line.split("-", 1)[1].encode() not in raw


def test_codes_create_defaults_to_one(db_path: Path, clock: MutableClock) -> None:
    code, out = run(clock, "codes", "create", "--label", "a", "--days", "1", "--devices", "1")
    assert code == 0
    assert len(out.splitlines()) == 1


@pytest.mark.parametrize(
    "argv",
    [
        ("codes", "create", "--days", "1", "--devices", "1"),  # 缺 label
        ("codes", "create", "--label", "a", "--days", "0", "--devices", "1"),
        ("codes", "create", "--label", "a", "--days", "1", "--devices", "0"),
        ("codes", "create", "--label", "a", "--days", "1", "--devices", "1", "--count", "0"),
        ("codes", "create", "--label", "a", "--days", "x", "--devices", "1"),
        ("codes", "create", "--label", " ", "--days", "1", "--devices", "1"),
        ("codes", "extend", "1", "--days", "-3"),
        ("codes", "revoke"),
        ("codes",),
        ("nonsense",),
        (),
    ],
)
def test_usage_errors_exit_2(db_path: Path, clock: MutableClock, argv: tuple[str, ...]) -> None:
    code, out = run(clock, *argv)
    assert code == 2
    assert out == ""


def test_codes_list(db_path: Path, clock: MutableClock) -> None:
    assert run(clock, "codes", "list") == (0, "（没有订阅码）\n")
    _, created = run(clock, "codes", "create", "--label", "甲", "--days", "1", "--devices", "2")
    run(clock, "codes", "create", "--label", "乙", "--days", "10", "--devices", "5")
    _add_session(db_path, 1, "tok-a", clock.now_ms())
    clock.advance(s=2 * 86_400)

    code, out = run(clock, "codes", "list")
    assert code == 0
    assert created.strip() not in out
    rows = out.splitlines()
    assert len(rows) == 3
    assert "甲" in rows[1]
    assert "expired" in rows[1]
    assert "1/2" in rows[1]
    assert "乙" in rows[2]
    assert "active" in rows[2]
    assert "0/5" in rows[2]
    assert "2027-01-25T08:00:00Z" in rows[2]

    code, out = run(clock, "codes", "list", "--json")
    parsed = [json.loads(line) for line in out.splitlines()]
    assert [(p["id"], p["label"], p["state"], p["active_devices"]) for p in parsed] == [
        (1, "甲", "expired", 1),
        (2, "乙", "active", 0),
    ]
    assert "code_hash" not in parsed[0]


def test_codes_revoke_also_drops_sessions(db_path: Path, clock: MutableClock) -> None:
    run(clock, "codes", "create", "--label", "甲", "--days", "1", "--devices", "2", "--count", "2")
    _add_session(db_path, 1, "tok-a", clock.now_ms())
    _add_session(db_path, 1, "tok-b", clock.now_ms())
    keep = _add_session(db_path, 2, "tok-c", clock.now_ms())

    code, out = run(clock, "codes", "revoke", "1")
    assert code == 0
    assert "已吊销" in out
    assert "2" in out  # 踢掉的会话数
    db = _db(db_path)
    try:
        with db.read() as repo:
            first = repo.get_code(1)
            assert first is not None
            assert first.status == CodeStatus.REVOKED
            assert [s.id for s in repo.list_sessions()] == [keep]
    finally:
        db.close()
    assert "revoked" in run(clock, "codes", "list")[1]

    assert run(clock, "codes", "revoke", "1")[0] == 0  # 幂等
    code, out = run(clock, "codes", "revoke", "99")
    assert code == 1
    assert "不存在" in out


def test_codes_extend(db_path: Path, clock: MutableClock) -> None:
    run(clock, "codes", "create", "--label", "甲", "--days", "10", "--devices", "1")

    def expires() -> int:
        conn = sqlite3.connect(db_path)
        try:
            return int(conn.execute("SELECT expires_at FROM subscription_codes").fetchone()[0])
        finally:
            conn.close()

    code, out = run(clock, "codes", "extend", "1", "--days", "5")
    assert code == 0
    assert "2027-01-30T08:00:00Z" in out
    assert expires() == START_MS + 15 * DAY_MS  # 未过期：在原到期日上顺延

    clock.advance(s=20 * 86_400)  # 已过期 5 天：从现在起算
    assert run(clock, "codes", "extend", "1", "--days", "7")[0] == 0
    assert expires() == clock.now_ms() + 7 * DAY_MS

    code, out = run(clock, "codes", "extend", "42", "--days", "1")
    assert code == 1
    assert "不存在" in out


def test_sessions_list_and_kick(db_path: Path, clock: MutableClock) -> None:
    assert run(clock, "sessions", "list") == (0, "（没有会话）\n")
    run(clock, "codes", "create", "--label", "甲", "--days", "1", "--devices", "2", "--count", "2")
    s1 = _add_session(db_path, 1, "secret-token-a", clock.now_ms())
    s2 = _add_session(db_path, 2, "secret-token-b", clock.now_ms())

    code, out = run(clock, "sessions", "list")
    assert code == 0
    assert len(out.splitlines()) == 3
    assert "198.51.100.9" in out
    assert "Mozilla/5.0" in out
    assert "secret-token" not in out
    assert hash_token("secret-token-a") not in out

    code, out = run(clock, "sessions", "list", "--code-id", "2")
    assert len(out.splitlines()) == 2
    code, out = run(clock, "sessions", "list", "--code-id", "2", "--json")
    (row,) = [json.loads(line) for line in out.splitlines()]
    assert (row["id"], row["code_id"], row["ip"]) == (s2, 2, "198.51.100.9")
    assert "token_hash" not in row

    code, out = run(clock, "sessions", "kick", str(s1))
    assert code == 0
    assert "已踢出" in out
    assert len(run(clock, "sessions", "list")[1].splitlines()) == 2
    code, out = run(clock, "sessions", "kick", str(s1))
    assert code == 1
    assert "不存在" in out


def test_missing_pepper_exits_2(
    db_path: Path, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RELAY_CODE_PEPPER")
    code, out = run(clock, "codes", "list")
    assert code == 2
    assert out == ""


def test_database_error_exits_1(
    clock: MutableClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("RELAY_DB_URL", f"sqlite:///{blocker}/sub/relay.db")  # 父路径是个文件
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    code, _ = run(clock, "codes", "list")
    assert code == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")
def test_read_only_database_still_lists_but_refuses_changes(
    db_path: Path, clock: MutableClock, caplog: pytest.LogCaptureFixture
) -> None:
    """只看不改的命令在库写不进时照样可用（排查时正需要它）；要改的命令一开始就说清楚。"""
    run(clock, "codes", "create", "--label", "甲", "--days", "1", "--devices", "2")
    _add_session(db_path, 1, "secret-token-a", clock.now_ms())
    db_path.chmod(0o444)

    code, out = run(clock, "codes", "list", "--json")
    assert (code, len(out.splitlines())) == (0, 1)
    code, out = run(clock, "sessions", "list", "--json")
    assert (code, len(out.splitlines())) == (0, 1)
    for argv in (
        ("codes", "create", "--label", "乙", "--days", "1", "--devices", "2"),
        ("codes", "revoke", "1"),
        ("codes", "extend", "1", "--days", "1"),
        ("sessions", "kick", "1"),
    ):
        caplog.clear()
        assert run(clock, *argv) == (1, "")
        (failed,) = [r for r in caplog.records if r.getMessage() == "database_error"]
        assert "检查文件属主/权限（容器以 uid 10001 运行）" in vars(failed)["ctx"]["error"]


def test_admin_settings_type() -> None:
    assert AdminSettings(code_pepper=SecretStr(PEPPER)).db_url.startswith("sqlite:///")


def test_python_dash_m_relay_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy

    monkeypatch.setattr("sys.argv", ["relay"])
    with pytest.raises(SystemExit) as info:
        runpy.run_module("relay", run_name="__main__")
    assert info.value.code == 2
