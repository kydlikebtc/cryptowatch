"""企业微信渠道：纯文本请求体、字节上限、结果分类、webhook 密钥不外泄。"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from market.notify.http import HttpReply
from market.notify.render import plain_text, render
from market.notify.types import Channel, SendResult
from market.notify.webhook import WebhookChannel
from market.notify.wecom import WECOM_TEXT_MAX_BYTES, build_wecom, wecom_payload, wecom_result

from .fakes import (
    CAT_NAMES,
    FAKE_WECOM_HOOK,
    assert_no_secrets,
    events_named,
    log_dump,
    make_event,
)

HOSTILE = make_event(
    title='# 一级标题 **加粗** <font color="warning">橙色</font>',
    lines=(
        "[点我](https://evil.invalid) > 引用 `代码`",
        "<@all> @all <@someone> \\n 不是换行",
    ),
    context="--- *** ___ <script>",
)


@pytest.fixture
async def channel() -> AsyncIterator[WebhookChannel]:
    built = build_wecom(
        httpx.AsyncClient(trust_env=False),
        webhook=FAKE_WECOM_HOOK,
        cat_names=CAT_NAMES,
        timeout_s=1.0,
    )
    yield built
    await built.aclose()


def test_payload_is_plain_text() -> None:
    assert wecom_payload(make_event(), CAT_NAMES) == {
        "msgtype": "text",
        "text": {
            "content": (
                "【告警 · 结构 · 向上】4H 箱体向上破位\n"
                "· 量能 1.82 倍，温和放量\n"
                "· TP1 98,500 / TP2 99,300\n"
                "背景：4H 向上破位后第 1 小时\n"
                "现价 97,275 · 12-19 00:00 UTC"
            )
        },
    }


def test_hostile_text_is_sent_verbatim_as_text_with_no_mentions() -> None:
    payload = wecom_payload(HOSTILE, CAT_NAMES)
    assert payload["msgtype"] == "text"  # 不是 markdown：标题、加粗、链接、字体标签都不解析
    assert set(payload["text"]) == {"content"}  # 没有 mentioned_list / mentioned_mobile_list
    assert payload["text"]["content"] == plain_text(render(HOSTILE, CAT_NAMES))
    assert len(payload["text"]["content"].splitlines()) == 5


def test_content_is_trimmed_to_the_byte_limit() -> None:
    huge = make_event(
        title="标" * 5000, lines=tuple("长" * 3000 for _ in range(50)), context="景" * 9000
    )
    content = wecom_payload(huge, CAT_NAMES)["text"]["content"]
    assert len(content.encode()) <= WECOM_TEXT_MAX_BYTES == 2048
    assert content.startswith("【告警 · 结构 · 向上】标标")
    content.encode().decode()  # 没有在多字节字符中间截断


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (HttpReply(200, {"errcode": 0, "errmsg": "ok"}), SendResult(ok=True, status=200)),
        (
            HttpReply(200, {"errcode": 45009, "errmsg": "api freq out of limit"}),
            SendResult(
                ok=False,
                retryable=True,
                status=200,
                error="HTTP 200 企业微信错误码 45009 api freq out of limit",
            ),
        ),
        (
            HttpReply(200, {"errcode": -1, "errmsg": "system busy"}),
            SendResult(
                ok=False, retryable=True, status=200, error="HTTP 200 企业微信错误码 -1 system busy"
            ),
        ),
        (
            HttpReply(200, {"errcode": 45033, "errmsg": "concurrent out of limit"}),
            SendResult(
                ok=False,
                retryable=True,
                status=200,
                error="HTTP 200 企业微信错误码 45033 concurrent out of limit",
            ),
        ),
        (
            HttpReply(200, {"errcode": 93000, "errmsg": "invalid webhook url"}),
            SendResult(
                ok=False, status=200, error="HTTP 200 企业微信错误码 93000 invalid webhook url"
            ),
        ),
        (
            HttpReply(200, {"errcode": 40008, "errmsg": "invalid message type"}),
            SendResult(
                ok=False, status=200, error="HTTP 200 企业微信错误码 40008 invalid message type"
            ),
        ),
        (
            HttpReply(500, None),
            SendResult(ok=False, retryable=True, status=500, error="HTTP 500 响应不是预期的 JSON"),
        ),
        (
            HttpReply(200, {}),
            SendResult(ok=False, status=200, error="HTTP 200 响应不是预期的 JSON"),
        ),
        (
            HttpReply(200, {"errcode": False, "errmsg": ""}),
            SendResult(ok=False, status=200, error="HTTP 200 企业微信错误码 False"),
        ),
        (
            HttpReply(None, None, "ConnectError"),
            SendResult(ok=False, retryable=True, error="请求未完成: ConnectError"),
        ),
    ],
    ids=[
        "ok", "rate", "busy", "concurrency", "removed", "param", "500-html", "no-code",
        "bool-code", "no-response",
    ],
)  # fmt: skip
def test_result_classification(reply: HttpReply, expected: SendResult) -> None:
    assert wecom_result(reply) == expected


@respx.mock
async def test_send_posts_once_with_the_key_in_the_query(channel: WebhookChannel) -> None:
    route = respx.post(FAKE_WECOM_HOOK).respond(200, json={"errcode": 0, "errmsg": "ok"})
    event = make_event()
    assert isinstance(channel, Channel)
    assert channel.name == "wecom"
    assert await channel.send(event) == SendResult(ok=True, status=200)
    assert route.call_count == 1
    request = route.calls.last.request
    assert request.url.params["key"] == "test-only-key-0002"
    assert json.loads(request.content) == wecom_payload(event, CAT_NAMES)
    assert "· 量能 1.82 倍".encode() in request.content  # 原样 UTF-8，不是 \\u 转义


@respx.mock
async def test_webhook_key_never_reaches_logs_or_errors(
    channel: WebhookChannel, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    respx.post(FAKE_WECOM_HOOK).mock(
        side_effect=[
            httpx.ReadTimeout(f"timed out: {FAKE_WECOM_HOOK}"),
            httpx.Response(
                200,
                json={"errcode": 93000, "errmsg": "invalid webhook url, key=test-only-key-0002"},
            ),
            httpx.Response(200, json={"errcode": 0, "errmsg": "ok"}),
        ]
    )
    results = [await channel.send(make_event()) for _ in range(3)]
    assert [(r.ok, r.retryable) for r in results] == [(False, True), (False, False), (True, False)]
    assert results[1].error == "HTTP 200 企业微信错误码 93000 invalid webhook url, key=***"
    assert_no_secrets(log_dump(caplog), caplog.text, *(r.error for r in results))
    assert any(r.name == "httpx" and "***" in r.getMessage() for r in caplog.records)
    assert len(events_named(caplog, "notify_send_failed")) == 2
