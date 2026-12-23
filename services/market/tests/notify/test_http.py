"""HTTP 小工具：发 JSON、失败折成结果、密钥遮蔽与 `httpx` 日志过滤。"""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest
import respx

from market.config import Settings
from market.notify.http import (
    HttpReply,
    build_client,
    guard_logs,
    http_retryable,
    http_uncertain,
    no_response,
    post_json,
    redact,
    secret_parts,
)

from .fakes import FAKE_FEISHU_HOOK, FAKE_TG_URL, FAKE_TOKEN, FAKE_WECOM_HOOK

URL = "https://hooks.invalid/send"


@pytest.fixture
async def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(trust_env=False)


def test_redact_masks_every_secret_longest_first() -> None:
    text = f"POST {FAKE_WECOM_HOOK} failed; key=test-only-key-0002"
    cleaned = redact(text, ("test-only-key-0002", FAKE_WECOM_HOOK, ""))
    assert cleaned == "POST *** failed; key=***"
    assert redact("nothing to hide", (FAKE_TOKEN,)) == "nothing to hide"


def test_secret_parts_lists_the_pieces_that_carry_the_secret() -> None:
    assert secret_parts(FAKE_FEISHU_HOOK) == (FAKE_FEISHU_HOOK, "test-only-hook-0001")
    assert secret_parts(FAKE_WECOM_HOOK) == (FAKE_WECOM_HOOK, "test-only-key-0002")
    assert secret_parts("https://h.invalid/a?k=1") == ("https://h.invalid/a?k=1",)  # 太短的不列
    unparsable = "https://[::1/hook-secret-1"  # 方括号没闭合：httpx 解析不了，整串当密钥
    assert secret_parts(unparsable) == (unparsable,)


@respx.mock
async def test_post_json_returns_status_and_json_object(client: httpx.AsyncClient) -> None:
    route = respx.post(URL).respond(200, json={"code": 0})
    reply = await post_json(client, URL, {"a": "中文"}, timeout_s=1.0)
    assert reply == HttpReply(status=200, body={"code": 0})
    request = route.calls.last.request
    assert request.headers["content-type"] == "application/json"
    assert "中文".encode() in request.content  # 不转成 \\u 转义，省字节


@respx.mock
@pytest.mark.parametrize(
    "response",
    [httpx.Response(502, text="<html>bad gateway</html>"), httpx.Response(200, json=[1, 2])],
    ids=["not-json", "json-array"],
)
async def test_post_json_body_is_none_unless_a_json_object(
    client: httpx.AsyncClient, response: httpx.Response
) -> None:
    respx.post(URL).mock(return_value=response)
    reply = await post_json(client, URL, {}, timeout_s=1.0)
    assert (reply.status, reply.body, reply.failure) == (response.status_code, None, None)


@respx.mock
@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError(f"cannot reach {URL}"), httpx.ReadTimeout("slow"), httpx.InvalidURL(URL)],
    ids=["connect", "timeout", "invalid-url"],
)
async def test_post_json_folds_network_errors_into_a_type_name(
    client: httpx.AsyncClient, error: Exception
) -> None:
    respx.post(URL).mock(side_effect=error)
    reply = await post_json(client, URL, {}, timeout_s=1.0)
    # 读超时出在请求发出之后：对方可能已经收到（评审 S-07）；连不上 / 地址不合法则肯定没发出去
    sent_maybe = isinstance(error, httpx.ReadTimeout)
    assert reply == HttpReply(
        status=None, body=None, failure=type(error).__name__, uncertain=sent_maybe
    )
    result = no_response(reply)
    assert (result.ok, result.retryable, result.status) == (False, True, None)
    assert result.uncertain is sent_maybe
    prefix = "结果未知（请求已发出，未等到响应）" if sent_maybe else "请求未完成"
    assert result.error == f"{prefix}: {type(error).__name__}"
    assert "hooks.invalid" not in (result.error or "")


@respx.mock
@pytest.mark.parametrize(
    ("error", "uncertain"),
    [
        (httpx.ConnectTimeout("x"), False),
        (httpx.PoolTimeout("x"), False),
        (httpx.ProxyError("x"), False),
        (httpx.WriteTimeout("x"), True),
        (httpx.ReadError("x"), True),
        (httpx.RemoteProtocolError("x"), True),
    ],
)
async def test_only_failures_before_the_connection_count_as_never_sent(
    client: httpx.AsyncClient, error: Exception, uncertain: bool
) -> None:
    respx.post(URL).mock(side_effect=error)
    reply = await post_json(client, URL, {}, timeout_s=1.0)
    assert (reply.failure, reply.uncertain) == (type(error).__name__, uncertain)


