"""Telegram 渠道：请求体格式与 HTML 转义、结果分类、429 的 retry_after、令牌不外泄。"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from html.parser import HTMLParser

import httpx
import pytest
import respx

from market.notify.http import HttpReply
from market.notify.render import plain_text, render
from market.notify.telegram import (
    TELEGRAM_API_URL,
    build_telegram,
    telegram_payload,
    telegram_result,
    telegram_url,
)
from market.notify.types import Channel, SendResult
from market.notify.webhook import WebhookChannel

from .fakes import (
    CAT_NAMES,
    FAKE_CHAT,
    FAKE_TG_BASE,
    FAKE_TG_URL,
    FAKE_TOKEN,
    assert_no_secrets,
    events_named,
    log_dump,
    make_event,
)

HOSTILE = make_event(
    title='<b>假加粗</b> & <a href="https://evil.invalid">点我</a> *星* _线_ [x](https://evil.invalid)',
    lines=(
        "<script>alert(1)</script> `代码` ~删除~ ||剧透||",
        "&lt;已经转义过的&gt; &amp; &quot;",
        '<tg-spoiler>藏</tg-spoiler> <a href="tg://user?id=1">@某人</a>',
    ),
    context="</i></b><b>越狱 > 1 < 2",
)


class _Tags(HTMLParser):
    """按 Telegram 的方式看一段 HTML：哪些是标签、哪些是文字。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[str] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_endtag(self, tag: str) -> None:
        self.tags.append(f"/{tag}")

    def handle_data(self, data: str) -> None:
        self.text.append(data)


@pytest.fixture
async def channel() -> AsyncIterator[WebhookChannel]:
    built = build_telegram(
        httpx.AsyncClient(trust_env=False),
        token=FAKE_TOKEN,
        chat_id=FAKE_CHAT,
        cat_names=CAT_NAMES,
        timeout_s=1.0,
        base_url=FAKE_TG_BASE,
    )
    yield built
    await built.aclose()


def test_url_puts_the_token_in_the_path() -> None:
    assert telegram_url("T") == f"{TELEGRAM_API_URL}/botT/sendMessage"
    assert telegram_url(FAKE_TOKEN, f"{FAKE_TG_BASE}/") == FAKE_TG_URL


def test_payload_is_html_with_bold_heading_and_italic_context() -> None:
    payload = telegram_payload(make_event(), FAKE_CHAT, CAT_NAMES)
    assert payload == {
        "chat_id": FAKE_CHAT,
        "text": (
            "<b>【告警 · 结构 · 向上】4H 箱体向上破位</b>\n"
            "· 量能 1.82 倍，温和放量\n"
            "· TP1 98,500 / TP2 99,300\n"
            "<i>背景：4H 向上破位后第 1 小时</i>\n"
            "现价 97,275 · 12-19 00:00 UTC"
        ),
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }


def test_payload_without_context_has_no_italic_line() -> None:
    text = telegram_payload(make_event(context=None, price=None), FAKE_CHAT, CAT_NAMES)["text"]
    assert "<i>" not in text
    assert text.splitlines()[-1] == "12-19 00:00 UTC"


def test_hostile_text_cannot_inject_tags_links_or_break_the_layout() -> None:
    text = telegram_payload(HOSTILE, FAKE_CHAT, CAT_NAMES)["text"]
    parsed = _Tags()
    parsed.feed(text)
    parsed.close()
    assert parsed.tags == ["b", "/b", "i", "/i"]  # 只有我们自己加的四个标签
    assert "".join(parsed.text) == plain_text(render(HOSTILE, CAT_NAMES))  # 文案按字面显示
    assert len(text.splitlines()) == 6  # 标题 + 三条要点 + 背景 + 页脚：一行不多
    assert "&amp;lt;已经转义过的&amp;gt;" in text  # 已转义的再转一次，显示出来仍是原文
    assert "*星* _线_ [x](https://evil.invalid)" in text  # Markdown 符号在 HTML 模式下只是字符


