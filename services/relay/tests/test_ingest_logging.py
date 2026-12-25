"""日志量：一次收块只留一条；成功的写入与读块不打访问日志，失败的一条不少。"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

import httpx
import pytest

from relay.accesslog import quiet_blocks_access, quiet_ingest_access
from relay.broadcast import Broadcaster
from relay.ingest import create_ingest_app
from relay.runtime import Runtime
from relay.testing import MutableClock, fixture_bytes, push_block, push_price

ACCESS = "uvicorn.access"
_FORMAT = '%s - "%s %s HTTP/%s" %d'  # 与 uvicorn 打访问日志时用的一致


def _events(caplog: pytest.LogCaptureFixture) -> list[tuple[str, dict[str, Any]]]:
    return [(r.getMessage(), vars(r).get("ctx", {})) for r in caplog.records]


# ---------------------------------------------------------------- 收块


async def test_one_push_leaves_one_line(
    runtime: Runtime,
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    subs = [runtime.broadcaster.subscribe() for _ in range(3)]
    caplog.clear()
    caplog.set_level(logging.INFO)
    body = fixture_bytes("core")
    assert (await push_block(ingest_client, clock, "core", body)).status_code == 200
    ours = [(event, ctx) for event, ctx in _events(caplog) if not event.startswith("HTTP Request")]
    ((event, ctx),) = ours
    stored = runtime.blocks.get("core")
    assert stored is not None
    assert event == "ingest_accepted"
    elapsed_ms = ctx.pop("elapsed_ms")
    assert 0 <= elapsed_ms < 5_000
    assert ctx == {
        "block": "core",
        "content_hash": stored.content_hash,
        "generated_ms": stored.generated_ms,
        "bytes": len(body),
        "changed": True,
        "delivered": len(subs),
    }


async def test_a_resend_says_nothing_was_delivered(
    runtime: Runtime,
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime.broadcaster.subscribe()
    await push_block(ingest_client, clock, "core")
    caplog.clear()
    caplog.set_level(logging.INFO)
    await push_block(ingest_client, clock, "core")
    ((_, ctx),) = [e for e in _events(caplog) if e[0] == "ingest_accepted"]
    assert (ctx["changed"], ctx["delivered"]) == (False, 0)


async def test_dropping_a_slow_reader_is_still_reported(
    runtime: Runtime, clock: MutableClock, caplog: pytest.LogCaptureFixture
) -> None:
    """合并掉的只是成功的那几条；有人被踢仍单独告警。"""
    tiny = replace(runtime, broadcaster=Broadcaster(queue_size=1, max_subscribers=5))
    tiny.broadcaster.subscribe()
    transport = httpx.ASGITransport(app=create_ingest_app(tiny), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://ingest.test") as client:
        await push_block(client, clock, "core")
        await push_block(client, clock, "market")
    events = _events(caplog)
    assert [ctx["block"] for e, ctx in events if e == "sse_slow_subscribers_dropped"] == ["market"]


# ---------------------------------------------------------------- 访问日志


def _access(method: str, path: str, status: int) -> None:
    logging.getLogger(ACCESS).info(_FORMAT, "127.0.0.1:5", method, path, "1.1", status)


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage().split('"', 1)[1] for r in caplog.records if r.name == ACCESS]


def test_only_successful_pushes_are_silenced(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    kept = [
        ("POST", "/ingest/price", 401),
        ("POST", "/ingest/blocks/core", 409),
        ("POST", "/ingest/blocks/core", 500),
        ("GET", "/ingest/blocks/core", 200),  # 公开端口的前端回退页，不是写入
        ("POST", "/api/auth/login", 204),
        ("GET", "/api/blocks/core", 200),
        ("GET", "/api/x?next=/ingest/price", 200),
    ]
    with quiet_ingest_access(enabled=True):
        _access("POST", "/ingest/price", 200)
        _access("POST", "/ingest/blocks/core", 200)
        for item in kept:
            _access(*item)
    assert _lines(caplog) == [f'{m} {p} HTTP/1.1" {s}' for m, p, s in kept]


def test_the_switch_and_the_exit_restore_everything(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    before = list(logging.getLogger(ACCESS).filters)
    with quiet_ingest_access(enabled=False):
        _access("POST", "/ingest/price", 200)
    with pytest.raises(RuntimeError), quiet_ingest_access(enabled=True):
        raise RuntimeError("服务异常退出")
    assert logging.getLogger(ACCESS).filters == before
    _access("POST", "/ingest/price", 200)
    assert len(_lines(caplog)) == 2


@pytest.mark.parametrize("args", [(), ("a", "b"), ("ip", "POST", "/ingest/price", "1.1", "200")])
def test_records_of_an_unexpected_shape_are_kept(
    args: tuple[object, ...], caplog: pytest.LogCaptureFixture
) -> None:
    """uvicorn 哪天改了参数，宁可多打也不能悄悄丢日志。"""
    caplog.set_level(logging.INFO)
    with quiet_ingest_access(enabled=True):
        logging.getLogger(ACCESS).info(" ".join(["%s"] * len(args)) or "空", *args)
    assert len([r for r in caplog.records if r.name == ACCESS]) == 1


async def test_a_price_push_leaves_only_the_periodic_summary(
    ingest_client: httpx.AsyncClient, clock: MutableClock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    for _ in range(61):
        assert (await push_price(ingest_client, clock)).status_code == 200
        clock.advance(s=1)
    ours = [e for e, _ in _events(caplog) if not e.startswith("HTTP Request")]
    assert set(ours) == {"price_ingest_summary"}
    assert len(ours) <= 2


def test_only_successful_block_reads_are_silenced(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    kept = [
        ("GET", "/api/blocks/core", 401),
        ("GET", "/api/blocks/nope", 404),
        ("GET", "/api/blocks/core", 503),  # 还没有数据
        ("GET", "/api/blocks/core", 500),
        ("HEAD", "/api/blocks/core", 405),
        ("GET", "/api/blocks", 200),  # 没有块名，不是读块
        ("GET", "/api/blocksx/core", 200),
        ("GET", "/api/x?next=/api/blocks/core", 200),
        ("GET", "/api/me", 200),
        ("POST", "/ingest/price", 200),  # 归另一个开关管
    ]
    with quiet_blocks_access(enabled=True):
        for path in ("/api/blocks/core", "/api/blocks/core?t=1"):
            _access("GET", path, 200)
            _access("GET", path, 304)
        for item in kept:
            _access(*item)
    assert _lines(caplog) == [f'{m} {p} HTTP/1.1" {s}' for m, p, s in kept]


def test_the_two_switches_do_not_affect_each_other(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    before = list(logging.getLogger(ACCESS).filters)
    with quiet_ingest_access(enabled=True), quiet_blocks_access(enabled=False):
        _access("POST", "/ingest/price", 200)
        _access("GET", "/api/blocks/core", 304)
    with quiet_ingest_access(enabled=True), quiet_blocks_access(enabled=True):
        _access("POST", "/ingest/price", 200)
        _access("GET", "/api/blocks/core", 304)
    assert _lines(caplog) == ['GET /api/blocks/core HTTP/1.1" 304']
    assert logging.getLogger(ACCESS).filters == before, "退出后两个过滤器都要撤掉"
