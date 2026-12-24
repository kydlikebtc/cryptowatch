"""登录审计：记下建了哪个会话、挤掉几台；后面的步骤失败时审计行不能跟着消失。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager

import httpx
import pytest

from relay.db import DatabaseError
from relay.models import LoginAuditEntry, LoginResult
from relay.repository import Repository
from relay.runtime import Runtime
from relay.testing import ClientFactory, MutableClock, issue_code, login


def _audit(runtime: Runtime) -> tuple[LoginAuditEntry, ...]:
    with runtime.db.read() as repo:
        return repo.list_audit()


async def test_success_records_the_session_and_how_many_were_evicted(
    new_client: ClientFactory, runtime: Runtime, clock: MutableClock
) -> None:
    issued = issue_code(runtime, devices=2)
    for _ in range(3):
        await login(new_client(), issued.plaintext)
        clock.advance(s=60)
    with runtime.db.read() as repo:
        alive = [s.id for s in repo.list_sessions()]
    entries = _audit(runtime)
    assert [e.evicted for e in entries] == [0, 0, 1]
    assert [e.session_id for e in entries][1:] == alive
    assert entries[0].session_id not in alive, "被挤掉的会话删了，审计里的编号还在"


async def test_lowered_limit_records_every_evicted_device(
    new_client: ClientFactory, runtime: Runtime
) -> None:
    issued = issue_code(runtime, devices=3)
    for _ in range(3):
        await login(new_client(), issued.plaintext)
    with runtime.db.write() as repo:
        repo.set_max_devices(issued.record.id, 1)
    await login(new_client(), issued.plaintext)
    assert _audit(runtime)[-1].evicted == 3


async def test_rejected_attempts_have_no_session(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    await login(client, "TEST-AAAA-AAAA")
    (entry,) = _audit(runtime)
    assert (entry.result, entry.session_id, entry.evicted) == (LoginResult.INVALID_CODE, None, 0)


async def test_audit_survives_when_the_session_cannot_be_created(
    new_client: ClientFactory,
    runtime: Runtime,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """踢掉旧设备之后建不了新会话：旧设备要留着，审计要记下这次尝试，但不能说建了会话。"""
    issued = issue_code(runtime, devices=1)
    device = new_client()
    await login(device, issued.plaintext)
    caplog.clear()

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("建会话失败")

    with monkeypatch.context() as patch:
        patch.setattr(Repository, "create_session", broken)
        assert (await login(new_client(ip="198.51.100.7"), issued.plaintext)).status_code == 500
    first, second = _audit(runtime)
    assert (second.code_id, second.ip, second.result) == (
        issued.record.id,
        "198.51.100.7",
        LoginResult.SUCCESS,
    )
    assert (second.session_id, second.evicted) == (None, 0)
    assert first.session_id is not None
    assert (await device.get("/api/me")).status_code == 200, "没换成新设备，旧设备不能白踢"
    assert "login_ok" not in {r.getMessage() for r in caplog.records}
    (failed,) = [r for r in caplog.records if r.getMessage() == "login_failed"]
    assert vars(failed)["ctx"]["audited"] is True


async def test_audit_survives_a_failed_commit(
    client: httpx.AsyncClient, runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """失败不只发生在语句上：提交时才报错，同样要留下审计行。"""
    issued = issue_code(runtime)
    real_write = runtime.db.write

    @contextmanager
    def write() -> Iterator[Repository]:
        with real_write() as repo:
            yield repo
            if repo.list_sessions():  # 只有登录那个事务里建了会话
                raise DatabaseError("提交失败")

    with monkeypatch.context() as patch:
        patch.setattr(runtime.db, "write", write)
        assert (await login(client, issued.plaintext)).status_code == 500
    (entry,) = _audit(runtime)
    assert (entry.result, entry.session_id) == (LoginResult.SUCCESS, None)
    with runtime.db.read() as repo:
        assert repo.list_sessions() == ()


async def test_a_broken_audit_table_still_reports_the_original_error(
    client: httpx.AsyncClient, runtime: Runtime, caplog: pytest.LogCaptureFixture
) -> None:
    """审计怎么都写不进时登录失败，日志里要有足够的线索，且不含订阅码。"""
    issued = issue_code(runtime)
    path = runtime.settings.db_url.removeprefix("sqlite:///")
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("DROP TABLE login_audit")
    assert (await login(client, issued.plaintext)).status_code == 500
    (failed,) = [r for r in caplog.records if r.getMessage() == "login_failed"]
    context = vars(failed)["ctx"]
    assert (context["code_id"], context["result"], context["audited"]) == (
        issued.record.id,
        "success",
        False,
    )
    assert issued.plaintext not in caplog.text
    with runtime.db.read() as repo:
        assert repo.list_sessions() == (), "没有审计行就不该有会话"
