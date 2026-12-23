"""不走完整 HTTP 流程更好测的内部行为：并发、数据库错误、中间件边界、管理操作的参数校验。"""

from __future__ import annotations

import threading
from typing import Any

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from relay import admin_ops
from relay.blocks import BlockStoreError
from relay.broadcast import Broadcaster
from relay.db import Database, DatabaseError
from relay.httpkit import ErrorBoundaryMiddleware, SecurityHeadersMiddleware
from relay.netutil import origin_matches_host
from relay.runtime import Runtime
from relay.sse import event_stream
from relay.testing import (
    ClientFactory,
    MutableClock,
    fixture_bytes,
    issue_code,
    login,
    push_block,
)


# ---------------------------------------------------------------- 并发
def test_concurrent_logins_never_exceed_device_limit(runtime: Runtime) -> None:
    issued = issue_code(runtime, devices=2)
    errors: list[BaseException] = []
    tokens: list[str] = []
    start = threading.Barrier(8)

    def worker(n: int) -> None:
        try:
            start.wait(timeout=5)
            for _ in range(5):
                outcome = runtime.auth.login(issued.plaintext, ip=f"198.51.100.{n}", user_agent="t")
                assert outcome.token is not None
                tokens.append(outcome.token)
                runtime.auth.authenticate(outcome.token)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    with runtime.db.read() as repo:
        sessions = repo.list_sessions(issued.record.id)
        audit = repo.list_audit()
    assert len(sessions) == 2
    assert len(audit) == 40
    assert sum(runtime.auth.authenticate(t) is not None for t in tokens) == 2


# ---------------------------------------------------------------- 数据库
def test_in_memory_database_works_across_threads() -> None:
    db = Database("sqlite://")
    try:
        with db.write() as repo:
            repo.create_code(
                code_hash="a" * 64, label="x", expires_at=1, max_devices=1, note=None, now_ms=0
            )
        seen: list[int] = []

        def read() -> None:
            with db.read() as repo:
                seen.append(len(repo.list_codes()))

        thread = threading.Thread(target=read)
        thread.start()
        thread.join()
        assert seen == [1]
    finally:
        db.close()


def _add_code(repo: Any, code_hash: str) -> None:
    repo.create_code(
        code_hash=code_hash, label="x", expires_at=1, max_devices=1, note=None, now_ms=0
    )


def _add_two_then_fail(runtime: Runtime, *, error: Exception | None) -> None:
    with runtime.db.write() as repo:
        _add_code(repo, "b" * 64)
        if error is not None:
            raise error
        _add_code(repo, "a" * 64)  # 与已有记录撞唯一约束


def test_write_error_rolls_back_and_wraps(runtime: Runtime) -> None:
    with runtime.db.write() as repo:
        _add_code(repo, "a" * 64)
    with pytest.raises(DatabaseError, match="写入失败"):
        _add_two_then_fail(runtime, error=None)
    with runtime.db.read() as repo:
        assert [c.code_hash for c in repo.list_codes()] == ["a" * 64]  # 整笔事务回滚


def test_read_error_wraps(runtime: Runtime) -> None:
    with pytest.raises(DatabaseError, match="读取失败"), runtime.db.read():
        raise OperationalError("select 1", {}, Exception("disk I/O error"))


def test_foreign_keys_enforced(runtime: Runtime) -> None:
    with pytest.raises(DatabaseError), runtime.db.write() as repo:
        repo.create_session(code_id=999, token_hash="t" * 64, now_ms=0, user_agent="", ip="")


def test_non_db_exceptions_pass_through_and_roll_back(runtime: Runtime) -> None:
    with pytest.raises(RuntimeError, match="业务异常"):
        _add_two_then_fail(runtime, error=RuntimeError("业务异常"))
    with runtime.db.read() as repo:
        assert repo.list_codes() == ()