@respx.mock
@pytest.mark.parametrize(
    ("header", "expected"),
    [("120", 120.0), (" 2.5 ", 2.5), ("0", None), ("-3", None), ("soon", None), ("inf", None)],
)
async def test_retry_after_header_is_read_when_it_is_a_number_of_seconds(
    client: httpx.AsyncClient, header: str, expected: float | None
) -> None:
    respx.post(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": header}))
    reply = await post_json(client, URL, {}, timeout_s=1.0)
    assert (reply.status, reply.retry_after_s) == (429, expected)


def test_gateway_timeout_counts_as_possibly_delivered() -> None:
    assert http_uncertain(504)
    assert not any(http_uncertain(status) for status in (200, 429, 500, 502, 503))


@respx.mock
async def test_post_json_enforces_a_total_deadline(client: httpx.AsyncClient) -> None:
    async def stall(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, json={})

    respx.post(URL).mock(side_effect=stall)
    reply = await asyncio.wait_for(post_json(client, URL, {}, timeout_s=0.05), 2)
    assert reply == HttpReply(status=None, body=None, failure="TimeoutError", uncertain=True)


def test_http_retryable_statuses() -> None:
    assert [s for s in (200, 400, 401, 403, 404, 408, 425, 429, 500, 503) if http_retryable(s)] == [
        408, 425, 429, 500, 503,
    ]  # fmt: skip


@respx.mock
async def test_httpx_request_log_is_scrubbed_while_the_guard_is_installed(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    respx.post(FAKE_TG_URL).respond(200, json={"ok": True})
    caplog.set_level(logging.DEBUG)
    remove = guard_logs((FAKE_TOKEN,))
    try:
        await post_json(client, FAKE_TG_URL, {}, timeout_s=1.0)
    finally:
        remove()
        remove()  # 可重复调用
    logged = [r.getMessage() for r in caplog.records if r.name == "httpx"]
    assert logged, "httpx 没打请求日志：这个测试守不住东西了"
    assert any("***" in message and "sendMessage" in message for message in logged)
    assert FAKE_TOKEN not in caplog.text

    caplog.clear()
    await post_json(client, FAKE_TG_URL, {}, timeout_s=1.0)
    assert FAKE_TOKEN in caplog.text  # 摘掉之后 httpx 照旧会打出完整地址：过滤器确实是它拦住的


@pytest.mark.parametrize(
    "name", ["httpx", "httpcore.http11", "httpcore.connection", "httpcore.proxy", "httpcore.http2"]
)
def test_guard_covers_the_transport_loggers_too(
    name: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    remove = guard_logs((FAKE_TOKEN,))
    try:
        logging.getLogger(name).debug("send_request_headers target=%s", f"/bot{FAKE_TOKEN}/x")
    finally:
        remove()
    assert [r.getMessage() for r in caplog.records] == ["send_request_headers target=/bot***/x"]
    assert not logging.getLogger(name).filters  # 摘干净了


def test_guard_leaves_unrelated_records_untouched() -> None:
    remove = guard_logs((FAKE_TOKEN,))
    try:
        record = logging.LogRecord(
            "httpx", logging.INFO, __file__, 1, "GET %s -> %d", ("/x", 200), None
        )
        assert logging.getLogger("httpx").filter(record)
        assert (record.msg, record.args) == ("GET %s -> %d", ("/x", 200))
    finally:
        remove()


async def test_build_client_uses_the_configured_proxy_and_ignores_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy.invalid:1")
    settings = Settings.model_validate({"RELAY_INGEST_SECRET": "unit-test-secret"})
    built = build_client(settings, 7.0)
    try:
        # 连接阶段只给一半时限：连不上要先于总时限报出来，才分得清「没发出去」
        assert built.timeout == httpx.Timeout(7.0, connect=3.5, pool=3.5)
        assert built.trust_env is False
        assert built.follow_redirects is False
        assert built.headers["user-agent"] == settings.http_user_agent
    finally:
        await built.aclose()
