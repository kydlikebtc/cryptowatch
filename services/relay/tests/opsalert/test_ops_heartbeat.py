"""心跳：GET 一次、失败只在变化时记日志、地址绝不出现在任何日志里。"""

from __future__ import annotations

import logging
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from relay.opsalert.heartbeat import Heartbeat

from .ops_kit import logged

URL = "https://beat.example/ping/5f0c6e2a-heartbeat-key/relay?token=hunter2hunter2"
PARTS = ("5f0c6e2a", "hunter2", "beat.example/ping")


def _beat(handler: Callable[[httpx.Request], httpx.Response], url: str = URL) -> Heartbeat:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Heartbeat(SecretStr(url), client, timeout_s=1.0)


async def test_gets_the_url_once() -> None:
    seen: list[tuple[str, str]] = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        return httpx.Response(200)

    heartbeat = _beat(ok)
    assert await heartbeat.beat() is True
    await heartbeat.aclose()
    assert seen == [("GET", URL)]


@pytest.mark.parametrize("status", [301, 404, 500])
async def test_other_statuses_are_failures(status: int) -> None:
    heartbeat = _beat(lambda _r: httpx.Response(status, headers={"location": URL}))
    assert await heartbeat.beat() is False
    await heartbeat.aclose()


async def test_failures_are_logged_on_change_without_the_url(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    broken = True

    def flaky(request: httpx.Request) -> httpx.Response:
        if broken:
            raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
        return httpx.Response(204)

    heartbeat = _beat(flaky)
    assert [await heartbeat.beat() for _ in range(3)] == [False, False, False]
    broken = False
    assert [await heartbeat.beat() for _ in range(2)] == [True, True]
    await heartbeat.aclose()
    text = logged(caplog)
    assert text.count("ops_heartbeat_failed") == 1
    assert text.count("ops_heartbeat_back") == 1
    assert "ConnectError" in text
    assert not [part for part in PARTS if part in text]
    assert "HTTP Request" in text  # httpx 自己的那条还在，只是地址被遮住了


async def test_log_guard_is_removed_on_close() -> None:
    before = list(logging.getLogger("httpx").filters)
    heartbeat = _beat(lambda _r: httpx.Response(200))
    assert len(logging.getLogger("httpx").filters) == len(before) + 1
    await heartbeat.aclose()
    await heartbeat.aclose()
    assert logging.getLogger("httpx").filters == before


async def test_unexpected_errors_do_not_escape(caplog: pytest.LogCaptureFixture) -> None:
    def explode(_request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"bug near {URL}")

    heartbeat = _beat(explode)
    assert await heartbeat.beat() is False
    await heartbeat.aclose()
    assert "hunter2" not in logged(caplog)
    assert not [record for record in caplog.records if record.exc_info]