def test_payload_stays_under_the_message_limit_for_oversized_events() -> None:
    huge = make_event(
        title="标" * 5000, lines=tuple("<" * 3000 for _ in range(50)), context="&" * 9000
    )
    text = telegram_payload(huge, FAKE_CHAT, CAT_NAMES)["text"]
    parsed = _Tags()
    parsed.feed(text)
    assert len("".join(parsed.text)) <= 4096  # Telegram 按实体解析后的字符数限长


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (
            HttpReply(200, {"ok": True, "result": {"message_id": 1}}),
            SendResult(ok=True, status=200),
        ),
        (
            HttpReply(
                429,
                {
                    "ok": False,
                    "error_code": 429,
                    "description": "Too Many Requests: retry after 7",
                    "parameters": {"retry_after": 7},
                },
            ),
            SendResult(
                ok=False,
                retryable=True,
                status=429,
                error="HTTP 429 Too Many Requests: retry after 7",
                retry_after_s=7.0,
            ),
        ),
        (
            HttpReply(
                400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}
            ),
            SendResult(ok=False, status=400, error="HTTP 400 Bad Request: chat not found"),
        ),
        (
            HttpReply(401, {"ok": False, "error_code": 401, "description": "Unauthorized"}),
            SendResult(ok=False, status=401, error="HTTP 401 Unauthorized"),
        ),
        (
            HttpReply(
                403, {"ok": False, "description": "Forbidden: bot was kicked from the group chat"}
            ),
            SendResult(
                ok=False, status=403, error="HTTP 403 Forbidden: bot was kicked from the group chat"
            ),
        ),
        (
            HttpReply(502, None),
            SendResult(ok=False, retryable=True, status=502, error="HTTP 502 响应不是预期的 JSON"),
        ),
        (
            HttpReply(200, {"ok": False, "description": "odd"}),
            SendResult(ok=False, status=200, error="HTTP 200 odd"),
        ),
        (
            HttpReply(None, None, "ConnectTimeout"),
            SendResult(ok=False, retryable=True, error="请求未完成: ConnectTimeout"),
        ),
    ],
    ids=["ok", "429", "400", "401", "403", "502-html", "200-not-ok", "no-response"],
)
def test_result_classification(reply: HttpReply, expected: SendResult) -> None:
    assert telegram_result(reply) == expected


@pytest.mark.parametrize("bad", [True, "7", -1, 0, None, [7]])
def test_malformed_retry_after_is_ignored(bad: object) -> None:
    reply = HttpReply(429, {"ok": False, "description": "x", "parameters": {"retry_after": bad}})
    result = telegram_result(reply)
    assert (result.retryable, result.retry_after_s) == (True, None)


def test_long_descriptions_are_clipped() -> None:
    result = telegram_result(HttpReply(400, {"ok": False, "description": "x" * 5000}))
    assert len(result.error or "") < 200


@respx.mock
async def test_send_posts_once_to_the_bot_endpoint(channel: WebhookChannel) -> None:
    route = respx.post(FAKE_TG_URL).respond(200, json={"ok": True, "result": {"message_id": 9}})
    event = make_event()
    assert isinstance(channel, Channel)
    assert channel.name == "telegram"
    assert await channel.send(event) == SendResult(ok=True, status=200)
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content) == telegram_payload(
        event, FAKE_CHAT, CAT_NAMES
    )


@respx.mock
async def test_send_reports_rate_limit_without_retrying(channel: WebhookChannel) -> None:
    route = respx.post(FAKE_TG_URL).respond(
        429,
        json={
            "ok": False,
            "error_code": 429,
            "description": "Too Many Requests: retry after 3",
            "parameters": {"retry_after": 3},
        },
    )
    result = await channel.send(make_event())
    assert (result.ok, result.retryable, result.status, result.retry_after_s) == (
        False,
        True,
        429,
        3.0,
    )
    assert route.call_count == 1  # 渠道只发一次，重试是 dispatcher 的事


@respx.mock
@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError(f"cannot connect to {FAKE_TG_URL}"), httpx.ReadTimeout(FAKE_TG_URL)],
    ids=["connect", "timeout"],
)
async def test_token_never_reaches_logs_or_errors(
    channel: WebhookChannel, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    caplog.set_level(logging.DEBUG)
    # 渠道把令牌回显在错误说明里（防御：真实接口不会，但别指望它）
    respx.post(FAKE_TG_URL).mock(
        side_effect=[
            error,
            httpx.Response(
                404, json={"ok": False, "description": f"Not Found: /bot{FAKE_TOKEN}/x"}
            ),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    results = [await channel.send(make_event()) for _ in range(3)]
    assert [r.ok for r in results] == [False, False, True]
    prefix = (
        "请求未完成"
        if isinstance(error, httpx.ConnectError)
        else "结果未知（请求已发出，未等到响应）"
    )
    assert results[0].error == f"{prefix}: {type(error).__name__}"
    assert results[1].error == "HTTP 404 Not Found: /bot***/x"
    assert_no_secrets(log_dump(caplog), caplog.text, *(r.error for r in results))
    assert any(r.name == "httpx" and "***" in r.getMessage() for r in caplog.records)
    failed = events_named(caplog, "notify_send_failed")
    assert [f["retryable"] for f in failed] == [True, False]
    assert events_named(caplog, "notify_sent")[0]["channel"] == "telegram"


@respx.mock
async def test_send_never_raises_even_when_rendering_blows_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def explode(event: object) -> dict[str, object]:
        raise RuntimeError(f"boom at {FAKE_TG_URL}")

    broken = WebhookChannel(
        "telegram",
        httpx.AsyncClient(trust_env=False),
        url=FAKE_TG_URL,
        secrets=(FAKE_TOKEN,),
        timeout_s=1.0,
        build_payload=explode,
        judge=telegram_result,
    )
    try:
        result = await broken.send(make_event())
    finally:
        await broken.aclose()
        await broken.aclose()  # 可重复关闭
    assert result == SendResult(ok=False, retryable=False, error="内部错误: RuntimeError")
    crashed = events_named(caplog, "notify_channel_crashed")
    assert crashed
    assert "***" in str(crashed[0]["detail"])
    assert_no_secrets(log_dump(caplog))