# ---------------------------------------------------------------- 管理操作
def test_admin_ops_validate_arguments(runtime: Runtime) -> None:
    def create(**overrides: Any) -> object:
        kwargs: dict[str, Any] = {"label": "x", "days": 1, "devices": 1, "count": 1, "note": None}
        return admin_ops.create_codes(
            runtime.db, runtime.settings, runtime.clock, **{**kwargs, **overrides}
        )

    for bad in ({"days": 0}, {"devices": -1}, {"count": 0}, {"count": 1001}, {"label": "  "}):
        with pytest.raises(ValueError, match=r"正整数|最多|不能为空"):
            create(**bad)
    with pytest.raises(ValueError, match="正整数"):
        admin_ops.extend_code(runtime.db, runtime.clock, 1, days=0)
    with runtime.db.read() as repo:
        assert repo.list_codes() == ()


def test_created_code_repr_hides_plaintext(runtime: Runtime) -> None:
    issued = admin_ops.create_codes(
        runtime.db,
        runtime.settings,
        runtime.clock,
        label="x",
        days=1,
        devices=1,
        count=1,
        note=None,
    )[0]
    assert issued.plaintext not in repr(issued)
    assert issued.plaintext not in str((issued,))


# ---------------------------------------------------------------- HTTP 边界
async def test_login_cookie_lifetime_is_configured_max_age(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    resp = await login(client, issue_code(runtime, days=1).plaintext)
    assert f"Max-Age={runtime.settings.cookie_max_age_s}" in resp.headers["set-cookie"]


async def test_storage_failure_is_500_and_nothing_is_broadcast(
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
    runtime: Runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(_self: object, _block: object) -> None:
        raise BlockStoreError("落盘失败")

    monkeypatch.setattr(type(runtime.blocks), "put", boom)
    sub = runtime.broadcaster.subscribe()
    resp = await push_block(ingest_client, clock, "core")
    assert resp.status_code == 500
    assert resp.json() == {"error": "storage_failed"}
    assert runtime.blocks.get("core") is None
    assert sub._queue.empty()


async def test_older_generated_ms_is_still_accepted(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    from contract import build_envelope, dump_envelope, parse_core_envelope

    env = parse_core_envelope(fixture_bytes("core"))
    await push_block(ingest_client, clock, "core")
    older = build_envelope(
        "core",
        env.payload.model_copy(update={"notices": ("回放",)}),
        generated_ms=env.generated_ms - 1,
        cadence_s=env.cadence_s,
    )
    resp = await push_block(ingest_client, clock, "core", dump_envelope(older))
    assert resp.status_code == 200
    stored = runtime.blocks.get("core")
    assert stored is not None
    assert stored.generated_ms == env.generated_ms - 1


async def _run_asgi(app: Any, scope_type: str = "http") -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app({"type": scope_type, "path": "/api/x", "method": "GET", "headers": []}, receive, send)
    return sent


async def test_error_after_response_started_is_reraised() -> None:
    async def half_then_crash(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("流到一半崩了")

    with pytest.raises(RuntimeError, match="流到一半"):
        await _run_asgi(ErrorBoundaryMiddleware(half_then_crash))


async def test_middlewares_ignore_non_http_scopes() -> None:
    seen: list[str] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope["type"])

    wrapped = SecurityHeadersMiddleware(
        ErrorBoundaryMiddleware(inner), hsts_max_age_s=1, csp="default-src 'self'"
    )
    assert await _run_asgi(wrapped, "lifespan") == []
    assert seen == ["lifespan"]


async def test_event_stream_ends_quietly_when_cap_hit_after_precheck() -> None:
    bus = Broadcaster(queue_size=1, max_subscribers=1)
    bus.subscribe()

    async def valid() -> bool:
        return True

    stream = event_stream(
        bus, initial=lambda: (), ping_s=1, clock=MutableClock(), still_valid=valid
    )
    assert [chunk async for chunk in stream] == []
    assert bus.subscriber_count == 1


@pytest.mark.parametrize(
    ("origin", "host"),
    [
        ("https://a.example:notaport", "a.example"),
        ("https://a.example", "a.example:bad"),
        ("https://", "a"),
    ],
)
def test_origin_with_malformed_parts_is_rejected(origin: str, host: str) -> None:
    assert origin_matches_host(origin, host) is False


async def test_many_devices_each_get_distinct_sessions(
    new_client: ClientFactory, runtime: Runtime
) -> None:
    issued = issue_code(runtime, devices=5)
    devices = [new_client() for _ in range(5)]
    for d in devices:
        await login(d, issued.plaintext)
    assert len({d.cookies["sid"] for d in devices}) == 5
