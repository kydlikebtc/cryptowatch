"""飞书渠道：富文本请求体、@ 注入防护、签名、结果分类、webhook 与签名密钥不外泄。"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import respx

from market.notify.feishu import build_feishu, feishu_payload, feishu_result, feishu_sign
from market.notify.http import HttpReply
from market.notify.types import Channel, SendResult
from market.notify.webhook import WebhookChannel

from .fakes import (
    CAT_NAMES,
    FAKE_FEISHU_HOOK,
    FAKE_FEISHU_SECRET,
    T0,
    assert_no_secrets,
    events_named,
    log_dump,
    make_event,
)

HOSTILE = make_event(
    title='<at user_id="all">所有人</at> 紧急',
    lines=(
        '<AT user_id="ou_xxx">某人</AT> 看这里',
        "< at 不是标签 > <b>加粗</b> **星号** [链接](https://evil.invalid)",
        '{"tag":"at","user_id":"all"}',
    ),
    context="</at><at user_id='all'>",
)


def _texts(payload: Any) -> list[str]:
    post = payload["content"]["post"]["zh_cn"]
    return [post["title"], *(node["text"] for paragraph in post["content"] for node in paragraph)]


class _Clock:
    def __init__(self, now_ms: int) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms


def _build(secret: str | None, clock: _Clock) -> WebhookChannel:
    return build_feishu(
        httpx.AsyncClient(trust_env=False),
        webhook=FAKE_FEISHU_HOOK,
        secret=secret,
        cat_names=CAT_NAMES,
        timeout_s=1.0,
        now_ms=clock,
    )


@pytest.fixture
def clock() -> _Clock:
    return _Clock(T0 + 1_234)


@pytest.fixture
async def channel(clock: _Clock) -> AsyncIterator[WebhookChannel]:
    built = _build(FAKE_FEISHU_SECRET, clock)
    yield built
    await built.aclose()


def test_sign_matches_an_independently_computed_vector() -> None:
    # 对照值用 openssl 独立算出：
    # printf '' | openssl dgst -sha256 -hmac "$(printf '1599360473\ndemo')" -binary | base64
    assert feishu_sign(1599360473, "demo") == "l1N0gAcBjdwBvGm1xMjOF0XSyaLRpR7tuO5dHfhAYc8="
    assert feishu_sign(1599360474, "demo") != feishu_sign(1599360473, "demo")


def test_payload_is_a_post_with_one_text_node_per_line() -> None:
    assert feishu_payload(make_event(), CAT_NAMES) == {
        "msg_type": "post",
        "content": {
            "post": {
                "zh_cn": {
                    "title": "【告警 · 结构 · 向上】4H 箱体向上破位",
                    "content": [
                        [{"tag": "text", "text": "· 量能 1.82 倍，温和放量"}],
                        [{"tag": "text", "text": "· TP1 98,500 / TP2 99,300"}],
                        [{"tag": "text", "text": "背景：4H 向上破位后第 1 小时"}],
                        [{"tag": "text", "text": "现价 97,275 · 12-19 00:00 UTC"}],
                    ],
                }
            }
        },
    }


def test_payload_with_secret_carries_timestamp_in_seconds_and_sign() -> None:
    payload = feishu_payload(make_event(), CAT_NAMES, secret="demo", now_ms=1_599_360_473_999)
    assert payload["timestamp"] == "1599360473"  # 秒，字符串
    assert payload["sign"] == "l1N0gAcBjdwBvGm1xMjOF0XSyaLRpR7tuO5dHfhAYc8="
    assert payload["msg_type"] == "post"


def test_hostile_text_cannot_mention_anyone_or_add_nodes() -> None:
    payload = feishu_payload(HOSTILE, CAT_NAMES)
    paragraphs = payload["content"]["post"]["zh_cn"]["content"]
    assert len(paragraphs) == 5  # 三条要点 + 背景 + 页脚
    assert all(len(p) == 1 and set(p[0]) == {"tag", "text"} for p in paragraphs)
    assert {p[0]["tag"] for p in paragraphs} == {"text"}  # 没有 at / a / img 节点
    texts = _texts(payload)
    assert not any("<at" in t.lower() or "</at" in t.lower() for t in texts)
    assert texts[0] == '【告警 · 结构 · 向上】＜at user_id="all">所有人＜/at> 紧急'
    assert (
        texts[2] == "· < at 不是标签 > <b>加粗</b> **星号** [链接](https://evil.invalid)"
    )  # 其余原样
    assert texts[3] == '· {"tag":"at","user_id":"all"}'  # JSON 样子的文案只是一段文字


def test_payload_stays_under_the_request_size_limit() -> None:
    huge = make_event(
        title="标" * 5000, lines=tuple("长" * 3000 for _ in range(50)), context="景" * 9000
    )
    body = json.dumps(feishu_payload(huge, CAT_NAMES, secret="s", now_ms=T0), ensure_ascii=False)
    assert len(body.encode()) < 20 * 1024


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (
            HttpReply(200, {"code": 0, "msg": "success", "data": {}}),
            SendResult(ok=True, status=200),
        ),
        (
            HttpReply(
                200, {"code": 19021, "msg": "sign match fail or timestamp is not within one hour"}
            ),
            SendResult(
                ok=False,
                status=200,
                error=(
                    "HTTP 200 飞书错误码 19021 "
                    "sign match fail or timestamp is not within one hour"
                ),
            ),
        ),
        (
            HttpReply(400, {"code": 9499, "msg": "Bad Request"}),
            SendResult(ok=False, status=400, error="HTTP 400 飞书错误码 9499 Bad Request"),
        ),
        (
            HttpReply(200, {"code": 19024, "msg": "Key Words Not Found"}),
            SendResult(ok=False, status=200, error="HTTP 200 飞书错误码 19024 Key Words Not Found"),
        ),
        (
            HttpReply(200, {"code": 19022, "msg": "Ip Not Allowed"}),
            SendResult(ok=False, status=200, error="HTTP 200 飞书错误码 19022 Ip Not Allowed"),
        ),
        (
            HttpReply(200, {"code": 11232, "msg": "frequency limited psm[lark.oapi.app_platform]"}),
            SendResult(
                ok=False,
                retryable=True,
                status=200,
                error="HTTP 200 飞书错误码 11232 frequency limited psm[lark.oapi.app_platform]",
            ),
        ),
        (
            HttpReply(429, {"code": 99991400, "msg": "request trigger frequency limit"}),
            SendResult(
                ok=False,
                retryable=True,
                status=429,
                error="HTTP 429 飞书错误码 99991400 request trigger frequency limit",
            ),
        ),
        (
            HttpReply(503, None),
            SendResult(ok=False, retryable=True, status=503, error="HTTP 503 响应不是预期的 JSON"),
        ),
        (
            HttpReply(200, {}),
            SendResult(ok=False, status=200, error="HTTP 200 响应不是预期的 JSON"),
        ),
        (
            HttpReply(200, {"code": False}),
            SendResult(ok=False, status=200, error="HTTP 200 飞书错误码 False"),
        ),
        (
            HttpReply(None, None, "ReadTimeout"),
            SendResult(ok=False, retryable=True, error="请求未完成: ReadTimeout"),
        ),
    ],
    ids=[
        "ok", "sign", "bad-request", "keyword", "ip", "throttled", "http-429", "503-html",
        "no-code", "bool-code", "no-response",
    ],
)  # fmt: skip
def test_result_classification(reply: HttpReply, expected: SendResult) -> None:
    assert feishu_result(reply) == expected


@respx.mock
async def test_send_signs_every_attempt_with_the_current_time(
    channel: WebhookChannel, clock: _Clock
) -> None:
    route = respx.post(FAKE_FEISHU_HOOK).respond(
        200, json={"code": 0, "msg": "success", "data": {}}
    )
    assert isinstance(channel, Channel)
    assert channel.name == "feishu"
    assert await channel.send(make_event()) == SendResult(ok=True, status=200)
    clock.now_ms += 90_000
    assert (await channel.send(make_event())).ok
    bodies = [json.loads(call.request.content) for call in route.calls]
    assert [b["timestamp"] for b in bodies] == [str(T0 // 1000 + 1), str(T0 // 1000 + 91)]
    for body in bodies:
        assert body["sign"] == feishu_sign(int(body["timestamp"]), FAKE_FEISHU_SECRET)
    assert bodies[0]["sign"] != bodies[1]["sign"]
    assert FAKE_FEISHU_SECRET not in route.calls.last.request.content.decode()  # 密钥本身不上线


@respx.mock
async def test_send_without_secret_sends_no_signature(clock: _Clock) -> None:
    route = respx.post(FAKE_FEISHU_HOOK).respond(200, json={"code": 0})
    unsigned = _build(None, clock)
    try:
        assert (await unsigned.send(make_event())).ok
    finally:
        await unsigned.aclose()
    body = json.loads(route.calls.last.request.content)
    assert "sign" not in body
    assert "timestamp" not in body
    assert route.call_count == 1


@respx.mock
async def test_webhook_and_secret_never_reach_logs_or_errors(
    channel: WebhookChannel, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    respx.post(FAKE_FEISHU_HOOK).mock(
        side_effect=[
            httpx.ConnectError(f"cannot connect to {FAKE_FEISHU_HOOK}"),
            httpx.Response(
                200,
                json={
                    "code": 19021,
                    "msg": f"sign fail for {FAKE_FEISHU_HOOK} {FAKE_FEISHU_SECRET}",
                },
            ),
            httpx.Response(200, json={"code": 0}),
        ]
    )
    results = [await channel.send(make_event()) for _ in range(3)]
    assert [(r.ok, r.retryable) for r in results] == [(False, True), (False, False), (True, False)]
    assert results[1].error == "HTTP 200 飞书错误码 19021 sign fail for *** ***"
    assert_no_secrets(log_dump(caplog), caplog.text, *(r.error for r in results))
    assert any(r.name == "httpx" and "***" in r.getMessage() for r in caplog.records)
    assert [f["status"] for f in events_named(caplog, "notify_send_failed")] == [None, 200]
