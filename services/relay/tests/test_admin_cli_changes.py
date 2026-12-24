"""管理 CLI 的改动类命令（修改、恢复、审计）、登录审计查询，以及与运行中的服务并存。"""

from __future__ import annotations

import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from relay import cli
from relay.config import Settings
from relay.db import DatabaseError
from relay.models import LoginResult
from relay.runtime import Runtime
from relay.testing import DAY_MS, PEPPER, START_MS, MutableClock, issue_code

from .old_relay_db import fill_old_database

MIN_MS = 60_000


@pytest.fixture(autouse=True)
def _env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """命令行与 `runtime` 夹具用同一个库文件。"""
    monkeypatch.setenv("RELAY_DB_URL", settings.db_url)
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_CODE_PREFIX", "TEST")


@pytest.fixture
def db_path(settings: Settings) -> Path:
    return Path(settings.db_url.removeprefix("sqlite:///"))


def run(clock: MutableClock, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(["admin", *argv], out=out, clock=clock)
    return code, out.getvalue()


def _actions(db_path: Path) -> list[tuple[int, str, str, dict[str, Any], str]]:
    with closing(sqlite3.connect(db_path)) as raw:
        rows = raw.execute("SELECT at, action, target, detail_json, ip FROM admin_audit")
        return [(at, action, target, json.loads(d), ip) for at, action, target, d, ip in rows]


# ---------------------------------------------------------------- 修改与恢复


def test_codes_edit(runtime: Runtime, clock: MutableClock) -> None:
    issued = issue_code(runtime, devices=3)
    for n in range(3):
        runtime.auth.login(issued.plaintext, ip=f"198.51.100.{n}", user_agent="")
    code, out = run(clock, "codes", "edit", "1", "--devices", "1", "--label", "新", "--note", "友")
    assert code == 0
    assert "设备上限 3 → 1" in out
    assert "现有 3 台" in out, "调低上限不会立即踢人，要告诉操作的人"
    assert "下次登录" in out
    with runtime.db.read() as repo:
        (after,) = repo.list_codes()
        assert len(repo.list_sessions()) == 3
    assert (after.max_devices, after.label, after.note) == (1, "新", "友")
    assert run(clock, "codes", "edit", "1", "--note", "")[0] == 0
    with runtime.db.read() as repo:
        assert repo.list_codes()[0].note is None
    assert run(clock, "codes", "edit", "99", "--devices", "1") == (1, "订阅码 99 不存在\n")


@pytest.mark.parametrize(
    "argv",
    [
        ("codes", "edit", "1"),  # 什么都没说要改
        ("codes", "edit", "1", "--devices", "0"),
        ("codes", "edit", "1", "--label", " "),
        ("codes", "restore"),
        ("audit",),
        ("audit", "logins", "--hours", "0"),
        ("audit", "logins", "--hours", "721"),
        ("audit", "logins", "--code-id", "x"),
    ],
)
def test_usage_errors_exit_2(clock: MutableClock, argv: tuple[str, ...]) -> None:
    assert run(clock, *argv) == (2, "")


def test_codes_restore(runtime: Runtime, clock: MutableClock) -> None:
    issued = issue_code(runtime, days=1)
    run(clock, "codes", "revoke", "1")
    code, out = run(clock, "codes", "restore", "1")
    assert (code, "已恢复" in out, "2027-01-16T08:00:00Z" in out) == (0, True, True)
    assert "过期" not in out
    login = runtime.auth.login(issued.plaintext, ip="198.51.100.1", user_agent="")
    assert login.result is LoginResult.SUCCESS
    code, out = run(clock, "codes", "restore", "1")
    assert (code, "没有被吊销" in out) == (0, True)
    run(clock, "codes", "revoke", "1")
    clock.advance(s=2 * DAY_MS // 1000)
    code, out = run(clock, "codes", "restore", "1")
    assert (code, "已过期" in out, "extend" in out) == (0, True, True)
    assert run(clock, "codes", "restore", "99") == (1, "订阅码 99 不存在\n")


# ---------------------------------------------------------------- 审计


def test_changes_are_audited_like_the_console(
    runtime: Runtime, db_path: Path, clock: MutableClock
) -> None:
    """没启用过后台的库也要有审计：表不存在就先建，来源写 cli。"""
    code, plaintext = run(
        clock, "codes", "create", "--label", "甲", "--days", "1", "--devices", "2", "--note", "密"
    )
    assert code == 0
    runtime.auth.login(plaintext.strip(), ip="198.51.100.1", user_agent="")
    for argv in (
        ("codes", "extend", "1", "--days", "3"),
        ("codes", "edit", "1", "--devices", "4"),
        ("sessions", "kick", "1"),
        ("codes", "revoke", "1"),
        ("codes", "restore", "1"),
        ("codes", "revoke", "99"),
    ):
        run(clock, *argv)
    run(clock, "codes", "list")
    run(clock, "sessions", "list")
    rows = _actions(db_path)
    assert {(at, ip) for at, _a, _t, _d, ip in rows} == {(START_MS, "cli")}
    expires_ms = START_MS + 4 * DAY_MS
    assert [(action, target, detail) for _at, action, target, detail, _ip in rows] == [
        (
            "codes.create",
            "codes",
            {"outcome": "ok", "label": "甲", "days": 1, "devices": 2, "count": 1, "code_ids": [1]},
        ),
        ("codes.extend", "code:1", {"outcome": "ok", "days": 3, "expires_ms": expires_ms}),
        ("codes.edit", "code:1", {"outcome": "ok", "devices": 4, "devices_before": 2}),
        ("sessions.kick", "session:1", {"outcome": "ok"}),
        ("codes.revoke", "code:1", {"outcome": "ok", "sessions_kicked": 0}),
        ("codes.restore", "code:1", {"outcome": "ok", "state": "active"}),
        ("codes.revoke", "code:99", {"outcome": "not_found"}),
    ]
    assert plaintext.strip() not in str(rows)


def test_nothing_changes_when_the_audit_cannot_be_written(
    runtime: Runtime,
    clock: MutableClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    issue_code(runtime)

    def broken(*_args: object, **_kwargs: object) -> int:
        raise DatabaseError("数据库写入失败")

    monkeypatch.setattr("relay.admin.store.AdminStore.begin_action", broken)
    assert run(clock, "codes", "revoke", "1") == (1, "")
    assert run(clock, "codes", "create", "--label", "a", "--days", "1", "--devices", "1") == (1, "")
    with runtime.db.read() as repo:
        (code,) = repo.list_codes()
    assert code.is_usable(clock.now_ms())
    refused = [r for r in caplog.records if r.getMessage() == "admin_audit_unavailable"]
    assert [vars(r)["ctx"]["action"] for r in refused] == ["codes.revoke", "codes.create"]


def test_commands_never_lock_out_logins_of_a_running_service(
    runtime: Runtime, db_path: Path, clock: MutableClock
) -> None:
    """命令行有自己的连接与写锁，和另一个进程一样：两边只能靠数据库自己排队。"""
    issued = issue_code(runtime, devices=2)
    rounds = 25

    def logins() -> list[bool]:
        return [
            runtime.auth.login(issued.plaintext, ip=f"198.51.100.{n}", user_agent="").result
            is LoginResult.SUCCESS
            for n in range(rounds * 4)
        ]

    def changes() -> list[int]:
        return [
            run(clock, "codes", "edit", "1", "--devices", str(1 + n % 3))[0] for n in range(rounds)
        ]

    with ThreadPoolExecutor(2) as pool:
        login_result, change_result = pool.submit(logins), pool.submit(changes)
        assert all(login_result.result())
        assert change_result.result() == [0] * rounds
    with runtime.db.read() as repo:
        entries = repo.list_audit()
    assert len(entries) == rounds * 4
    assert all(entry.session_id is not None for entry in entries)
    assert [detail["outcome"] for *_rest, detail, _ip in _actions(db_path)] == ["ok"] * rounds


# ---------------------------------------------------------------- 登录审计


def _seed(runtime: Runtime, code_id: int | None, ip: str, at_ms: int, **extra: Any) -> None:
    result = LoginResult.INVALID_CODE if code_id is None else LoginResult.SUCCESS
    with runtime.db.write() as repo:
        repo.add_audit(
            code_id=code_id, ip=ip, user_agent="Mozilla", result=result, now_ms=at_ms, **extra
        )


def test_audit_logins(runtime: Runtime, clock: MutableClock) -> None:
    first, second = (issue_code(runtime, label=x, devices=1).record.id for x in ("甲", "乙"))
    _seed(runtime, first, "198.51.100.1", START_MS - 20 * MIN_MS, session_id=7)
    _seed(runtime, first, "203.0.113.1", START_MS - 10 * MIN_MS, session_id=8, evicted=1)
    _seed(runtime, second, "198.51.100.5", START_MS - 5 * MIN_MS, session_id=9)
    _seed(runtime, None, "198.51.100.6", START_MS - 30 * 60 * MIN_MS)

    code, out = run(clock, "audit", "logins")
    assert code == 0
    lines = out.splitlines()
    assert lines[0].split("\t") == [
        "时间(UTC)", "订阅码ID", "标签", "结果", "会话ID", "挤下线", "IP", "UA",
    ]  # fmt: skip
    assert lines[1].split("\t") == [
        "2027-01-15T07:55:00Z", str(second), "乙", "success", "9", "0", "198.51.100.5", "Mozilla",
    ]  # fmt: skip
    assert "2027-01-15T07:50:00Z" in lines[2], "新的在前"
    hint = "\n".join(lines[4:])
    assert "疑似共享" in hint
    assert "仅供参考" in hint
    assert f"#{first}" in hint
    assert "甲" in hint
    assert "2 个来源" in hint
    assert "10.0 分钟" in hint
    assert "乙" not in hint

    only = run(clock, "audit", "logins", "--code-id", str(second))[1]
    assert ("乙" in only, "甲" in only, "疑似共享：没有" in only) == (True, False, True)
    wider = run(clock, "audit", "logins", "--hours", "48")[1]
    assert "invalid_code" in wider
    code, out = run(clock, "audit", "logins", "--code-id", "99")
    assert (code, "没有登录记录" in out) == (0, True)


def test_audit_logins_as_json(runtime: Runtime, clock: MutableClock) -> None:
    code_id = issue_code(runtime, label="甲", devices=1).record.id
    for ip in ("198.51.100.1", "203.0.113.1"):
        _seed(runtime, code_id, ip, START_MS - MIN_MS)
    code, out = run(clock, "audit", "logins", "--json")
    rows = [json.loads(line) for line in out.splitlines()]
    assert (code, [row["type"] for row in rows]) == (0, ["login", "login", "sharing"])
    assert (rows[0]["at"], rows[0]["ip"]) == ("2027-01-15T07:59:00Z", "203.0.113.1")
    assert rows[2]["reasons"] == ["too_many_sources", "fast_network_switch"]
    assert (rows[2]["code_id"], rows[2]["suspected"]) == (code_id, True)


def test_control_characters_never_reach_the_terminal(runtime: Runtime, clock: MutableClock) -> None:
    """UA 由对方随意填写，而看这份输出的是管理员的终端。"""
    with runtime.db.write() as repo:
        repo.add_audit(
            code_id=None,
            ip="198.51.100.1",
            user_agent="a\x1b[2Jb\tc",
            result=LoginResult.INVALID_CODE,
            now_ms=START_MS,
        )
    for argv in (("audit", "logins"), ("audit", "logins", "--json")):
        out = run(clock, *argv)[1]
        assert "\x1b" not in out
    assert run(clock, "audit", "logins")[1].splitlines()[1].endswith("\ta?[2Jb?c")


def test_long_audits_say_that_they_were_cut(
    runtime: Runtime, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("relay.admincli.AUDIT_ROWS", 2)
    for _ in range(3):
        _seed(runtime, None, "198.51.100.1", START_MS - 1)
    out = run(clock, "audit", "logins")[1]
    assert "共 3 条" in out
    assert "只列出最近 2 条" in out


# ---------------------------------------------------------------- 升不了级的旧库


def test_listing_works_on_an_old_database_that_cannot_be_upgraded(
    settings: Settings, db_path: Path, clock: MutableClock, caplog: pytest.LogCaptureFixture
) -> None:
    """订阅码与会话的列表不碰新列，旧库上照样能看；登录审计要用新列，明说失败。"""
    fill_old_database(db_path)
    db_path.chmod(0o444)
    before = db_path.read_bytes()
    code, out = run(clock, "codes", "list", "--json")
    assert (code, [json.loads(line)["label"] for line in out.splitlines()]) == (
        0,
        ["张三", "已吊销"],
    )
    code, out = run(clock, "sessions", "list", "--json")
    assert (code, len(out.splitlines())) == (0, 2)
    assert run(clock, "audit", "logins") == (1, "")
    assert run(clock, "codes", "restore", "4") == (1, "")
    names = {r.getMessage() for r in caplog.records}
    assert {"relay_db_upgrade_skipped", "database_error"} <= names
    assert db_path.read_bytes() == before
